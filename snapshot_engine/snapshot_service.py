"""
snapshot_engine/snapshot_service.py — Kern-Logik der Signal-Qualitäts-Engine.

Erstellt Snapshots (eingefrorene Analysen) und trägt die tatsächlich
eingetretenen Kursergebnisse nach.

Der Live-Lauf ist zweistufig aufgebaut, weil das Universum ~700 Ticker umfasst:

  Phase A (gating_lauf)      — ein günstiger Batch-Download über das gesamte
                               Universum, rein technisches Scoring, entscheidet
                               per Kadenz-Regel welche Ticker überhaupt fällig
                               sind, und reiht nur diese ein.
  Phase B (queue_abarbeiten) — arbeitet die Warteschlange in kleinen Häppchen
                               ab und holt je Ticker die teuren Volldaten
                               (Fundamentals, News, SMC).

Ein einzelner Durchlauf über 700 Ticker mit Voll-Abruf wäre weder zeitlich
noch bezüglich Rate-Limits durchführbar — die Aufteilung ist der Kern des
Designs, nicht bloß eine Optimierung.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from database import utc_jetzt
from services.scoring import SCORE_VERSION
from snapshot_engine.models import (
    HORIZONTE_TAGE, AnalyseModus, AnalyseSnapshot, AnalyseSnapshotIndikator,
    AnalyseSnapshotOutcome, BackfillStatus, Datenmodus, ErstelltVon,
    Granularitaet, SignalLiveQueue, beitrag_parsen, erfolg_bewerten,
    outcomes_anlegen,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Indikator → Kategorie
# ---------------------------------------------------------------------------

# Die Checkliste aus scoring.py führt keine Kategorie mit. Diese Zuordnung
# spiegelt wider, welche _score_*-Funktion den jeweiligen Eintrag erzeugt —
# nötig, um später "alle Trend-Indikatoren" auswerten zu können.
_INDIKATOR_KATEGORIEN: dict[str, str] = {
    # _score_trend
    "ADX": "trend",
    "MACD": "trend",
    "Trend (SMAs)": "trend",
    # _score_smc (schreibt ebenfalls in die Kategorie trend)
    "FVG (Fair Value Gap)": "trend",
    "Equal Highs (EQH)": "trend",
    "Equal Lows (EQL)": "trend",
    # _score_oscillators
    "RSI (14)": "oscillator",
    "Bollinger Bänder": "oscillator",
    # _score_volume
    "OBV Trend": "volume",
    "VWMA (20T)": "volume",
    "Volumen-Cluster (POC)": "volume",
    # _score_fundamental
    "DCF Fair Value": "fundamental",
    "Bilanzqualität": "fundamental",
    "Insider-Sentiment": "fundamental",
    "Nettoemission": "fundamental",
    "Kongress": "fundamental",
    "Kongress (Urgency)": "fundamental",
    "Interessenkonflikt (COI)": "fundamental",
    "Institutioneller Anteil": "fundamental",
    "Analysten-Konsens": "fundamental",
    "Dividende": "fundamental",
    # _score_sentiment
    "News Sentiment": "sentiment",
    "Earnings Surprise": "sentiment",
    # _finalize_score (kategorieübergreifende Korrektur)
    "Contrarian-Warnung": "meta",
}


def _name_normalisieren(name: str) -> str:
    """Entfernt führende Symbole/Emoji und Leerraum aus Indikator-Namen.

    Einige Checklisten-Einträge tragen Emoji-Präfixe bzw. Variation Selectors
    (z.B. "️ Kongress"), die je nach Codepfad variieren.
    """
    if not name:
        return ""
    bereinigt = "".join(
        zeichen for zeichen in name
        if zeichen.isalnum() or zeichen in " ()-.&äöüÄÖÜß/"
    ).strip()
    return bereinigt


def indikator_kategorie(name: str) -> Optional[str]:
    """Ordnet einen Checklisten-Indikator seiner Score-Kategorie zu."""
    sauber = _name_normalisieren(name)
    if sauber in _INDIKATOR_KATEGORIEN:
        return _INDIKATOR_KATEGORIEN[sauber]
    # Präfix-Treffer (z.B. "Contrarian-Warnung " mit Symbolrest)
    for bekannt, kategorie in _INDIKATOR_KATEGORIEN.items():
        if sauber.startswith(bekannt):
            return kategorie
    return None


# ---------------------------------------------------------------------------
# Indikator-Attribution
# ---------------------------------------------------------------------------

# Die Checkliste aus scoring.py ist ein ANZEIGE-Format: das Feld "Beitrag" ist
# uneinheitlich befüllt (oft gar nicht, teils "0" obwohl der Indikator gewertet
# wurde, teils "Info"). Als Grundlage für die Indikator-Auswertung taugt es
# daher nicht.
#
# Verlässlich ist stattdessen ScoreResult.signals — dasselbe Dict, aus dem
# auch position_scoring seine Teilscores ableitet. Konvention dort:
#   Schlüssel fehlt  → Indikator konnte nicht berechnet werden
#   True/False       → bullisch/bearisch
#
# Jeder Eintrag: (Anzeigename, Kategorie, Ableitungsfunktion).
# Die Funktion liefert +1 (bullisch), -1 (bearisch) oder None (kein
# gerichtetes Signal — z.B. RSI im neutralen Bereich).

def _aus_bool(signals: dict, schluessel: str) -> Optional[int]:
    """Bool-Signal → Richtung. Fehlender Schlüssel = nicht berechenbar."""
    wert = signals.get(schluessel)
    if wert is None:
        return None
    return 1 if wert else -1


def _aus_gegensatz(signals: dict, bullisch: str, bearisch: str) -> Optional[int]:
    """Zwei sich ausschließende Flags → Richtung."""
    if signals.get(bullisch):
        return 1
    if signals.get(bearisch):
        return -1
    return None


def _rsi_richtung(signals: dict) -> Optional[int]:
    """RSI im Mean-Reversion-Sinn: überverkauft = Kaufsignal (wie in scoring.py)."""
    if signals.get("rsi_oversold"):
        return 1
    if signals.get("rsi_overbought"):
        return -1
    return None  # Neutrale Zone ist keine Prognose


def _bollinger_richtung(signals: dict) -> Optional[int]:
    zustand = (signals.get("bollinger_state") or "").lower()
    if "unteren" in zustand:
        return 1
    if "oberen" in zustand:
        return -1
    return None


def _fvg_richtung(signals: dict) -> Optional[int]:
    bull = signals.get("unmitigated_bull")
    bear = signals.get("unmitigated_bear")
    if bull is None or bear is None or bull == bear:
        return None
    return 1 if bull > bear else -1


def _sentiment_richtung(signals: dict) -> Optional[int]:
    wert = signals.get("sentiment_avg")
    if wert is None:
        return None
    if wert > 0.05:
        return 1
    if wert < -0.05:
        return -1
    return None


def _earnings_richtung(signals: dict) -> Optional[int]:
    wert = signals.get("last_earnings_surprise")
    if wert is None:
        return None
    if wert > 0:
        return 1
    if wert < 0:
        return -1
    return None


def _stochastic_richtung(signals: dict) -> Optional[int]:
    """Mean-Reversion wie beim RSI: überverkauft = bullisch, überkauft = bearisch."""
    return _aus_gegensatz(signals, "stoch_oversold", "stoch_overbought")


def _rohwert(signals: dict, schluessel: Optional[str]) -> Optional[float]:
    """Rohgröße als Float. NaN und Unparsbares zählen als nicht gemessen.

    Bools werden ausgeschlossen: `True` als 1.0 zu lesen wäre genau die
    Rundung, um die es hier geht.
    """
    if not schluessel:
        return None
    wert = signals.get(schluessel)
    if wert is None or isinstance(wert, bool):
        return None
    try:
        zahl = float(wert)
    except (TypeError, ValueError):
        return None
    return None if zahl != zahl else zahl  # NaN != NaN


def _aus_rohwert(signals: dict, schluessel: str,
                 null_bearisch: bool = True) -> Optional[int]:
    """Richtung aus dem Vorzeichen der Rohgröße statt aus einem Bool.

    Korrigiert eine stille Fehlaufzeichnung bei OBV, VWMA und POC.
    `_score_volume` initialisiert `obv_bullish`/`vwap_bullish`/`poc_bullish`
    mit False und lässt sie dort stehen, wenn der Indikator gar nicht
    berechenbar war (kein VWAP mangels Volumen, kein OBV-Trend mangels
    Stützstellen). `_aus_bool` las dieses False als **bearisch** — der
    Snapshot trug damit ein Verkaufssignal, wo das Scoring nichts gezählt
    hatte (weder `cat_scores` noch `cat_max`).

    Über die Rohgröße ist der Fall sauber getrennt: kein Wert, keine Zeile.
    Das Vorzeichenverhalten bleibt identisch zu `_score_volume` — dessen
    else-Zweig zählt auch die exakte Null als bearisch, weshalb
    `null_bearisch` voreingestellt ist. Nur beim POC ist die Gleichheit ein
    eigener, neutraler Fall.
    """
    wert = _rohwert(signals, schluessel)
    if wert is None:
        return None
    if wert > 0:
        return 1
    if wert < 0:
        return -1
    return -1 if null_bearisch else None


def _signaltext(richtung: Optional[int]) -> str:
    if richtung is None:
        return "neutral"
    return "bullisch" if richtung > 0 else "bearisch"


# ADX fehlt hier bewusst: er misst Trendstärke, nicht Trendrichtung — als
# Prognose "steigt/fällt" ist er nicht auswertbar (scoring.py führt ihn
# konsequenterweise ebenfalls nur als Info-Indikator).
# Vierter Eintrag: zaehlt der Indikator in den Score? MACD wird in
# scoring.py bewusst NICHT gewertet (Redundanz mit dem SMA-Cross), erzeugte
# hier aber Zeilen mit beitrag_numeric ±1 und erschien im Leaderboard, als
# wäre er Teil des Systems. Er wird weiter gemessen — aber als INFO markiert,
# damit keine Gewichtungsentscheidung über einen wirkungslosen Indikator fällt.
# Fünfter Eintrag (BC-04): der Schlüssel der ROHGRÖSSE in `signals` — die
# gemessene Zahl in ihrer eigenen Einheit, nicht ihr Vorzeichen. Er entscheidet
# zugleich, ob eine Beobachtung überhaupt existiert (siehe
# `indikatoren_schreiben`). Bis hierher trugen drei der Instrumente gar keinen
# Wert-Schlüssel und drei weitere nur an ihren Extremen eine Zeile; genau
# deshalb ließen sich von acht nur zwei nachträglich stetig auswerten (§2h).
_SIGNAL_INDIKATOREN: tuple = (
    ("Trend (SMA 200)", "trend",
     lambda s: _aus_gegensatz(s, "trend_macro_bullish", "trend_macro_bearish"),
     "sma200_val", "trend_sma200_abstand_pct", True),
    ("SMA-Cross (20/50)", "trend",
     lambda s: _aus_gegensatz(s, "cross_bullish", "cross_bearish"),
     "sma50_val", "cross_spreizung_pct", True),
    ("MACD", "trend",
     lambda s: _aus_gegensatz(s, "macd_bullish", "macd_bearish"),
     None, "macd_histogramm_pct", False),
    ("FVG (Fair Value Gap)", "trend", _fvg_richtung,
     "unmitigated_bull", "fvg_saldo", True),
    ("RSI (14)", "oscillator", _rsi_richtung, "rsi_val", "rsi_val", True),
    ("Stochastic (14)", "oscillator", _stochastic_richtung,
     "stoch_val", "stoch_val", True),
    ("Bollinger Bänder", "oscillator", _bollinger_richtung,
     "bollinger_state", "bollinger_pct_b", True),
    ("OBV Trend", "volume", lambda s: _aus_rohwert(s, "obv_slope"),
     None, "obv_slope", True),
    ("VWMA (20T)", "volume", lambda s: _aus_rohwert(s, "vwma_abstand_pct"),
     None, "vwma_abstand_pct", True),
    # Kurs exakt auf dem POC ist keine Richtungsaussage — `_score_volume`
    # zählt diesen Fall weder in cat_scores noch in cat_max.
    ("Volumen-Cluster (POC)", "volume",
     lambda s: _aus_rohwert(s, "poc_abstand_pct", null_bearisch=False),
     None, "poc_abstand_pct", True),
    ("News Sentiment", "sentiment", _sentiment_richtung,
     "sentiment_avg", "sentiment_avg", True),
    ("Earnings Surprise", "sentiment", _earnings_richtung,
     "last_earnings_surprise", "last_earnings_surprise", True),
)


# Rohgrößen der Fundamental-Zeilen (Audit L4): Checklisten-Name → Schlüssel in
# `signals`. Richtung und Beitrag kommen weiter aus der Checkliste, damit die
# Schwellen nur in scoring.py stehen.
_FUNDAMENTAL_ROHWERTE: dict[str, str] = {
    "DCF Fair Value": "dcf_upside_pct",
    "Bilanzqualität": "bilanz_score",
    "Insider-Sentiment": "insider_netto_kaeufer",
    "Institutioneller Anteil": "institutionell_pct",
    "Analysten-Konsens": "analysten_mittel",
    "Dividende": "ausschuettungsquote_pct",
    "Nettoemission": "nettoemission_pct",
}


def indikatoren_schreiben(db: Session, snapshot: AnalyseSnapshot, score_result) -> int:
    """Legt die Indikator-Zeilen eines Snapshots an.

    Primärquelle ist ScoreResult.signals (verlässlich). Ergänzend werden
    Fundamental-Indikatoren aus der Checkliste übernommen, soweit sie einen
    Beitrag oder eine Rohgröße tragen. LIVE-Fundamentaldaten lassen sich nicht
    nachträglich aufzeichnen, deshalb zählt auch der neutrale Fall (L4).

    Returns:
        Anzahl geschriebener Indikator-Zeilen.
    """
    signals = getattr(score_result, "signals", None) or {}
    geschrieben = 0

    for (name, kategorie, richtung_fn, wert_schluessel, roh_schluessel,
         zaehlt_im_score) in _SIGNAL_INDIKATOREN:
        try:
            richtung = richtung_fn(signals)
        except Exception:
            richtung = None

        gemessen = _rohwert(signals, roh_schluessel)

        # BC-04: die ROHGRÖSSE entscheidet, ob eine Beobachtung existiert —
        # die Richtung nur, was sie zum Score beiträgt.
        #
        # Bisher stand hier `if richtung is None: continue`, und das warf zwei
        # verschiedene Fälle in denselben Topf: "nicht berechenbar" (kein RSI
        # mangels Historie) und "berechenbar, aber neutral" (RSI 47). Der
        # zweite ist eine vollwertige Beobachtung. Weil er verworfen wurde,
        # tragen von 274.840 Snapshots nur 30.216 eine RSI-Zeile — der
        # gesamte Mittelbereich, rund 89 %, existiert im Bestand nicht, und
        # eine Frage nach dem Verlauf des RSI war deshalb nie beantwortbar.
        #
        # Ein Instrument ohne Rohgröße (kein `roh_schluessel`, oder der Wert
        # ist None) bleibt beim alten Verhalten: dann trägt allein die
        # Richtung die Information, und ohne sie gibt es nichts zu schreiben.
        if gemessen is None and richtung is None:
            continue

        beitrag = float(richtung) if richtung is not None else 0.0

        rohwert = signals.get(wert_schluessel) if wert_schluessel else None
        db.add(AnalyseSnapshotIndikator(
            snapshot=snapshot,
            indikator_name=name,
            kategorie=kategorie,
            wert=(f"{rohwert:.2f}" if isinstance(rohwert, (int, float))
                  else str(rohwert)[:200] if rohwert is not None else None),
            signal_text=_signaltext(richtung),
            beitrag_raw=str(richtung if richtung is not None else 0),
            # 0.0 statt None für die neutrale Zeile: die bestehenden
            # Leaderboards filtern `beitrag_numeric != 0` und schließen sie
            # damit von selbst aus. NULL wäre dort nicht unterscheidbar von
            # den Info-Zeilen.
            beitrag_numeric=beitrag,
            wert_numeric=gemessen,
            granularitaet=(Granularitaet.INDIKATOR if zaehlt_im_score
                           else Granularitaet.INFO),
        ))
        geschrieben += 1

    # Fundamental-Indikatoren aus der Checkliste ergänzen
    for eintrag in (getattr(score_result, "checklist", None) or []):
        name = eintrag.get("Indikator") or ""
        kategorie = indikator_kategorie(name)
        if kategorie != "fundamental":
            continue
        beitrag_check = beitrag_parsen(eintrag.get("Beitrag"))
        name = _name_normalisieren(name) or name
        gemessen = _rohwert(signals, _FUNDAMENTAL_ROHWERTE.get(name))
        if not beitrag_check and gemessen is None:
            continue  # Weder Prognose noch Messwert
        db.add(AnalyseSnapshotIndikator(
            snapshot=snapshot,
            indikator_name=name,
            kategorie=kategorie,
            wert=str(eintrag.get("Wert", ""))[:200],
            signal_text=str(eintrag.get("Signal", ""))[:500],
            beitrag_raw=str(eintrag.get("Beitrag")),
            beitrag_numeric=beitrag_check,
            wert_numeric=gemessen,
            granularitaet=(Granularitaet.INFO if beitrag_check is None
                           else Granularitaet.INDIKATOR),
        ))
        geschrieben += 1

    # Die Serie teilt sich die Checklisten-Zeile mit der Ausschüttungsquote,
    # eine Zeile trägt aber nur eine Rohgröße.
    serie = _rohwert(signals, "dividenden_serie_jahre")
    if serie is not None:
        db.add(AnalyseSnapshotIndikator(
            snapshot=snapshot, indikator_name="Dividenden-Serie",
            kategorie="fundamental", wert=f"{serie:.0f} Jahre",
            signal_text="neutral", beitrag_raw="Info",
            wert_numeric=serie, granularitaet=Granularitaet.INFO,
        ))
        geschrieben += 1

    return geschrieben


# ---------------------------------------------------------------------------
# Signal-Erfassung
# ---------------------------------------------------------------------------

def richtung_aus_confidence(confidence: float) -> str:
    """Leitet das Richtungssignal aus der Confidence ab (Schwellen wie bisher)."""
    if confidence >= 60:
        return "KAUF"
    if confidence < 40:
        return "VERKAUF"
    return "NEUTRAL"


def signal_erfassen(
    db: Session,
    ticker: str,
    score_result,
    kurs: float,
    datenmodus: str = Datenmodus.LIVE,
    erstellt_von: str = ErstelltVon.SCHEDULER,
    zeitpunkt: Optional[datetime] = None,
    backfill_job_id: Optional[int] = None,
    commit: bool = True,
) -> Optional[AnalyseSnapshot]:
    """Schreibt ein ScoreResult als Snapshot inkl. Indikatoren und Outcomes.

    Zentrale Schreibfunktion der Engine — wird vom Live-Lauf, vom historischen
    Backfill und von der Analyse-Seite genutzt.

    Args:
        score_result: ScoreResult aus services/scoring.py
        kurs: Kurs zum Snapshot-Zeitpunkt
        datenmodus: LIVE (alle Kategorien) oder HISTORISCH (nur technische)
        zeitpunkt: Snapshot-Zeitpunkt (default: jetzt) — beim Replay das
                   historische Datum, NICHT die aktuelle Uhrzeit
        commit: False, wenn der Aufrufer die Transaktion selbst steuert
                (z.B. Backfill, der viele Snapshots gebündelt schreibt)

    Returns:
        Der erzeugte Snapshot, oder None bei ungültigen Eingaben.
    """
    if score_result is None:
        return None
    if not kurs or kurs <= 0:
        logger.warning("signal_erfassen(%s): ungültiger Kurs %s — verworfen.", ticker, kurs)
        return None

    zeitpunkt = zeitpunkt or utc_jetzt()

    snapshot = AnalyseSnapshot(
        ticker=ticker.upper(),
        snapshot_zeitpunkt=zeitpunkt,
        kurs_bei_snapshot=float(kurs),
        confidence=score_result.confidence,
        confidence_label=score_result.confidence_label,
        richtungssignal=richtung_aus_confidence(score_result.confidence),
        indikator_json=json.dumps(score_result.cat_scores),
        cat_max_json=json.dumps(score_result.cat_max),
        weights_json=json.dumps(score_result.weights),
        checklist_json=json.dumps(score_result.checklist, ensure_ascii=False),
        score_version=SCORE_VERSION,
        analyse_modus=AnalyseModus.NEUE_POSITION,
        datenmodus=datenmodus,
        erstellt_von=erstellt_von,
        backfill_job_id=backfill_job_id,
    )
    db.add(snapshot)

    # Einzelindikatoren normalisieren (Basis der Indikator-Auswertung)
    indikatoren_schreiben(db, snapshot, score_result)

    for outcome in outcomes_anlegen(snapshot):
        db.add(outcome)

    if commit:
        db.commit()

    return snapshot


# ---------------------------------------------------------------------------
# Kadenz-Regel
# ---------------------------------------------------------------------------

# Kürzester Horizont — bestimmt, wie oft ein Ticker überhaupt neu bewertet wird.
_MIN_HORIZONT = min(HORIZONTE_TAGE)


def ist_snapshot_faellig(db: Session, ticker: str,
                         richtung_neu: Optional[str] = None,
                         zeitpunkt: Optional[datetime] = None,
                         datenmodus: str = Datenmodus.LIVE) -> bool:
    """Prüft, ob für einen Ticker ein neuer Snapshot angelegt werden soll.

    Ohne diese Regel würde ein täglicher Lauf bei 7/30/90-Tage-Horizonten
    massiv überlappende, fast identische Beobachtungen erzeugen. Die Statistik
    sähe dann nach hunderten unabhängigen Stichproben aus, wäre real aber nur
    eine Handvoll — Trefferquoten würden dadurch scheinbar signifikant.

    Die Kadenz zählt JE DATENMODUS, und das ist keine Feinheit. LIVE und
    HISTORISCH sind zwei getrennte Messreihen derselben Engine: HISTORISCH
    kennt nur trend/volume/oscillator (+SMC), LIVE zusätzlich fundamental und
    sentiment. Die Auswertung mittelt sie nie gemeinsam — sie haben deutlich
    verschiedene Basisraten, und `vermischung_pruefen` weist eine Vermischung
    als solche aus.

    Würde ein rückdatierter HISTORISCH-Stichtag die LIVE-Reihe sperren, dann
    kostete jeder Aufhol-Replay genau die Beobachtungen, über die fundamental
    und sentiment überhaupt messbar sind. Für vergangene Stichtage sind diese
    beiden Kategorien nicht rekonstruierbar (Analystenkonsens und News von
    damals sind heute nicht mehr abrufbar), also auch nicht nachholbar: die
    LIVE-Reihe ist der einzige Weg, das größte ungemessene Gewicht des
    Einstiegs-Scores jemals zu prüfen.

    Fällig ist ein Ticker, wenn in DIESEM Datenmodus:
      - noch kein Snapshot existiert,
      - der kürzeste Horizont seit dem letzten Snapshot abgelaufen ist, oder
      - sich das technische Richtungssignal gegenüber dem letzten erfassten
        Gating geändert hat (echtes neues Ereignis; nur LIVE, siehe
        `_letzte_gating_richtung`).
    """
    zeitpunkt = zeitpunkt or utc_jetzt()

    letzter = (
        db.query(AnalyseSnapshot)
        .filter(AnalyseSnapshot.ticker == ticker.upper())
        .filter(AnalyseSnapshot.analyse_modus == AnalyseModus.NEUE_POSITION)
        .filter(AnalyseSnapshot.datenmodus == datenmodus)
        .order_by(AnalyseSnapshot.snapshot_zeitpunkt.desc())
        .first()
    )

    if letzter is None:
        return True

    if letzter.snapshot_zeitpunkt + timedelta(days=_MIN_HORIZONT) <= zeitpunkt:
        return True

    if richtung_neu and datenmodus == Datenmodus.LIVE:
        vorher = _letzte_gating_richtung(db, ticker)
        # Ohne Vergleichswert kein Richtungsauslöser — die Kadenz greift
        # spätestens nach _MIN_HORIZONT Tagen ohnehin.
        if vorher is not None and richtung_neu != vorher:
            return True

    return False


def _letzte_gating_richtung(db: Session, ticker: str) -> Optional[str]:
    """Technisches Richtungssignal des letzten erfassten Gating-Laufs.

    Vergleichswert für den Richtungswechsel — NICHT `richtungssignal` des
    letzten Snapshots: das stammt aus dem vollen Score (mit fundamental und
    sentiment), das Gating rechnet nur technisch. Die beiden weichen auf 40 %
    der LIVE-Zeilen ab, der „Wechsel" feuerte dort ohne Wechsel und reihte
    56 % der Folgepaare in weniger als sieben Tagen ein (Audit 2026-11-16, L3).

    Nur FERTIGE Einträge: ein fehlgeschlagener hat keine Beobachtung erzeugt,
    seine Richtung ist nie erfasst worden.
    """
    zeile = (
        db.query(SignalLiveQueue.richtung_gating)
        .filter(SignalLiveQueue.ticker == ticker.upper())
        .filter(SignalLiveQueue.status == BackfillStatus.FERTIG)
        .order_by(SignalLiveQueue.eingereiht_am.desc())
        .first()
    )
    return zeile[0] if zeile else None


# ---------------------------------------------------------------------------
# Phase A — günstiges Gating über das gesamte Universum
# ---------------------------------------------------------------------------

def gating_lauf(db: Session, tickers: Optional[list[str]] = None) -> dict:
    """Ermittelt per Batch-Download, welche Ticker neu bewertet werden müssen.

    Rechnet ausschließlich mit OHLCV-Daten (calc_technical_score) — ein
    Voll-Abruf je Ticker findet erst in Phase B statt, und nur für die
    tatsächlich fälligen.

    Returns:
        {"geprueft": n, "eingereiht": m, "ohne_daten": k}
    """
    from services.market_data_batch import batch_download_ohlcv
    from services.scoring import calc_technical_score
    from snapshot_engine.universe import aktives_universum

    if tickers is None:
        tickers = aktives_universum(db)

    if not tickers:
        logger.warning("Gating: leeres Universum — Lauf übersprungen.")
        return {"geprueft": 0, "eingereiht": 0, "ohne_daten": 0}

    logger.info("Gating: prüfe %d Ticker...", len(tickers))

    # Bereits eingereihte Ticker nicht doppelt aufnehmen
    bereits_offen = {
        row.ticker for row in db.query(SignalLiveQueue.ticker).filter(
            SignalLiveQueue.status == BackfillStatus.AUSSTEHEND).all()
    }

    kursdaten = batch_download_ohlcv(tickers, period="2y", min_bars=200,
                                     pause_sekunden=0.5)

    eingereiht = 0
    ohne_daten = 0
    jetzt = utc_jetzt()

    for ticker in tickers:
        if ticker in bereits_offen:
            continue

        hist = kursdaten.get(ticker)
        if hist is None:
            ohne_daten += 1
            continue

        try:
            technisch = calc_technical_score(hist)
        except Exception as e:
            logger.warning("Gating: technischer Score für %s fehlgeschlagen: %s",
                           ticker, e, exc_info=True)
            ohne_daten += 1
            continue

        if technisch is None:
            ohne_daten += 1
            continue

        richtung = richtung_aus_confidence(technisch.confidence)
        if not ist_snapshot_faellig(db, ticker, richtung_neu=richtung, zeitpunkt=jetzt):
            continue

        db.add(SignalLiveQueue(
            ticker=ticker,
            eingereiht_am=jetzt,
            status=BackfillStatus.AUSSTEHEND,
            richtung_gating=richtung,
        ))
        eingereiht += 1

    db.commit()
    logger.info("Gating abgeschlossen: %d fällig, %d ohne Daten (von %d geprüft).",
                eingereiht, ohne_daten, len(tickers))

    return {"geprueft": len(tickers), "eingereiht": eingereiht, "ohne_daten": ohne_daten}


# ---------------------------------------------------------------------------
# Phase B — teurer Voll-Abruf je fälligem Ticker
# ---------------------------------------------------------------------------

MAX_VERSUCHE = 3           # Voll-Analyse je Ticker (Phase B)
MAX_OUTCOME_VERSUCHE = 5   # Kursabruf je fälligem Outcome

# Fehlt der Kurs innerhalb dieser Frist nach Fälligkeit, zählt das nicht als
# Versuch — Feiertag oder verspätete Daten, kein endgültiger Ausfall.
OUTCOME_KARENZ_TAGE = 7

# Ab dieser UTC-Stunde ist der Tagesbar überall geschlossen (US 21:00 UTC).
BAR_GESCHLOSSEN_STUNDE_UTC = 23


def _bewertbar_ab(faellig: datetime) -> datetime:
    """Frühester Zeitpunkt, zu dem der bewertende Tagesbar geschlossen ist.

    `kurs_am_stichtag` sucht den ersten Bar AB dem Fälligkeitszeitpunkt. Trägt
    der eine Uhrzeit (LIVE), ist das der Bar des nächsten Handelstags — vorher
    gibt es ihn nicht, oder nur als laufenden Intraday-Bar. Bisher wurde schon
    am Fälligkeitstag abgefragt, und die fünf Versuche waren nach 15 Minuten
    aufgebraucht (Audit 2026-11-16, L1).
    """
    tag = faellig.date() + timedelta(days=1)
    while tag.weekday() >= 5:
        tag += timedelta(days=1)
    return datetime(tag.year, tag.month, tag.day, BAR_GESCHLOSSEN_STUNDE_UTC)


def queue_abarbeiten(db: Session, limit: int = 10,
                     pause_sekunden: float = 1.5) -> dict:
    """Arbeitet einen Teil der Live-Warteschlange ab (Voll-Analyse je Ticker).

    Bewusst begrenzt: der Job läuft im Intervall erneut, bis die Schlange leer
    ist. Ein Neustart der App setzt einfach dort fort, wo die DB steht.

    Returns:
        {"verarbeitet": n, "erfolgreich": m, "fehlgeschlagen": k, "offen": o}
    """
    import time

    from services.market_data import get_history, get_stock_details
    from services.scoring import calc_full_score

    offene = (
        db.query(SignalLiveQueue)
        .filter(SignalLiveQueue.status == BackfillStatus.AUSSTEHEND)
        .order_by(SignalLiveQueue.eingereiht_am)
        .limit(limit)
        .all()
    )

    if not offene:
        return {"verarbeitet": 0, "erfolgreich": 0, "fehlgeschlagen": 0, "offen": 0}

    erfolgreich = 0
    fehlgeschlagen = 0

    for index, eintrag in enumerate(offene):
        ticker = eintrag.ticker
        eintrag_id = eintrag.id

        try:
            hist = get_history(ticker, period="2y")
            if hist is None or hist.empty:
                raise ValueError("keine Kursdaten")

            details = get_stock_details(ticker)
            info = (details or {}).get("info", {})

            ergebnis = calc_full_score(hist=hist, info=info, ticker=ticker)
            if ergebnis is None:
                raise ValueError("calc_full_score lieferte None")

            snapshot = signal_erfassen(
                db, ticker, ergebnis,
                kurs=float(hist["Close"].iloc[-1]),
                datenmodus=Datenmodus.LIVE,
                erstellt_von=ErstelltVon.SCHEDULER,
                commit=False,
            )
            if snapshot is None:
                raise ValueError("Snapshot konnte nicht erstellt werden")

            eintrag.status = BackfillStatus.FERTIG
            eintrag.fehlermeldung = None
            db.commit()
            erfolgreich += 1
            logger.info("Live-Snapshot %s: Confidence %.1f%% → %s",
                        ticker, ergebnis.confidence, snapshot.richtungssignal)

        except Exception as e:
            # Rollback verwirft auch den Zählerstand — daher nach dem Rollback
            # frisch laden und erst dann hochzählen.
            db.rollback()
            erneut = db.get(SignalLiveQueue, eintrag_id)
            if erneut is not None:
                erneut.versuche = (erneut.versuche or 0) + 1
                erneut.fehlermeldung = str(e)[:500]
                if erneut.versuche >= MAX_VERSUCHE:
                    erneut.status = BackfillStatus.FEHLER
                    logger.error("Live-Snapshot %s endgültig fehlgeschlagen (%d Versuche): %s",
                                 ticker, erneut.versuche, e)
                else:
                    logger.warning("Live-Snapshot %s fehlgeschlagen (Versuch %d/%d): %s",
                                   ticker, erneut.versuche, MAX_VERSUCHE, e)
                db.commit()
            fehlgeschlagen += 1

        if pause_sekunden and index < len(offene) - 1:
            time.sleep(pause_sekunden)

    offen = (
        db.query(SignalLiveQueue)
        .filter(SignalLiveQueue.status == BackfillStatus.AUSSTEHEND)
        .count()
    )

    return {
        "verarbeitet": len(offene),
        "erfolgreich": erfolgreich,
        "fehlgeschlagen": fehlgeschlagen,
        "offen": offen,
    }


# ---------------------------------------------------------------------------
# Outcomes nachtragen
# ---------------------------------------------------------------------------

# Ab dieser Abweichung zwischen gespeichertem und rückbereinigtem Kurs liegt
# ein Kapitalereignis (Split, Reverse Split) nahe. Gewöhnliche Unterschiede —
# Intraday-Kurs vs. Tagesschluss, Dividendenbereinigung — bleiben klar darunter.
SPLIT_VERDACHT_SCHWELLE = 0.25


# Toleranz, um Wochenenden und Feiertage vor dem ersten Bar zu erlauben.
_ABDECKUNG_TOLERANZ_TAGE = 7


def _deckt_stichtag_ab(hist, stichtag: datetime) -> bool:
    """Prüft, ob die Kursreihe den Stichtag tatsächlich umfasst.

    Notwendig, weil `kurs_am_stichtag` für Daten VOR dem ersten Bar den ersten
    verfügbaren Kurs zurückgibt statt None — als Return-Basis wäre das ein
    falscher Startkurs ohne erkennbaren Fehler.
    """
    try:
        import pandas as pd

        if hist is None or hist.empty:
            return False

        erster = hist.index[0]
        ziel = pd.Timestamp(stichtag)
        if getattr(hist.index, "tz", None) is not None:
            ziel = (ziel.tz_localize(hist.index.tz) if ziel.tzinfo is None
                    else ziel.tz_convert(hist.index.tz))
        elif ziel.tzinfo is not None:
            ziel = ziel.tz_localize(None)

        return erster <= ziel + pd.Timedelta(days=_ABDECKUNG_TOLERANZ_TAGE)

    except (TypeError, ValueError, IndexError) as e:
        logger.debug("Abdeckungsprüfung fehlgeschlagen (%s): %s", stichtag, e)
        return False


def _basis_kurs_bestimmen(hist, snapshot) -> Optional[float]:
    """Basiskurs für die Return-Berechnung, aus derselben Reihe wie der Endkurs.

    Start- und Endkurs MÜSSEN aus einer gemeinsamen, einheitlich bereinigten
    Kursreihe stammen. Sonst vergleicht der Return zwei verschiedene
    Anpassungsbasen, und ein Split zwischen Snapshot und Fälligkeit erzeugt
    einen Scheinverlust in Höhe des Split-Verhältnisses.

    Fällt auf den gespeicherten Snapshot-Kurs zurück, wenn die Historie den
    Snapshot-Tag nicht hergibt — dann gilt die alte, split-anfällige Semantik,
    was protokolliert wird.
    """
    from services.market_data_batch import kurs_am_stichtag

    gespeichert = snapshot.kurs_bei_snapshot

    basis = None
    if hist is not None and snapshot.snapshot_zeitpunkt is not None:
        # `kurs_am_stichtag` sucht den nächsten Handelstag NACH dem Stichtag.
        # Liegt der Stichtag vor dem ersten Bar (späte IPO, lückenhafter
        # Download), liefert searchsorted Position 0 — also den ersten
        # verfügbaren Kurs, ohne dass die Lücke erkennbar wäre. Als Basis wäre
        # das ein stillschweigend falscher Startkurs, deshalb hier prüfen.
        if _deckt_stichtag_ab(hist, snapshot.snapshot_zeitpunkt):
            basis = kurs_am_stichtag(hist, snapshot.snapshot_zeitpunkt)

    if basis is None or basis <= 0:
        if not gespeichert or gespeichert <= 0:
            return None
        logger.warning(
            "Outcome %s: kein Kurs zum Snapshot-Tag %s in der Historie — "
            "nutze gespeicherten Kurs %.4f (split-anfällig).",
            snapshot.ticker,
            snapshot.snapshot_zeitpunkt.date() if snapshot.snapshot_zeitpunkt else "?",
            gespeichert)
        return float(gespeichert)

    # Große Abweichung meldet ein Kapitalereignis — der rückbereinigte Wert
    # ist der richtige, aber es soll sichtbar sein, dass er abweicht.
    if gespeichert and gespeichert > 0:
        abweichung = abs(basis - gespeichert) / gespeichert
        if abweichung >= SPLIT_VERDACHT_SCHWELLE:
            logger.warning(
                "Outcome %s: Basiskurs %.4f weicht um %.0f %% vom gespeicherten "
                "Kurs %.4f ab — vermutlich Split/Kapitalmaßnahme. Rückbereinigter "
                "Kurs wird verwendet.",
                snapshot.ticker, basis, abweichung * 100, gespeichert)

    return float(basis)


def outcomes_nachtragen(db: Session, limit: int = 500) -> int:
    """Trägt Kursergebnisse für fällige Outcomes nach.

    WICHTIG — bewertet wird mit dem Kurs zum FÄLLIGKEITSDATUM, nicht mit dem
    aktuellen Kurs. Ein 30-Tage-Horizont, der vor Wochen fällig wurde, würde
    sonst faktisch die Rendite bis heute messen und wäre als
    "30-Tage-Ergebnis" schlicht falsch — genau die Art stiller Verfälschung,
    die diese Engine eigentlich aufdecken soll.

    Returns:
        Anzahl nachgetragener Outcomes.
    """
    from services.market_data_batch import batch_download_ohlcv, kurs_am_stichtag

    jetzt = utc_jetzt()

    # Vorfilter in SQL (`_bewertbar_ab` liegt immer > 1 Tag nach Fälligkeit),
    # die genaue Grenze in Python.
    faellige = [
        o for o in (
            db.query(AnalyseSnapshotOutcome)
            .filter(AnalyseSnapshotOutcome.ausgewertet.is_(False))
            .filter(AnalyseSnapshotOutcome.faellig_am <= jetzt - timedelta(days=1))
            .filter(AnalyseSnapshotOutcome.versuche < MAX_OUTCOME_VERSUCHE)
            .order_by(AnalyseSnapshotOutcome.faellig_am)
            .limit(limit)
            .all()
        )
        if _bewertbar_ab(o.faellig_am) <= jetzt
    ]

    if not faellige:
        logger.info("Outcomes: nichts fällig.")
        return 0

    # Snapshots gebündelt laden (vermeidet N+1-Abfragen)
    snapshot_ids = {o.snapshot_id for o in faellige}
    snapshots = {
        s.id: s for s in db.query(AnalyseSnapshot).filter(
            AnalyseSnapshot.id.in_(snapshot_ids)).all()
    }

    tickers = sorted({snapshots[o.snapshot_id].ticker
                      for o in faellige if o.snapshot_id in snapshots})
    if not tickers:
        return 0

    # Zeitfenster muss auch die SNAPSHOT-Zeitpunkte abdecken, nicht nur die
    # Fälligkeiten: der Basiskurs für den Return wird aus derselben
    # split-/dividendenbereinigten Reihe gelesen wie der Fälligkeitskurs
    # (siehe unten). Ohne den früheren Startpunkt fehlt diese Basis.
    frueheste = min(
        [s.snapshot_zeitpunkt for s in snapshots.values() if s.snapshot_zeitpunkt]
        or [min(o.faellig_am for o in faellige)]
    )
    start = frueheste - timedelta(days=10)

    logger.info("Outcomes: %d fällige Einträge für %d Ticker (ab %s).",
                len(faellige), len(tickers), start.date())

    kursdaten = batch_download_ohlcv(tickers, start=start,
                                     end=jetzt + timedelta(days=1),
                                     pause_sekunden=0.5)

    # Vergleichsindizes (P1-04). Das sind vier Reihen statt 611 — der Aufwand
    # fällt neben dem Ticker-Download nicht ins Gewicht.
    from snapshot_engine.benchmark import (
        benchmark_fuer, benchmark_reihen_laden, benoetigte_benchmarks,
    )
    benchmark_reihen = benchmark_reihen_laden(
        benoetigte_benchmarks(tickers), start, jetzt + timedelta(days=1))

    nachgetragen = 0

    for outcome in faellige:
        snapshot = snapshots.get(outcome.snapshot_id)
        if snapshot is None:
            continue

        hist = kursdaten.get(snapshot.ticker)
        kurs = kurs_am_stichtag(hist, outcome.faellig_am) if hist is not None else None

        if kurs is None:
            if jetzt - outcome.faellig_am < timedelta(days=OUTCOME_KARENZ_TAGE):
                continue  # Feiertag/verspätete Daten — später erneut, ohne Versuch
            # Kein Kurs verfügbar (z.B. delisteter Ticker). Zähler hochsetzen,
            # damit solche Einträge nicht bei jedem Drain-Lauf erneut abgefragt
            # werden — nach MAX_OUTCOME_VERSUCHE fallen sie dauerhaft raus.
            outcome.versuche = (outcome.versuche or 0) + 1
            if outcome.versuche >= MAX_OUTCOME_VERSUCHE:
                logger.warning(
                    "Outcome %s (%dT, fällig %s) endgültig nicht auswertbar — "
                    "keine Kursdaten nach %d Versuchen.",
                    snapshot.ticker, outcome.horizont_tage,
                    outcome.faellig_am.date(), outcome.versuche)
            continue

        # Basiskurs aus DERSELBEN Reihe wie der Fälligkeitskurs lesen.
        # `snapshot.kurs_bei_snapshot` wurde live gespeichert und liegt auf der
        # damaligen Anpassungsbasis; der frische Download ist auf HEUTE
        # rückbereinigt. Ein Split dazwischen (z.B. 4:1) ließe den Return sonst
        # als −75 % erscheinen und würde als Signal-Fehlschlag verbucht.
        basis = _basis_kurs_bestimmen(hist, snapshot)
        if basis is None:
            outcome.versuche = (outcome.versuche or 0) + 1
            continue

        outcome.outcome_kurs = kurs
        outcome.basis_kurs = basis
        outcome.outcome_return = round((kurs - basis) / basis * 100, 2)
        outcome.outcome_zeitpunkt = outcome.faellig_am
        outcome.ausgewertet = True
        outcome.war_erfolgreich = erfolg_bewerten(
            snapshot.richtungssignal, basis, kurs)

        # Marktrendite über dasselbe Fenster. Schlägt sie fehl, bleibt das
        # Outcome trotzdem ausgewertet — die absolute Bewertung steht für sich,
        # und ein fehlender Benchmark darf sie nicht blockieren.
        outcome.benchmark_ticker = benchmark_fuer(snapshot.ticker)
        outcome.benchmark_return = _benchmark_return(
            benchmark_reihen, outcome.benchmark_ticker,
            snapshot.snapshot_zeitpunkt, outcome.faellig_am)

        nachgetragen += 1

    db.commit()
    logger.info("Outcomes: %d nachgetragen.", nachgetragen)
    return nachgetragen


def _benchmark_return(reihen: dict, benchmark: Optional[str],
                      von, bis) -> Optional[float]:
    """Indexrendite über dasselbe Fenster wie das Outcome, gerundet."""
    if not benchmark or von is None or bis is None:
        return None
    from snapshot_engine.benchmark import rendite
    wert = rendite(reihen.get(benchmark), von, bis)
    return None if wert is None else round(wert, 2)


# ---------------------------------------------------------------------------
# Manueller Komplettlauf (Dashboard-Button)
# ---------------------------------------------------------------------------

def manueller_lauf(db: Session, queue_limit: int = 10) -> dict:
    """Führt Gating, einen Teil der Warteschlange und die Outcomes aus.

    Für den "jetzt ausführen"-Button. Der reguläre Betrieb läuft über den
    Scheduler.
    """
    gating = gating_lauf(db)
    queue = queue_abarbeiten(db, limit=queue_limit)
    outcomes = outcomes_nachtragen(db)

    return {
        "gating": gating,
        "queue": queue,
        "outcomes_nachgetragen": outcomes,
    }
