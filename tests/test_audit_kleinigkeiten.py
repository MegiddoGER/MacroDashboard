"""Kleinere Befunde aus dem Audit 2026-11-16, Abschnitt 5."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from services import market_data
from services.risk import sortino_ratio
from services.valuation import (
    calc_auto_metrics, calc_hardware_cycle, determine_sector_category,
)


@pytest.mark.parametrize("sektor,industrie,erwartet", [
    ("Technology", "Semiconductors", "hardware"),
    ("Technology", "Computer Hardware", "hardware"),
    ("Technology", "Software - Application", "tech"),
    ("Consumer Cyclical", "Auto Manufacturers", "auto"),
    ("Financial Services", "Banks - Diversified", "finanzen"),
])
def test_industrie_geht_vor_sektor(sektor, industrie, erwartet):
    """NVDA lief unter „Rule of 40“, der Hardware-Zweig war unerreichbar."""
    kategorie, _ = determine_sector_category(
        {"sector": sektor}, {"info": {"industry": industrie}})
    assert kategorie == erwartet


def _yahoo(monkeypatch, bilanz, guv):
    monkeypatch.setattr(market_data.yf, "Ticker", lambda t: SimpleNamespace(
        balance_sheet=bilanz, income_stmt=guv))


def test_umschlag_aus_demselben_geschaeftsjahr(monkeypatch):
    alt, neu, nur_guv = (pd.Timestamp(f"{j}-12-31") for j in (2024, 2025, 2026))
    _yahoo(monkeypatch,
           pd.DataFrame({neu: [200.0, 20.0], alt: [100.0, 10.0]},
                        index=["Total Assets", "Inventory"]),
           pd.DataFrame({nur_guv: [999.0, 999.0], neu: [100.0, 60.0], alt: [80.0, 50.0]},
                        index=["Total Revenue", "Cost Of Revenue"]))
    assert market_data.get_umschlagshaeufigkeit("X") == {
        "kapital": pytest.approx(0.5), "lager": pytest.approx(3.0)}


def test_umschlag_fehlt_statt_null(monkeypatch):
    """Ohne Lagerbestand gibt es keinen Lagerumschlag, nicht 0,0."""
    neu = pd.Timestamp("2025-12-31")
    _yahoo(monkeypatch,
           pd.DataFrame({neu: [200.0, np.nan]}, index=["Total Assets", "Inventory"]),
           pd.DataFrame({neu: [100.0]}, index=["Total Revenue"]))
    assert market_data.get_umschlagshaeufigkeit("X") == {
        "kapital": pytest.approx(0.5), "lager": None}
    _yahoo(monkeypatch, pd.DataFrame(), pd.DataFrame())
    assert market_data.get_umschlagshaeufigkeit("X") == {}
    assert calc_hardware_cycle({}, {})["inventory_turnover"] is None


def test_effizienter_kapitalallokator_ist_erreichbar():
    info = {"trailingPE": 8.0, "returnOnAssets": 0.06}
    assert calc_auto_metrics(info, {"kapital": 0.65})["is_efficient_allocator"] is True
    ohne = calc_auto_metrics(info, {})
    assert ohne["asset_turnover"] is None
    assert ohne["is_efficient_allocator"] is False


def test_history_ohne_zeilen_ohne_schlusskurs(monkeypatch):
    """Eine leere Tageszeile von Yahoo ließ 116 LIVE-Snapshots scheitern."""
    index = pd.date_range("2026-08-26", periods=3, tz="America/New_York")
    roh = pd.DataFrame({"Close": [10.0, 11.0, np.nan]}, index=index)
    monkeypatch.setattr(market_data.yf, "Ticker", lambda t: SimpleNamespace(
        history=lambda period: roh))
    hist = market_data.get_history("X")
    assert list(hist["Close"]) == [10.0, 11.0]
    assert hist.index.tz is None
    monkeypatch.setattr(market_data.yf, "Ticker", lambda t: SimpleNamespace(
        history=lambda period: roh.tail(1)))
    assert market_data.get_history("X") is None


def test_sortino_zaehlt_die_hoehe_der_verluste():
    """Zwei gleich hohe Verlusttage streuen nicht, sind aber Risiko."""
    renditen = np.array([0.02, -0.01, 0.02, -0.01])
    # Mittel 0,005; Abweichung nach unten sqrt(2 * 0,0001 / 4) = 0,0070711
    assert sortino_ratio(renditen, 0.0) == pytest.approx(
        0.005 / 0.00707107 * 252 ** 0.5, abs=0.01)


def test_sortino_ohne_verlusttag_ist_unbestimmt():
    assert sortino_ratio(np.array([0.01, 0.02]), 0.0) is None
    assert sortino_ratio(np.array([]), 0.0) is None
