"""
tests/test_dcf.py — DCF-Bewertung (`services.fundamental.calc_dcf_valuation`).

Audit A2: FCF, Schulden und Cash gelten für das ganze Unternehmen, also muss
auch die Aktienzahl alle Gattungen zählen. `sharesOutstanding` zählt nur die
gelistete Gattung, `impliedSharesOutstanding` alle (Marktkapitalisierung durch
Kurs). Gegen Yahoo geprüft am 2026-12-08: gleich bei Apple, SAP, TSMC; 2,09×
bei Alphabet, 2,43× bei VW Vz., 2,67× bei Henkel Vz., 1,51× bei Berkshire B.

Das Szenario ist von Hand gerechnet: FCF 60 Mrd. ohne Wachstum, keine Schulden
(EK-Anteil auf 95 % gekappt), risikofreier Zins 4 %, Beta 1 → WACC 9,23125 %,
Endwachstum 3 % (Kommunikation) → Unternehmenswert 869,777 Mrd.
"""

import pytest

from services import fundamental
from services.fundamental import calc_dcf_valuation

ALLE_GATTUNGEN = 12_294_000_000
NUR_KLASSE_A = 5_888_000_000     # GOOGL
NUR_KLASSE_C = 5_579_000_000     # GOOG


@pytest.fixture(autouse=True)
def _fester_zins(monkeypatch):
    """Der risikofreie Zins käme sonst live von Yahoo."""
    monkeypatch.setattr(fundamental, "_get_live_risk_free_rate", lambda: 0.04)


def _alphabet(**abweichend) -> dict:
    info = {
        "fcf_jahreswerte": [60e9, 60e9, 60e9],
        "sharesOutstanding": NUR_KLASSE_A,
        "impliedSharesOutstanding": ALLE_GATTUNGEN,
        "currentPrice": 170.0,
        "marketCap": ALLE_GATTUNGEN * 170.0,
        "umsatz_jahreswerte": [350e9] * 4,
        "beta": 1.0,
        "totalDebt": 0,
        "totalCash": 0,
        "sector": "Communication Services",
    }
    info.update(abweichend)
    return info


@pytest.mark.parametrize("gelistet", [NUR_KLASSE_A, NUR_KLASSE_C])
def test_mehrere_gattungen_teilen_durch_alle_aktien(gelistet):
    """Beide Alphabet-Gattungen ergeben denselben Wert je Aktie.

    Mit der Zahl nur einer Gattung kämen 147,72 (−13,1 %, "fair bewertet")
    bzw. 155,90 heraus statt 70,75 (−58,4 %, "überbewertet") — der Fehler
    verschiebt den Fundamental-Score um einen Punkt.
    """
    dcf = calc_dcf_valuation(_alphabet(sharesOutstanding=gelistet))
    assert dcf["fair_value"] == 70.75
    assert dcf["upside_pct"] == -58.4


@pytest.mark.parametrize("implied", [None, 0])
def test_ohne_implizite_aktienzahl_gilt_die_gelistete(implied):
    """Liefert Yahoo das Feld nicht, bleibt es bei `sharesOutstanding`."""
    dcf = calc_dcf_valuation(_alphabet(
        sharesOutstanding=ALLE_GATTUNGEN, impliedSharesOutstanding=implied))
    assert dcf["fair_value"] == 70.75


def test_ohne_aktienzahl_kein_wert():
    """Unbekannt bleibt unbekannt — kein Wert je Aktie von 0,00."""
    assert calc_dcf_valuation(_alphabet(
        sharesOutstanding=None, impliedSharesOutstanding=None)) is None


# ---------------------------------------------------------------------------
# A1 — Free Cashflow aus den Jahresabschlüssen
# ---------------------------------------------------------------------------

def test_yahoos_fcf_feld_wird_ignoriert():
    """MSFT stand am 2026-12-22 mit 3 statt 67 Mrd. im Info-Feld."""
    assert calc_dcf_valuation(_alphabet(freeCashflow=3e9))["fair_value"] == 70.75


def test_mittel_der_letzten_drei_jahre():
    """90/60/30 ergibt im Mittel 60; das vierte Jahr zählt nicht mehr."""
    dcf = calc_dcf_valuation(_alphabet(fcf_jahreswerte=[90e9, 60e9, 30e9, 900e9]))
    assert dcf["fcf"] == 60e9
    assert dcf["fair_value"] == 70.75


@pytest.mark.parametrize("jahre", [None, [], [60e9]])
def test_ohne_zwei_jahresabschluesse_kein_wert(jahre):
    assert calc_dcf_valuation(_alphabet(
        fcf_jahreswerte=jahre, freeCashflow=60e9)) is None


def test_negatives_mittel_bleibt_als_proxy_gekennzeichnet():
    dcf = calc_dcf_valuation(_alphabet(
        fcf_jahreswerte=[-5e9, 1e9], totalRevenue=600e9))
    assert dcf["is_proxy_fcf"] is True
    assert dcf["fcf"] == 60e9


@pytest.mark.parametrize("branche", [
    {"sector": "Financial Services", "industry": "Banks - Diversified"},
    {"sector": "Real Estate", "industry": "REIT - Retail"},
])
def test_finanzwerte_und_reits_ohne_dcf(branche):
    assert calc_dcf_valuation(_alphabet(**branche)) is None


# ---------------------------------------------------------------------------
# A3 — Berichts- und Handelswährung
# ---------------------------------------------------------------------------

@pytest.fixture
def kurse(monkeypatch):
    from services import forex
    monkeypatch.setattr(forex, "get_live_rate_to_eur",
                        {"EUR": 1.0, "USD": 0.8, "TWD": 0.025, "GBP": 1.2}.get)


def _in_waehrung(faktor, **abweichend):
    """Dasselbe Unternehmen, Bilanzgrößen mit `faktor` in fremder Währung."""
    return _alphabet(fcf_jahreswerte=[60e9 * faktor] * 3,
                     totalDebt=200e9 * faktor, totalCash=50e9 * faktor,
                     **abweichend)


def test_twd_bilanz_gegen_usd_kurs(kurse):
    """32 TWD je USD: Wert je Aktie, Upside und WACC wie ohne Fremdwährung."""
    usd = calc_dcf_valuation(_in_waehrung(1))
    twd = calc_dcf_valuation(_in_waehrung(
        32, currency="USD", financialCurrency="TWD"))
    for feld in ("fair_value", "fair_value_low", "fair_value_high",
                 "upside_pct", "wacc", "equity_weight"):
        assert twd[feld] == pytest.approx(usd[feld])


def test_londoner_kurs_in_pence(kurse):
    """17.000 GBp sind 170 GBP — ohne Untereinheit wäre alles 99 % zu teuer."""
    gbp = calc_dcf_valuation(_in_waehrung(1))
    pence = calc_dcf_valuation(_in_waehrung(
        1, currency="GBp", financialCurrency="GBP", currentPrice=17_000.0))
    assert pence["upside_pct"] == gbp["upside_pct"]
    assert pence["fair_value"] == pytest.approx(gbp["fair_value"] * 100, abs=1)


def test_ohne_wechselkurs_kein_wert(kurse):
    """Kein statischer Ersatzkurs: unbekannt bleibt unbekannt."""
    assert calc_dcf_valuation(_in_waehrung(
        1, currency="USD", financialCurrency="ARS")) is None


# ---------------------------------------------------------------------------
# Geprüfte Eingaben (Score 2.4.0)
# ---------------------------------------------------------------------------

def test_wachstum_aus_den_jahresabschluessen_nicht_aus_dem_quartal():
    """BP: Quartal +41 %, über die Jahre schrumpfend. 100 → 72,9 in drei Jahren
    sind −10 % im Jahr, gekappt auf −5 %."""
    dcf = calc_dcf_valuation(_alphabet(
        umsatz_jahreswerte=[72.9, 80, 90, 100, 1], revenueGrowth=0.41))
    assert dcf["growth_used"] == -5.0
    assert fundamental.umsatzwachstum_pro_jahr(
        [72.9, 80, 90, 100, 1]) == pytest.approx(-0.10)
    assert dcf["nicht_belastbar"] == []


@pytest.mark.parametrize("roh, benutzt", [(-0.214, 0.5), (0.0, 0.5), (1.2, 1.2), (2.4, 2.0)])
def test_beta_in_grenzen(roh, benutzt):
    dcf = calc_dcf_valuation(_alphabet(beta=roh))
    assert dcf["beta_used"] == benutzt
    assert dcf["nicht_belastbar"] == []


@pytest.mark.parametrize("abweichend", [
    {"beta": None}, {"beta": float("nan")},
    {"umsatz_jahreswerte": []}, {"umsatz_jahreswerte": [350e9]},
    {"umsatz_jahreswerte": [350e9, 0.0]},
    {"currentPrice": 10.0},      # Wert je Aktie rund 70: über +200 %
])
def test_ungepruefte_ergebnisse_zaehlen_nicht(abweichend):
    dcf = calc_dcf_valuation(_alphabet(**abweichend))
    assert len(dcf["nicht_belastbar"]) == 1
    assert dcf["margin_of_safety"] is False


def test_nicht_belastbarer_dcf_ohne_wirkung_im_score(monkeypatch):
    from services.scoring import ScoreResult, _score_fundamental
    for name in ("get_insider_institutional", "get_analyst_consensus",
                 "calc_dividend_analysis", "calc_balance_sheet_quality"):
        monkeypatch.setattr(fundamental, name, lambda *a, **k: None)
    result = ScoreResult()
    _score_fundamental(_alphabet(currentPrice=10.0), "GOOGL", result)
    assert result.cat_scores["fundamental"] == 0
    assert result.cat_max["fundamental"] == 0
    assert "dcf_upside_pct" not in result.signals
    zeile = next(z for z in result.checklist if z["Indikator"] == "DCF Fair Value")
    assert zeile["Signal"].startswith("Nicht belastbar")


def test_proxy_dcf_zaehlt_nicht_im_positions_score():
    from services.position_scoring import calc_position_scores
    from services.position_types import PositionMetrics, ValidationResult

    def bewertung(dcf):
        return calc_position_scores({}, {}, ValidationResult(),
                                    PositionMetrics(), dcf_data=dcf).valuation
    assert bewertung({"upside_pct": 50.0, "is_proxy_fcf": True}) is None
    assert bewertung({"upside_pct": 50.0, "is_proxy_fcf": False}) == 85
    assert bewertung({"upside_pct": 300.0, "nicht_belastbar": ["x"]}) is None
