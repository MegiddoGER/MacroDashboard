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
        "freeCashflow": 60e9,
        "sharesOutstanding": NUR_KLASSE_A,
        "impliedSharesOutstanding": ALLE_GATTUNGEN,
        "currentPrice": 170.0,
        "marketCap": ALLE_GATTUNGEN * 170.0,
        "revenueGrowth": 0.0,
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
