"""
tests/test_score_fenster.py — Seite und Snapshot bewerten dasselbe (Audit A7).

Die Seite rechnete auf einem Jahr, der Snapshot auf zweien, und die Zahl
offener Fair Value Gaps wuchs mit dem Fenster. Beides ergab für dieselbe Aktie
verschiedene Scores.
"""

import pandas as pd
import pytest

from services.market_data import _zwei_jahre
from smc.indicators import FVG_LOOKBACK_BARS, analyze_smc


def _treppe(bars: int) -> pd.DataFrame:
    """Alle zehn Bars ein Kurssprung nach oben, der nie geschlossen wird."""
    basis = [100.0 + 5 * (i // 10) for i in range(bars)]
    return pd.DataFrame(
        {"Open": basis, "High": [b + 1 for b in basis],
         "Low": [b - 1 for b in basis], "Close": basis,
         "Volume": [1000] * bars},
        index=pd.bdate_range(end="2026-12-22", periods=bars))


def test_fvg_zahl_haengt_nicht_an_der_fensterlaenge():
    lang = _treppe(500)
    zahlen = {n: analyze_smc(lang.tail(n))["stats"]["unmitigated_bullish"]
              for n in (260, 400, 500)}
    assert len(set(zahlen.values())) == 1
    assert zahlen[500] > 0


def test_aelteres_gap_zaehlt_nicht_mehr():
    """Ein einziger Sprung, einmal innerhalb und einmal außerhalb der Grenze."""
    def zahl(bars_seit_sprung):
        # Leicht steigend statt flach: ein Plateau macht jeden Bar zum
        # Swing-Hoch und lässt die EQH-Suche über alle Paare laufen.
        n = 100 + bars_seit_sprung
        kurse = [100.0 + 0.01 * i + (20 if i >= 100 else 0) for i in range(n)]
        df = pd.DataFrame({"High": [k + 1 for k in kurse],
                           "Low": [k - 1 for k in kurse], "Close": kurse},
                          index=pd.bdate_range(end="2026-12-22", periods=len(kurse)))
        return analyze_smc(df)["stats"]["unmitigated_bullish"]
    assert zahl(FVG_LOOKBACK_BARS - 10) > 0
    assert zahl(FVG_LOOKBACK_BARS + 10) == 0


def test_zwei_jahre_aus_der_fuenfjahresreihe():
    heute = pd.Timestamp.now(tz="America/New_York").normalize()
    index = pd.bdate_range(end=heute, periods=1300)
    fuenf = pd.DataFrame({"Close": range(1300)}, index=index)
    zwei = _zwei_jahre(fuenf, fuenf.tail(252))
    assert zwei.index[0] >= heute - pd.DateOffset(years=2)
    assert zwei.index[-1] == fuenf.index[-1]
    assert 515 <= len(zwei) <= 525


def test_ohne_fuenfjahresreihe_gilt_das_eine_jahr():
    ein_jahr = pd.DataFrame({"Close": [1.0]})
    assert _zwei_jahre(pd.DataFrame(), ein_jahr) is ein_jahr


@pytest.mark.parametrize("indikator,signal,erwartet", [
    ("MACD", "Bullishes kurzfristiges Momentum", "Gewinne laufen lassen"),
    ("MACD", "Bearishes kurzfristiges Momentum", "Stop-Loss überprüfen"),
    ("OBV Trend", "Akkumulation (Kaufdruck vorhanden)", "Institutionelle Käufe"),
    ("OBV Trend", "Distribution (Verkaufsdruck vorhanden)", "Abfluss erkennbar"),
    ("OBV Trend", "Kein klarer Volumentrend", "neutral"),
])
def test_positionsrelevanz_folgt_dem_signal(indikator, signal, erwartet):
    """P3: der Vergleich mit leerem Text war immer wahr, alles las bullisch."""
    from services.position_analysis import generate_position_relevance
    zeile = generate_position_relevance(
        [{"Indikator": indikator, "Signal": signal}], {"pnl_pct": 5.0})[0]
    assert erwartet in zeile["Positionsrelevanz"]


@pytest.mark.parametrize("zeile,erwartet", [
    ({"Indikator": "Bollinger Bänder", "Wert": "Am oberen Rand",
      "Signal": "Kurs technisch überdehnt"}, "Teilverkauf"),
    ({"Indikator": "Bollinger Bänder", "Wert": "Am unteren Rand",
      "Signal": "Kurs stark abgestraft"}, "Kurs stark abgestraft"),
    ({"Indikator": "Bollinger Bänder", "Wert": "Im Kanal",
      "Signal": "Normale Volatilität"}, "Normale Volatilität"),
    ({"Indikator": "DCF Fair Value", "Wert": "12,00 (+3.0%)",
      "Signal": "Fair bewertet ≈"}, "Fair bewertet"),
    ({"Indikator": "DCF Fair Value", "Wert": "12,00 (+400.0%)",
      "Signal": "Nicht belastbar: kein Beta"}, "keine Aussage"),
    ({"Indikator": "Insider-Sentiment", "Wert": "0 Käufer / 17 Verkäufer",
      "Signal": "SEC Form 4, 6 Mon. bis 30.09.2026"}, "Nur zur Information"),
])
def test_positionsrelevanz_liest_das_richtige_feld(zeile, erwartet):
    """Bollinger steht in `Wert`; ein unbrauchbarer DCF ist nicht „fair“."""
    from services.position_analysis import generate_position_relevance
    ergebnis = generate_position_relevance([zeile], {"pnl_pct": 5.0})[0]
    assert erwartet in ergebnis["Positionsrelevanz"]
