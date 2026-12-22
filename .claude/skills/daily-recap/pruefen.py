"""Tagesrecap — liest den Zustand der Lernschleife und gibt ihn als JSON aus.

Nur lesend: die Datenbank wird mit mode=ro geöffnet, die App nur per GET
angefragt. Was daraus folgt, entscheidet der daily-recap-Agent nach SKILL.md.

    py .claude/skills/daily-recap/pruefen.py
"""

import json
import sqlite3
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402  (lädt .env)
from snapshot_engine.snapshot_service import (  # noqa: E402
    MAX_OUTCOME_VERSUCHE, _bewertbar_ab,
)

BERLIN = ZoneInfo("Europe/Berlin")
TAGE_RUECKBLICK = 14
MIN_SNAPSHOTS_QUELLEN = 20     # darunter kann eine Quelle zufällig fehlen
# Zeilen aus externen Quellen, die an jedem normalen LIVE-Tag vorkommen.
QUELLEN_INDIKATOREN = (
    "News Sentiment", "Earnings Surprise", "DCF Fair Value", "Bilanzqualität",
    "Analysten-Konsens", "Dividende", "Insider-Sentiment",
    "Institutioneller Anteil", "Kongress (Urgency)", "Nettoemission",
)
AUFHOLUNG_MAX_ALTER_TAGE = 9   # Erneuerung alle 7 Tage, plus Puffer


def _app_erreichbar() -> bool:
    url = f"http://{config.APP_HOST}:{config.APP_PORT}/static/css/tokens.css"
    try:
        with urllib.request.urlopen(url, timeout=5) as antwort:
            return antwort.status == 200
    except OSError:
        return False


def quellen_ausgefallen(db: sqlite3.Connection) -> dict:
    """Quellen ohne eine einzige Zeile am letzten aussagekräftigen LIVE-Tag.

    Ein stiller Ausfall steht sonst nirgends: die Snapshots entstehen weiter,
    nur ohne den Indikator (News und Earnings, Oktober bis Dezember 2026).
    """
    tag = db.execute(
        "SELECT date(snapshot_zeitpunkt) FROM analyse_snapshots "
        "WHERE datenmodus = 'LIVE' GROUP BY 1 HAVING count(*) >= ? "
        "ORDER BY 1 DESC LIMIT 1", (MIN_SNAPSHOTS_QUELLEN,)).fetchone()
    if tag is None:
        return {"tag": None, "fehlend": []}
    da = {name for (name,) in db.execute(
        "SELECT DISTINCT i.indikator_name FROM analyse_snapshot_indikatoren i "
        "JOIN analyse_snapshots s ON s.id = i.snapshot_id "
        "WHERE s.datenmodus = 'LIVE' AND s.snapshot_zeitpunkt >= ? "
        "AND s.snapshot_zeitpunkt < date(?, '+1 day')", (tag[0], tag[0]))}
    return {"tag": tag[0], "fehlend": [n for n in QUELLEN_INDIKATOREN if n not in da]}


def _log_auffaelligkeiten(pfad: Path, zeilen: int = 400) -> list[str]:
    if not pfad.exists():
        return []
    ende = pfad.read_text(encoding="utf-8", errors="replace").splitlines()[-zeilen:]
    marker = ("missed by", "Traceback", "ERROR", "fehlgeschlagen", "Exception")
    return [z for z in ende if any(m in z for m in marker)][-20:]


def main() -> None:
    jetzt = datetime.now(BERLIN)
    heute = jetzt.date()
    std, minute = (int(t) for t in config.SNAPSHOT_RUN_TIME.split(":"))
    nach_laufzeit = (jetzt.hour, jetzt.minute) >= (std, minute)

    db = sqlite3.connect(f"file:{ROOT / 'data' / 'macrodashboard.db'}?mode=ro",
                         uri=True, timeout=30)
    q = lambda sql, *p: db.execute(sql, p).fetchall()  # noqa: E731

    marker = q("SELECT value FROM settings WHERE key = 'gating_letzter_lauf'")
    letzter_lauf = date.fromisoformat(marker[0][0]) if marker and marker[0][0] else None

    # LIVE-Snapshots je Kalendertag
    seit = heute - timedelta(days=TAGE_RUECKBLICK)
    je_tag = dict(q(
        "SELECT date(snapshot_zeitpunkt), count(*) FROM analyse_snapshots "
        "WHERE datenmodus = 'LIVE' AND date(snapshot_zeitpunkt) >= ? GROUP BY 1",
        seit.isoformat()))
    letzter_tag = heute if nach_laufzeit else heute - timedelta(days=1)
    fehlend = [
        (seit + timedelta(days=i)).isoformat()
        for i in range((letzter_tag - seit).days + 1)
        if (seit + timedelta(days=i)).isoformat() not in je_tag
    ]

    jobs = q("SELECT id, status, gestartet_am, beendet_am FROM signal_backfill_jobs "
             "ORDER BY id DESC LIMIT 1")
    letzter_job = dict(zip(("id", "status", "gestartet_am", "beendet_am"), jobs[0])) if jobs else None
    if letzter_job and letzter_job["status"] == "FERTIG" and letzter_job["beendet_am"]:
        alter = (datetime.now(timezone.utc).replace(tzinfo=None) - datetime.fromisoformat(letzter_job["beendet_am"])).days
        aufholung_lebt = alter <= AUFHOLUNG_MAX_ALTER_TAGE
    else:
        aufholung_lebt = bool(letzter_job and letzter_job["status"] == "LAEUFT")

    # Überfällig ist erst, was der Drain-Job schon bewerten könnte: Fälligkeiten
    # vom Wochenende warten regulär auf den Montagsschluss (2026-12-14: 1.325
    # gemeldet, kein Fehler).
    utc = datetime.now(timezone.utc).replace(tzinfo=None)
    ueberfaellig = sum(
        _bewertbar_ab(datetime.fromisoformat(f)) <= utc for (f,) in q(
            "SELECT faellig_am FROM analyse_snapshot_outcomes "
            "WHERE ausgewertet = 0 AND versuche < ? AND faellig_am < ?",
            MAX_OUTCOME_VERSUCHE, utc.isoformat(" ")))

    ergebnis = {
        "jetzt_berlin": jetzt.isoformat(timespec="minutes"),
        "app_erreichbar": _app_erreichbar(),
        "laufzeit": config.SNAPSHOT_RUN_TIME,
        "gating_letzter_lauf": letzter_lauf.isoformat() if letzter_lauf else None,
        # Gleiche Regel wie scheduler.nachholen_noetig: nur am selben Tag
        "gating_heute_faellig": nach_laufzeit and (letzter_lauf is None or letzter_lauf < heute),
        "live_je_tag": je_tag,
        "live_fehlende_tage": fehlend,
        "queue_offen": dict(q("SELECT status, count(*) FROM signal_live_queue "
                              "WHERE status IN ('AUSSTEHEND', 'LAEUFT', 'FEHLER') GROUP BY 1")),
        "queue_fehler_haeufigste": q(
            "SELECT substr(fehlermeldung, 1, 160), count(*), max(eingereiht_am) "
            "FROM signal_live_queue WHERE status = 'FEHLER' "
            "GROUP BY 1 ORDER BY 2 DESC LIMIT 5"),
        "quellen_ausgefallen": quellen_ausgefallen(db),
        "outcomes_geparkt": dict(q(
            "SELECT s.datenmodus, count(*) FROM analyse_snapshot_outcomes o "
            "JOIN analyse_snapshots s ON s.id = o.snapshot_id "
            "WHERE o.ausgewertet = 0 AND o.versuche >= ? GROUP BY 1",
            MAX_OUTCOME_VERSUCHE)),
        # Geparkt, obwohl der Ticker nach der Fälligkeit noch Kurse hatte: ein
        # echter Ausfall. Der Rest sind beendete Kursreihen (Übernahme, Delisting).
        "outcomes_geparkt_trotz_kurs": [t for (t,) in q(
            "SELECT DISTINCT s.ticker FROM analyse_snapshot_outcomes o "
            "JOIN analyse_snapshots s ON s.id = o.snapshot_id "
            "WHERE o.ausgewertet = 0 AND o.versuche >= ? AND EXISTS ("
            "  SELECT 1 FROM analyse_snapshots x WHERE x.ticker = s.ticker "
            "  AND x.snapshot_zeitpunkt > o.faellig_am)",
            MAX_OUTCOME_VERSUCHE)],
        "outcomes_ueberfaellig": ueberfaellig,
        "historisch_letzter_stichtag": q(
            "SELECT max(snapshot_zeitpunkt) FROM analyse_snapshots "
            "WHERE datenmodus = 'HISTORISCH'")[0][0],
        "backfill_letzter_job": letzter_job,
        "aufholung_lebt": aufholung_lebt,
        "launcher_log": _log_auffaelligkeiten(ROOT / "data" / "launcher.log"),
    }
    print(json.dumps(ergebnis, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
