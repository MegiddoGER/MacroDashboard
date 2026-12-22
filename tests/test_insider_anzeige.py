"""
tests/test_insider_anzeige.py — A4: Insider-Anzeige aus der SEC-Tabelle.

Yahoos `insider_purchases` zählte Zuteilungen und Ausübungen als Käufe (MSFT:
17 „Käufe“ gegen 2 echte) und gab daraus +1 und „starkes Vertrauenssignal“
auf 39 % der LIVE-Snapshots. Geprüft wird: gezählt werden Personen aus der
SEC-Tabelle, das Fenster endet am Datenstand des Bestands und nicht heute,
und der Eintrag trägt nichts zum Score bei, auch nicht zum Nenner.
"""

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database
from database import Base, InsiderGeschaeft
from services import fundamental
from services.insider import KAUF, VERKAUF, anzeige_kennzahl
from services.scoring import ScoreResult, _score_fundamental

DATENSTAND = datetime(2026, 3, 31)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False,
                           expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _geschaeft(db, ticker, bekannt_ab, owner, code, nr, cik=None):
    db.add(InsiderGeschaeft(
        ticker=ticker, accession=f"acc-{nr}", sec_sk=str(nr),
        owner_cik=owner, trans_datum=bekannt_ab, bekannt_ab=bekannt_ab,
        code=code, wert=1000.0, issuer_cik=cik))


@pytest.fixture
def bestand(db):
    """MSFT: zwei Käufer, zwei Verkäufer (einer davon dreimal), ein Kauf vor
    dem Fenster. Der Datenstand kommt von einem anderen Ticker."""
    zeilen = [
        ("MSFT", datetime(2026, 2, 18), "k1", KAUF),
        ("MSFT", datetime(2026, 1, 5), "k2", KAUF),
        ("MSFT", datetime(2026, 3, 9), "v1", VERKAUF),
        ("MSFT", datetime(2026, 3, 10), "v1", VERKAUF),
        ("MSFT", datetime(2026, 3, 11), "v1", VERKAUF),
        ("MSFT", datetime(2025, 11, 20), "v2", VERKAUF),
        ("MSFT", datetime(2025, 8, 1), "alt", KAUF),      # vor dem Fenster
        ("NVDA", DATENSTAND, "n1", VERKAUF),
        ("AAPL", datetime(2025, 6, 1), "a1", VERKAUF),    # nur alt
    ]
    for nr, (t, d, o, c) in enumerate(zeilen):
        _geschaeft(db, t, d, o, c, nr)
    db.commit()
    return db


def test_personen_im_fenster_bis_zum_datenstand(bestand):
    k = anzeige_kennzahl(bestand, "msft")
    assert k == {"kaeufer": 2, "verkaeufer": 2, "datenstand": DATENSTAND}


def test_meldung_am_datenstand_zaehlt(bestand):
    assert anzeige_kennzahl(bestand, "NVDA")["verkaeufer"] == 1


def test_leeres_fenster_zeigt_null(bestand):
    assert anzeige_kennzahl(bestand, "AAPL") == {
        "kaeufer": 0, "verkaeufer": 0, "datenstand": DATENSTAND}


def test_unbekannter_ticker_ohne_eintrag(bestand):
    assert anzeige_kennzahl(bestand, "SAP.DE") is None


@pytest.fixture
def ohne_yahoo(monkeypatch, bestand):
    for name in ("calc_dcf_valuation", "calc_balance_sheet_quality",
                 "get_insider_institutional", "get_analyst_consensus",
                 "calc_dividend_analysis"):
        monkeypatch.setattr(fundamental, name, lambda *a, **k: None)
    monkeypatch.setattr(database, "get_session", lambda: bestand)


def test_insider_ist_info_ohne_score(ohne_yahoo):
    result = ScoreResult()
    _score_fundamental({"sector": "Technology"}, "MSFT", result)

    zeilen = [z for z in result.checklist if z["Indikator"] == "Insider-Sentiment"]
    assert zeilen == [{
        "Indikator": "Insider-Sentiment",
        "Wert": "2 Käufer / 2 Verkäufer",
        "Signal": "SEC Form 4, 6 Mon. bis 31.03.2026",
        "Beitrag": "Info"}]
    assert result.cat_scores["fundamental"] == 0
    assert result.cat_max["fundamental"] == 0
    assert not any("Insider" in t for t in result.fundamental_text_parts)


def test_ohne_sec_daten_keine_zeile(ohne_yahoo):
    result = ScoreResult()
    _score_fundamental({"sector": "Technology"}, "SAP.DE", result)
    assert not any(z["Indikator"] == "Insider-Sentiment" for z in result.checklist)


def test_neuer_sec_pfad_zuerst_alter_als_rueckfall(monkeypatch):
    """Ab 2026Q2 liegt der Datensatz unter einem neuen Pfad. Ein 404 dort darf
    nicht als „nicht veröffentlicht“ gelten, solange der alte Pfad liefert."""
    import requests
    from types import SimpleNamespace
    from services import insider

    abgerufen = []

    def get(url, **_):
        abgerufen.append(url)
        if "datastandardsinnovation" in url:
            return SimpleNamespace(status_code=404, content=b"")
        return SimpleNamespace(status_code=200, content=b"zip")

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(insider, "ABSTAND_SEKUNDEN", 0)
    assert insider.quartal_laden(2025, 4, cache=False) == b"zip"
    assert [("datastandardsinnovation" in u) for u in abgerufen] == [True, False]


def test_xetra_notierung_findet_den_us_emittenten(monkeypatch, bestand):
    """Die Seite löst MSFT zu MSF.DE auf, die SEC-Tabelle führt nur MSFT."""
    from services import insider, ticker_zuordnung
    monkeypatch.setattr(database, "get_session", lambda: bestand)
    monkeypatch.setattr(ticker_zuordnung, "us_ticker_fuer",
                        lambda db, t: {"MSF.DE": "MSFT"}.get(t))
    assert insider.anzeige_laden("MSF.DE")["kaeufer"] == 2
    assert insider.anzeige_laden("NVDA")["verkaeufer"] == 1


def test_aktiengattungen_eines_emittenten_zaehlen_zusammen(bestand):
    """Alphabet meldet unter GOOG und GOOGL; GOOG allein zeigte 0 und 0."""
    for nr, (ticker, cik, owner) in enumerate([
            ("GOOG", "1652044", "g1"), ("GOOGL", "1652044", "g2"),
            ("GOOGL", "1652044", "g1"), ("FREMD", "999", "x")], start=100):
        _geschaeft(bestand, ticker, datetime(2026, 3, 1), owner, VERKAUF,
                   nr, cik)
    bestand.commit()
    for ticker in ("GOOG", "GOOGL"):
        assert anzeige_kennzahl(bestand, ticker)["verkaeufer"] == 2
