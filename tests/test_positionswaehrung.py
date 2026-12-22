"""
tests/test_positionswaehrung.py — eine Währung je Rechnung (Audit A6).

Der aktuelle Kurs der Positionsseite steht in EUR, die Kursreihe kam in
Originalwährung dazu: bei einem Dollar-Titel lagen SMA-Abstand, Drawdown und
ATR-Stops um den Wechselkurs daneben.
"""

import numpy as np
import pandas as pd
import pytest

from routers import analysis
from services import forex
from services.forex import dcf_umrechnen, get_rate_to_eur, kurse_umrechnen
from services.scoring import calc_technical_score

FX = 0.8


def _reihe(bars=500):
    zufall = np.random.default_rng(7)
    close = 100 * np.exp(np.cumsum(zufall.normal(0.0004, 0.015, bars)))
    return pd.DataFrame(
        {"Open": close, "High": close * 1.01, "Low": close * 0.99,
         "Close": close, "Volume": zufall.integers(1e5, 1e6, bars).astype(float)},
        index=pd.bdate_range(end="2026-12-22", periods=bars))


def test_umrechnung_laesst_original_und_volumen_unberuehrt():
    usd = _reihe()
    vorher = usd.copy()
    eur = kurse_umrechnen(usd, FX)
    pd.testing.assert_frame_equal(usd, vorher)
    assert eur["Close"].iloc[-1] == pytest.approx(usd["Close"].iloc[-1] * FX)
    pd.testing.assert_series_equal(eur["Volume"], usd["Volume"])


@pytest.mark.parametrize("faktor", [0.8, 0.0062, 0.0117])
def test_score_haengt_nicht_an_der_waehrung(faktor):
    """Sonst bekäme eine Position einen anderen Score als der Snapshot."""
    usd = calc_technical_score(_reihe())
    eur = calc_technical_score(kurse_umrechnen(_reihe(), faktor))
    assert eur.confidence == usd.confidence
    assert eur.cat_scores == usd.cat_scores


def test_dcf_kurse_in_eur_prozente_unveraendert():
    dcf = {"fair_value": 100.0, "fair_value_low": 80.0, "fair_value_high": 120.0,
           "current_price": 50.0, "upside_pct": 100.0}
    assert dcf_umrechnen(dcf, FX) == {
        "fair_value": 80.0, "fair_value_low": 64.0, "fair_value_high": 96.0,
        "current_price": 40.0, "upside_pct": 100.0}
    assert dcf_umrechnen(None, FX) is None


def test_pence_sind_ein_hundertstel_pfund(monkeypatch):
    monkeypatch.setattr(forex, "get_live_rate_to_eur", {"GBP": 1.2}.get)
    assert get_rate_to_eur("GBP") == 1.2
    assert get_rate_to_eur("GBp") == pytest.approx(0.012)


def test_positionsseite_rechnet_durchgehend_in_eur(monkeypatch):
    """Abstand zur SMA 20 und ATR in EUR; der Kurs steht auf dem Schlusskurs."""
    usd = _reihe()
    kurs_usd = float(usd["Close"].iloc[-1])
    details = {
        "stats": {"current_price": round(kurs_usd * FX, 2), "currency": "USD",
                  "fx_rate": FX},
        "info": {}, "hist_1y": usd.tail(252), "hist_2y": usd}
    monkeypatch.setattr(analysis, "resolve_ticker", lambda t: {"ticker": t})
    monkeypatch.setattr(analysis, "cached_stock_details", lambda t: details)
    uebergeben = {}

    def _summary(stats, hist, **k):
        uebergeben["hist"] = hist
        return {}
    monkeypatch.setattr(analysis, "calc_technical_summary", _summary)
    monkeypatch.setattr("services.scoring.calc_full_score", lambda *a, **k: None)

    ctx = analysis._build_position_analysis_context(
        "TEST", "", 80.0, 10, None, None, "mittel")
    pos = ctx["pos_data"]
    sma20 = usd["Close"].rolling(20).mean().iloc[-1]
    assert pos["sma20_dist"] == pytest.approx((kurs_usd / sma20 - 1) * 100, abs=0.02)
    assert uebergeben["hist"]["Close"].iloc[-1] == pytest.approx(kurs_usd * FX)


def test_neuberechnung_kennt_die_stop_historie(monkeypatch):
    """P4: ohne Einstiegs-Stop verschwand das R-Multiple beim Wechsel der
    Positionsgröße, obwohl sich an der Position nichts geändert hatte."""
    from services import watchlist
    monkeypatch.setattr(watchlist, "initialer_stop", lambda p: 90.0)
    monkeypatch.setattr(watchlist, "vorheriger_stop", lambda p: 95.0)
    assert analysis._stop_historie("abc") == {
        "initial_stop": 90.0, "previous_stop": 95.0}
    assert analysis._stop_historie("") == {}
