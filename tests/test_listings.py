"""
tests/test_listings.py — Listing-Verzeichnis als Historie (D5).

Der teuerste Fehler hier wäre ein stiller: fällt eine Quelle aus, dürfen nicht
tausende Titel als delistet gelten.
"""

from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database
from database import Base, Listing
from services import listings, market_data
from services.listings import gelistet_am, historie_fortschreiben

TAG1, TAG2, TAG3 = date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _bestand(anzahl=100):
    return {f"T{i:03d}": (f"Firma {i}", "NYSE") for i in range(anzahl)}


def _kuerzel(df):
    return set(df["Kürzel"])


def test_abgang_bleibt_mit_enddatum_erhalten(db):
    alle = _bestand()
    historie_fortschreiben(db, alle, TAG1, True)
    ohne = {k: v for k, v in alle.items() if k != "T007"}
    assert historie_fortschreiben(db, ohne, TAG2, True) == {
        "neu": 0, "geaendert": 0, "entfernt": 1}

    assert "T007" in _kuerzel(gelistet_am(db, TAG1))
    assert "T007" not in _kuerzel(gelistet_am(db, TAG2))
    assert "T007" not in _kuerzel(gelistet_am(db))
    assert db.query(Listing).count() == 100


def test_unveraenderter_stand_schreibt_nichts(db):
    historie_fortschreiben(db, _bestand(), TAG1, True)
    assert historie_fortschreiben(db, _bestand(), TAG2, True) == {
        "neu": 0, "geaendert": 0, "entfernt": 0}


def test_wiedervergebenes_kuerzel_bekommt_eine_zweite_zeile(db):
    alle = _bestand()
    ohne = {k: v for k, v in alle.items() if k != "T007"}
    historie_fortschreiben(db, alle, TAG1, True)
    historie_fortschreiben(db, ohne, TAG2, True)
    historie_fortschreiben(db, {**ohne, "T007": ("Andere AG", "NASDAQ")}, TAG3, True)

    def name(tag):
        df = gelistet_am(db, tag)
        return df.loc[df["Kürzel"] == "T007", "Name"].tolist()
    assert (name(TAG1), name(TAG2), name(TAG3)) == (["Firma 7"], [], ["Andere AG"])


def test_umbenennung_ist_kein_abgang(db):
    historie_fortschreiben(db, _bestand(), TAG1, True)
    neu = {**_bestand(), "T001": ("Neuer Name", "NASDAQ")}
    assert historie_fortschreiben(db, neu, TAG2, True)["geaendert"] == 1
    assert len(gelistet_am(db)) == 100


def test_quellenausfall_ist_kein_delisting(db):
    historie_fortschreiben(db, _bestand(), TAG1, True)
    rest = {k: v for k, v in _bestand().items() if k != "T007"}
    assert historie_fortschreiben(db, rest, TAG2, False)["entfernt"] == 0
    assert len(gelistet_am(db)) == 100


def test_unplausibel_viele_abgaenge_werden_verworfen(db):
    """Sechs von hundert: mehr als fünf Prozent an einem Tag."""
    historie_fortschreiben(db, _bestand(), TAG1, True)
    assert historie_fortschreiben(db, _bestand(94), TAG2, True)["entfernt"] == 0
    assert historie_fortschreiben(db, _bestand(95), TAG2, True)["entfernt"] == 5


def test_abruf_scheitert_letzter_stand_gilt(db, monkeypatch):
    historie_fortschreiben(db, {"NA": ("Nano Labs", "NASDAQ")}, TAG1, True)
    monkeypatch.setattr(database, "get_session", lambda: db)
    monkeypatch.setattr(listings, "ist_frisch", lambda: False)
    vermerkt = []
    monkeypatch.setattr(listings, "stand_vermerken", lambda: vermerkt.append(1))

    def _kaputt():
        raise OSError("kein Netz")
    monkeypatch.setattr(market_data, "_listings_abrufen", _kaputt)

    assert market_data.get_stock_listings()["Kürzel"].tolist() == ["NA"]
    assert vermerkt == []


def test_frisch_heisst_juenger_als_ein_tag(monkeypatch):
    monkeypatch.setattr(listings, "get_setting", lambda k: "2026-12-22T10:00:00")
    assert listings.ist_frisch(datetime(2026, 12, 23, 9, 59))
    assert not listings.ist_frisch(datetime(2026, 12, 23, 10, 0))
