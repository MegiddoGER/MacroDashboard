"""
tests/test_nettoemission_abzug.py — Abzug für starke Emittenten (D4).

Ein Meidungsfilter: nur das oberste Fünftel verliert Punkte, kleine Firmen
mehr als große, und niemand gewinnt welche.
"""

from datetime import datetime, timedelta
from math import log

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database
from database import Base, KursHistorie, NettoemissionKennzahl
from services import cache_core, nettoemission
from services.nettoemission import abzug_gewicht, bewertung_laden, emittenten_schwelle
from services.scoring import ScoreResult, _score_nettoemission

HEUTE = datetime.now()


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    monkeypatch.setattr(database, "get_session", lambda: session)
    cache_core._emittenten_schwelle_cache.clear()
    yield session
    cache_core._emittenten_schwelle_cache.clear()
    engine.dispose()


def _firma(db, ticker, faktor, umsatz=None, bekannt_vor=100):
    """`faktor` = Aktienzahl gegen das Vorjahr, `umsatz` in Dollar je Tag."""
    db.add(NettoemissionKennzahl(
        ticker=ticker, cik="1", periode_ende=HEUTE - timedelta(days=bekannt_vor + 40),
        bekannt_ab=HEUTE - timedelta(days=bekannt_vor), accession=ticker,
        konzept="k", aktien=faktor, aktien_vorjahr=1.0, nettoemission=log(faktor),
        quelle="t", geladen_am=HEUTE))
    if umsatz is not None:
        for tag in range(5):
            db.add(KursHistorie(ticker=ticker, datum=HEUTE - timedelta(days=tag),
                                schluss=10.0, volumen=umsatz / 10, angepasst=True,
                                quelle="t", geladen_am=HEUTE))


@pytest.fixture
def bestand(db):
    """100 Firmen mit 0 bis 9,9 % Emission: die Fünftelgrenze liegt bei 7,9 %."""
    for i in range(100):
        _firma(db, f"F{i:03d}", 1 + i / 1000)
    _firma(db, "KLEIN", 1.30, umsatz=2e6)
    _firma(db, "GROSS", 1.30, umsatz=5e9)
    _firma(db, "WINZIG", 1.30, umsatz=5e4)
    _firma(db, "RUECK", 0.95, umsatz=2e6)
    _firma(db, "VERALTET", 1.30, umsatz=2e6, bekannt_vor=800)
    db.commit()


@pytest.mark.parametrize("umsatz, gewicht", [
    (None, 0.0), (5e4, 0.0), (1e6, 1.0), (5.6e6, 1.0), (11.8e6, 0.6),
    (309.1e6, 0.4), (1e10, 0.4)])
def test_gewicht_faellt_mit_der_groesse(umsatz, gewicht):
    assert abzug_gewicht(umsatz) == pytest.approx(gewicht)


def test_schwelle_ist_das_oberste_fuenftel(db, bestand):
    assert emittenten_schwelle(db, HEUTE) == pytest.approx(log(1.082), abs=0.003)


def test_schwelle_braucht_eine_grundgesamtheit(db):
    _firma(db, "EINE", 1.5)
    db.commit()
    assert emittenten_schwelle(db, HEUTE) is None


@pytest.mark.parametrize("ticker, abzug", [
    ("KLEIN", 1.0), ("GROSS", 0.4), ("WINZIG", 0.0), ("RUECK", 0.0)])
def test_nur_starke_emittenten_verlieren_punkte(bestand, ticker, abzug):
    result = ScoreResult()
    _score_nettoemission(ticker, result)
    assert result.cat_scores["fundamental"] == pytest.approx(-abzug)
    assert result.cat_max["fundamental"] == pytest.approx(abzug)
    zeile, = result.checklist
    assert zeile["Beitrag"] == (f"-{abzug}" if abzug else "0")


@pytest.mark.parametrize("ticker", ["VERALTET", "FEHLT", "SAP.DE"])
def test_ohne_gueltige_kennzahl_keine_zeile(bestand, ticker):
    result = ScoreResult()
    _score_nettoemission(ticker, result)
    assert result.checklist == []
    assert bewertung_laden(ticker) is None


def test_gewichte_stammen_aus_dem_training():
    """Aus dem Holdout nachgestellte Gewichte entwerteten seine Bestätigung."""
    assert nettoemission._ABZUG_GEWICHT == (1.0, 0.6, 0.55, 0.5, 0.45, 0.4)
