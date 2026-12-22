"""
snapshot_engine/scheduler.py — Hintergrund-Jobs der Signal-Qualitäts-Engine.

Drei Jobs auf einem gemeinsamen AsyncIOScheduler:

  1. Gating (Cron, täglich nach Börsenschluss)
     Ein günstiger Batch-Lauf über das gesamte Universum, der die fälligen
     Ticker in die Warteschlange stellt. Nur dieser Job hängt an der Uhr.
     Startet die App erst nach der Uhrzeit oder wacht der Rechner später auf,
     wird der Lauf am selben Abend nachgeholt (`nachholen_noetig`); wer die
     App an einem Tag gar nicht nach der Uhrzeit offen hat, verliert ihn.

  2. Drain (Intervall)
     Arbeitet die Live-Warteschlange in kleinen Häppchen ab, trägt fällige
     Outcomes nach, erneuert bei Bedarf den historischen Replay und schiebt
     ihn weiter. Bewusst intervallgesteuert statt als ein langer Lauf: so
     bleibt der Fortschritt in der DB und übersteht einen Neustart der App.

  3. SEC-Daten (Intervall)
     Insidergeschäfte: ein neues Quartal, sobald die SEC es veröffentlicht;
     fragt höchstens einmal am Tag. Nettoemission: wöchentlich eine Runde über
     die Firmen mit möglichem neuen Jahresabschluss, in stündlichen Portionen.
     Beides nie neben dem Abendlauf.

Daraus folgt die Arbeitsteilung: die HISTORISCHE Reihe wächst unabhängig von
der Uhrzeit weiter, weil der Replay sein Fenster am Stichtag abschneidet und
deshalb jederzeit nachgetragen werden kann. Die LIVE-Reihe kann das nicht —
Fundamentaldaten und Sentiment von vorletzter Woche sind nicht mehr abrufbar —
und bleibt daher an das Gating und damit an die Uhr gebunden.

Alle Zeiten in Europe/Berlin.
"""

import logging
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from config import SNAPSHOT_RUN_TIME
from database import get_session, get_setting, set_setting

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------

TAEGLICHER_LAUF_UHRZEIT = SNAPSHOT_RUN_TIME   # CET, nach Xetra-Schluss (.env: SNAPSHOT_RUN_TIME)
DRAIN_INTERVALL_MINUTEN = 3         # Takt der Warteschlangen-Abarbeitung
DRAIN_QUEUE_LIMIT = 8               # Ticker je Drain-Tick (Rate-Limit-Schonung)
DRAIN_OUTCOME_LIMIT = 300           # Outcomes je Drain-Tick

BERLIN = ZoneInfo("Europe/Berlin")
GATING_LETZTER_LAUF_KEY = "gating_letzter_lauf"   # Setting: ISO-Datum (Berlin)
INSIDER_LETZTE_PRUEFUNG_KEY = "insider_letzte_pruefung"   # Setting: ISO-Datum
NETTOEMISSION_LETZTE_RUNDE_KEY = "nettoemission_letzte_runde"   # ISO-Datum
NETTOEMISSION_MERKER_KEY = "nettoemission_merker"   # letzter geprüfter Ticker
NETTOEMISSION_PORTION = 100         # je Lauf rund drei Minuten
SEC_INTERVALL_MINUTEN = 60
NACHHOLEN_VERZOEGERUNG_S = 60       # App erst fertig starten lassen

_scheduler: AsyncIOScheduler | None = None


# ---------------------------------------------------------------------------
# Job 1 — tägliches Gating
# ---------------------------------------------------------------------------

def _lauf_uhrzeit(uhrzeit: str = TAEGLICHER_LAUF_UHRZEIT) -> time:
    stunde, minute = uhrzeit.split(":")
    return time(int(stunde), int(minute))


def nachholen_noetig(jetzt: datetime, letzter_lauf: Optional[date],
                     uhrzeit: str = TAEGLICHER_LAUF_UHRZEIT) -> bool:
    """Ist der heutige Gating-Lauf fällig, aber nicht gelaufen?

    `jetzt` in Berlin-Zeit. Nachgeholt wird nur am selben Kalendertag: ein
    Lauf am nächsten Morgen bewertete den Vortagesschluss unter dem neuen
    Datum. Ein doppelter Lauf (Merker fehlt, Cron lief trotzdem) ist harmlos —
    das Gating reiht nur Ticker ein, deren Richtung oder Kadenz es verlangt.
    """
    if jetzt.time() < _lauf_uhrzeit(uhrzeit):
        return False
    return letzter_lauf is None or letzter_lauf < jetzt.date()


def _letzter_gating_lauf() -> Optional[date]:
    wert = get_setting(GATING_LETZTER_LAUF_KEY)
    try:
        return date.fromisoformat(wert) if wert else None
    except ValueError:
        return None


def _gating_job():
    """Ermittelt einmal täglich, welche Ticker neu bewertet werden müssen."""
    logger.info("═══ Gating-Lauf gestartet ═══")
    # Startdatum, nicht Enddatum: ein Lauf über Mitternacht gilt für den Tag,
    # an dem er begann.
    heute = datetime.now(BERLIN).date()
    session = get_session()
    try:
        from snapshot_engine.snapshot_service import gating_lauf
        ergebnis = gating_lauf(session)
        logger.info("Gating-Lauf beendet: %d von %d Tickern eingereiht.",
                    ergebnis["eingereiht"], ergebnis["geprueft"])
        set_setting(GATING_LETZTER_LAUF_KEY, heute.isoformat())
    except Exception as e:
        logger.error("Gating-Lauf fehlgeschlagen: %s", e, exc_info=True)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Job 2 — Drain (Warteschlange, Outcomes, Backfill)
# ---------------------------------------------------------------------------

def _drain_job():
    """Arbeitet offene Arbeit in begrenzten Häppchen ab.

    Reihenfolge ist bewusst gewählt: erst neue Snapshots erzeugen, dann
    Outcomes nachtragen (Outcomes setzen existierende Snapshots voraus),
    zuletzt der historische Backfill als niedrigste Priorität.
    """
    session = get_session()
    try:
        from snapshot_engine.snapshot_service import (
            outcomes_nachtragen, queue_abarbeiten,
        )

        queue = queue_abarbeiten(session, limit=DRAIN_QUEUE_LIMIT)
        if queue["verarbeitet"]:
            logger.info("Drain: %d Ticker verarbeitet (%d ok, %d Fehler, %d offen).",
                        queue["verarbeitet"], queue["erfolgreich"],
                        queue["fehlgeschlagen"], queue["offen"])

        nachgetragen = outcomes_nachtragen(session, limit=DRAIN_OUTCOME_LIMIT)
        if nachgetragen:
            logger.info("Drain: %d Outcomes nachgetragen.", nachgetragen)

    except Exception as e:
        logger.error("Drain-Job fehlgeschlagen: %s", e, exc_info=True)
    finally:
        session.close()

    # Backfill separat, damit ein Fehler dort die Live-Verarbeitung nicht stoppt
    session = get_session()
    try:
        from snapshot_engine.backfill_service import (
            aufholung_pruefen, backfill_schritt,
        )
        # Vor dem Schritt: liegt der letzte Replay länger als die Kadenz
        # zurück, wird er erneuert. Dadurch füllt sich die historische Reihe
        # weiter, ohne dass die App zu einer festen Uhrzeit offen sein muss —
        # der Replay ist durch sein am Stichtag abgeschnittenes Fenster
        # unabhängig davon, wann er läuft. Erneuert wird nur ein bereits
        # einmal gestarteter Lauf; Details in `aufholung_pruefen`.
        aufholung_pruefen(session)
        backfill_schritt(session)
    except Exception as e:
        logger.error("Backfill-Schritt fehlgeschlagen: %s", e, exc_info=True)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Job 3 — SEC-Daten (Insidergeschäfte, Nettoemission)
# ---------------------------------------------------------------------------

def sec_abruf_faellig(jetzt: datetime, letzte: Optional[str],
                      queue_offen: int, abstand_tage: int = 1,
                      uhrzeit: str = TAEGLICHER_LAUF_UHRZEIT) -> bool:
    """Darf jetzt bei der SEC nachgeladen werden?

    Frühestens `abstand_tage` Kalendertage nach `letzte` und nicht, solange
    der Abendlauf ansteht oder arbeitet: ein Quartal schreibt tausende Zeilen
    in einem Zug, und SQLite kennt nur einen Schreiber. LIVE-Snapshots haben
    Vorrang.
    """
    if queue_offen:
        return False
    if letzte and (jetzt.date() - date.fromisoformat(letzte)).days < abstand_tage:
        return False
    lauf = datetime.combine(jetzt.date(), _lauf_uhrzeit(uhrzeit), jetzt.tzinfo)
    return not lauf - timedelta(hours=1) <= jetzt <= lauf + timedelta(hours=1)


def _queue_offen(session) -> int:
    from snapshot_engine.models import BackfillStatus, SignalLiveQueue
    return session.query(SignalLiveQueue).filter(
        SignalLiveQueue.status.in_([BackfillStatus.AUSSTEHEND,
                                    BackfillStatus.LAEUFT])).count()


def _sec_job():
    """Beide SEC-Bestände nacheinander, damit nur einer schreibt."""
    _insider_auffrischen()
    _nettoemission_auffrischen()


def _nettoemission_auffrischen():
    """Eine Portion der laufenden Runde; der Score hängt an diesen Daten."""
    session = get_session()
    try:
        from services.nettoemission import (
            faellige_ticker, naechste_portion, nettoemission_backfill,
        )
        jetzt = datetime.now(BERLIN)
        if not sec_abruf_faellig(jetzt, get_setting(NETTOEMISSION_LETZTE_RUNDE_KEY),
                                 _queue_offen(session), abstand_tage=7):
            return
        portion, merker = naechste_portion(
            faellige_ticker(session, jetzt.date()),
            get_setting(NETTOEMISSION_MERKER_KEY) or "", NETTOEMISSION_PORTION)
        # Vor dem Abruf gemerkt: eine Portion, die scheitert, hält die Runde
        # nicht auf und kommt in der nächsten wieder.
        set_setting(NETTOEMISSION_MERKER_KEY, merker)
        if not merker:
            set_setting(NETTOEMISSION_LETZTE_RUNDE_KEY, jetzt.date().isoformat())
        if portion:
            ergebnis = nettoemission_backfill(
                session, portion, ueberspringen_wenn_vorhanden=False)
            logger.info("Nettoemission: %d Firmen geprüft, %d neue Kennzahlen%s.",
                        len(portion), ergebnis["neu"],
                        "" if merker else ", Runde fertig")
    except Exception as e:
        logger.error("Auffrischung der Nettoemission fehlgeschlagen: %s", e,
                     exc_info=True)
    finally:
        session.close()


def _insider_auffrischen():
    """Lädt neu veröffentlichte SEC-Quartale nach."""
    session = get_session()
    try:
        from services.insider import auffrischen

        jetzt = datetime.now(BERLIN)
        if not sec_abruf_faellig(
                jetzt, get_setting(INSIDER_LETZTE_PRUEFUNG_KEY),
                _queue_offen(session)):
            return
        # Vor dem Abruf gemerkt: ein Fehler soll nicht stündlich wiederkehren.
        set_setting(INSIDER_LETZTE_PRUEFUNG_KEY, jetzt.date().isoformat())
        neu = auffrischen(session, jetzt.date())
        if neu:
            logger.info("SEC-Insiderdaten: %d neue Geschäfte.", neu)
    except Exception as e:
        logger.error("Auffrischung der SEC-Insiderdaten fehlgeschlagen: %s", e,
                     exc_info=True)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Start / Stop
# ---------------------------------------------------------------------------

def scheduler_starten():
    """Startet alle Hintergrund-Jobs. Wird vom lifespan-Handler aufgerufen."""
    global _scheduler

    if _scheduler is not None:
        logger.info("Scheduler bereits gestartet — übersprungen.")
        return

    _scheduler = AsyncIOScheduler()

    uhrzeit = _lauf_uhrzeit()
    _scheduler.add_job(
        _gating_job,
        trigger=CronTrigger(hour=uhrzeit.hour, minute=uhrzeit.minute,
                            timezone=BERLIN),
        id="signal_gating",
        name="Tägliches Signal-Gating",
        replace_existing=True,
        # Aufwachen aus dem Ruhezustand: bis Mitternacht nachholen statt
        # (APScheduler-Vorgabe) nach 1 s verwerfen.
        misfire_grace_time=(24 * 60 - uhrzeit.hour * 60 - uhrzeit.minute) * 60,
        coalesce=True,
    )

    # App erst nach der Uhrzeit gestartet: der Cron sieht den heutigen Termin
    # nicht mehr, also einmalig nachholen.
    jetzt = datetime.now(BERLIN)
    if nachholen_noetig(jetzt, _letzter_gating_lauf()):
        _scheduler.add_job(
            _gating_job,
            trigger="date",
            run_date=jetzt + timedelta(seconds=NACHHOLEN_VERZOEGERUNG_S),
            id="signal_gating_nachholen",
            name="Gating nachholen",
            replace_existing=True,
            # Der kalte Erstaufruf der Startseite blockiert die Event-Loop
            # ~30 s; mit der 1-s-Vorgabe ging der Nachholtermin verloren
            # (2026-12-08). Wie beim Cron: bis Mitternacht, nicht darüber.
            misfire_grace_time=(24 * 3600 - jetzt.hour * 3600
                                - jetzt.minute * 60 - jetzt.second),
        )
        logger.info("Gating für %s noch nicht gelaufen — wird nachgeholt.",
                    jetzt.date())

    _scheduler.add_job(
        _drain_job,
        trigger=IntervalTrigger(minutes=DRAIN_INTERVALL_MINUTEN),
        id="signal_drain",
        name="Warteschlange & Outcomes abarbeiten",
        replace_existing=True,
        max_instances=1,          # Überlappende Läufe verhindern
        coalesce=True,            # Verpasste Läufe zusammenfassen, nicht nachholen
    )

    _scheduler.add_job(
        _sec_job,
        trigger=IntervalTrigger(minutes=SEC_INTERVALL_MINUTEN),
        id="sec_daten",
        name="SEC-Daten auffrischen",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        # Kurz nach dem Start, sonst liefe er bei kurzen Sitzungen nie.
        next_run_time=jetzt + timedelta(minutes=10),
    )

    _scheduler.start()
    logger.info("Scheduler gestartet — Gating täglich %s CET, Drain alle %d Minuten.",
                TAEGLICHER_LAUF_UHRZEIT, DRAIN_INTERVALL_MINUTEN)


def scheduler_stoppen():
    """Stoppt den Scheduler sauber."""
    global _scheduler

    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("Scheduler gestoppt.")
