"""
tests/test_versionen_und_waehrung.py — Entscheidungen vom 2026-12-22.

Auswertung je Score-Version statt gemischt, Kaufpreise überall in EUR,
SEC-Quartale automatisch nachladen (aber nie neben dem Abendlauf).
"""

from datetime import date, datetime, timedelta

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, InsiderGeschaeft, NettoemissionKennzahl
from services import forex, insider, watchlist
from services.nettoemission import faellige_ticker, naechste_portion
from snapshot_engine.auswertung import (
    auf_version_begrenzen, kennzahlen_berechnen, versionen_ermitteln,
)
from snapshot_engine.models import (
    AnalyseModus, AnalyseSnapshot, AnalyseSnapshotOutcome, Datenmodus,
)
from snapshot_engine.scheduler import BERLIN, sec_abruf_faellig


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    AnalyseSnapshot.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


# ---------------------------------------------------------------------------
# Score-Versionen
# ---------------------------------------------------------------------------

def _snapshots(db, anzahl, version, rendite):
    for _ in range(anzahl):
        s = AnalyseSnapshot(
            ticker="AAA", snapshot_zeitpunkt=datetime(2025, 1, 2),
            kurs_bei_snapshot=100.0, confidence=65.0, richtungssignal="KAUF",
            datenmodus=Datenmodus.HISTORISCH, score_version=version,
            analyse_modus=AnalyseModus.NEUE_POSITION)
        db.add(s)
        db.flush()
        db.add(AnalyseSnapshotOutcome(
            snapshot_id=s.id, horizont_tage=7, ausgewertet=True,
            faellig_am=datetime(2025, 1, 9), outcome_return=rendite,
            benchmark_return=0.0, war_erfolgreich=rendite > 0))
    db.commit()


def test_versionen_werden_getrennt_ausgewertet(db):
    """2.2.0 nur Treffer, 2.4.0 nur Fehlschläge: gemischt wären es 60 %."""
    _snapshots(db, 60, "2.2.0", 5.0)
    _snapshots(db, 40, "2.4.0", -5.0)
    assert versionen_ermitteln(db) == [("2.2.0", 60), ("2.4.0", 40)]

    for version, quote, n in (("2.2.0", 100.0, 60), ("2.4.0", 0.0, 40)):
        with sessionmaker(bind=db.get_bind())() as eigene:
            auf_version_begrenzen(eigene, version)
            werte = kennzahlen_berechnen(eigene)["horizonte"][7]
        assert (werte["trefferquote"], werte["n"]) == (quote, n)

    # Die Begrenzung hängt an der Session, nicht am Modell.
    assert kennzahlen_berechnen(db)["horizonte"][7]["n"] == 100


# ---------------------------------------------------------------------------
# Kaufpreise in EUR
# ---------------------------------------------------------------------------

def test_portfolio_rechnet_eur_nicht_noch_einmal_um(monkeypatch):
    """Kauf 100 EUR, Kurs 110 EUR: +10 EUR je Stück, auch beim Dollar-Titel."""
    monkeypatch.setattr(forex, "get_live_rate_to_eur", lambda w: 0.5)
    offen = [{"ticker": "MSFT", "position": {"buy_price": 100.0, "quantity": 2}}]
    zu = [{"ticker": "AAPL", "position": {
        "buy_price": 50.0, "sell_price": 60.0, "quantity": 1,
        "sell_date": "2026-12-01"}}]
    monkeypatch.setattr(watchlist, "get_open_positions", lambda: offen)
    monkeypatch.setattr(watchlist, "get_closed_positions", lambda: zu)
    s = watchlist.calc_portfolio_summary({"MSFT": 110.0})
    assert (s["total_invested"], s["total_value"]) == (200.0, 220.0)
    assert (s["unrealized_pnl"], s["realized_pnl"]) == (20.0, 10.0)


def _forex(monkeypatch, kurse):
    class _Ticker:
        def __init__(self, paar):
            self.paar = paar

        def history(self, **_):
            return kurse
    monkeypatch.setattr(forex.yf, "Ticker", _Ticker)


def test_kursreihe_mit_dem_wechselkurs_des_tages(monkeypatch):
    """Der 6. Januar fehlt in der Wechselkursreihe: es gilt der Vortag."""
    _forex(monkeypatch, pd.DataFrame(
        {"Close": [0.9, 0.8]},
        index=pd.DatetimeIndex(["2026-01-05", "2026-01-07"], tz="Europe/London")))
    tage = pd.DatetimeIndex(["2026-01-05", "2026-01-06", "2026-01-07"])
    reihe = pd.Series([100.0, 100.0, 100.0], index=tage)
    assert list(forex.kursreihe_in_eur(reihe, "USD")) == pytest.approx([90, 90, 80])
    assert list(forex.kursreihe_in_eur(reihe, "GBp")) == pytest.approx([.9, .9, .8])
    assert forex.kursreihe_in_eur(reihe, "EUR") is reihe


def test_kursreihe_ohne_wechselkurshistorie(monkeypatch):
    _forex(monkeypatch, pd.DataFrame())
    monkeypatch.setattr(forex, "get_live_rate_to_eur", lambda w: 0.5)
    reihe = pd.Series([100.0], index=pd.DatetimeIndex(["2026-01-05"]))
    with pytest.warns(UserWarning):
        assert list(forex.kursreihe_in_eur(reihe, "USD")) == [50.0]


# ---------------------------------------------------------------------------
# SEC-Daten
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("stand, heute, erwartet", [
    (datetime(2026, 9, 30), date(2026, 12, 22), []),            # Q4 läuft noch
    (datetime(2026, 9, 30), date(2027, 1, 1), [(2026, 4)]),
    (datetime(2026, 9, 30), date(2027, 5, 1), [(2026, 4), (2027, 1)]),
])
def test_nur_abgeschlossene_quartale(db, monkeypatch, stand, heute, erwartet):
    db.add(InsiderGeschaeft(ticker="AAA", accession="a", sec_sk="1", code="P",
                            trans_datum=stand, bekannt_ab=stand, wert=1.0))
    db.commit()
    assert insider.fehlende_quartale(db, heute) == erwartet

    abgefragt = []
    monkeypatch.setattr(insider, "quartal_laden",
                        lambda j, q, cache=True: abgefragt.append((j, q)))
    assert insider.auffrischen(db, heute) == 0
    assert abgefragt == erwartet


def test_ohne_bestand_kein_automatischer_erstaufbau(db):
    assert insider.fehlende_quartale(db, date(2027, 1, 1)) == []


@pytest.mark.parametrize("uhrzeit, letzte, offen, erwartet", [
    ((9, 0), None, 0, True),
    ((9, 0), "2026-12-21", 0, True),
    ((9, 0), "2026-12-22", 0, False),     # heute schon gefragt
    ((9, 0), None, 3, False),             # Warteschlange arbeitet
    ((17, 29), None, 0, True),
    ((17, 30), None, 0, False),           # kurz vor dem Abendlauf
    ((19, 30), None, 0, False),
    ((19, 31), None, 0, True),
])
def test_insider_pruefung_weicht_dem_abendlauf_aus(uhrzeit, letzte, offen, erwartet):
    jetzt = datetime(2026, 12, 22, *uhrzeit, tzinfo=BERLIN)
    assert sec_abruf_faellig(jetzt, letzte, offen, uhrzeit="18:30") is erwartet


@pytest.mark.parametrize("letzte, erwartet", [
    (None, True), ("2026-12-16", False), ("2026-12-15", True)])
def test_nettoemission_beginnt_woechentlich_eine_runde(letzte, erwartet):
    jetzt = datetime(2026, 12, 22, 9, 0, tzinfo=BERLIN)
    assert sec_abruf_faellig(jetzt, letzte, 0, 7, "18:30") is erwartet


def test_runde_in_portionen_ohne_luecke_und_mit_ende():
    faellig, merker, gesehen = list("ABCDE"), "", []
    while True:
        portion, merker = naechste_portion(faellig, merker, 2)
        gesehen += portion
        if not merker:
            break
        faellig = [t for t in faellig if t != portion[0]]   # frisch geladen
    assert gesehen == list("ABCDE")
    assert naechste_portion([], "", 2) == ([], "")


def test_sec_job_laedt_portion_und_merkt_sich_den_stand(db, monkeypatch):
    from services import nettoemission
    from snapshot_engine import scheduler
    werte, geladen = {}, []
    monkeypatch.setattr(scheduler, "get_session", lambda: db)
    monkeypatch.setattr(scheduler, "get_setting", werte.get)
    monkeypatch.setattr(scheduler, "set_setting", werte.__setitem__)
    monkeypatch.setattr(scheduler, "sec_abruf_faellig",
                        lambda j, letzte, *a, **k: letzte is None)
    monkeypatch.setattr(scheduler, "NETTOEMISSION_PORTION", 2)
    monkeypatch.setattr(nettoemission, "faellige_ticker", lambda *a: list("ABC"))
    monkeypatch.setattr(nettoemission, "nettoemission_backfill",
                        lambda s, t, **k: geladen.append(t) or {"neu": 0})
    for _ in range(3):
        scheduler._nettoemission_auffrischen()
    assert geladen == [["A", "B"], ["C"]]      # der dritte Lauf ist gesperrt


def test_nettoemission_fragt_nur_faellige_ticker_ab(db):
    heute = date(2026, 12, 22)
    for ticker, tage in (("NEU", 100), ("ALT", 400), ("BEIDES", 100), ("BEIDES", 465)):
        ende = datetime(2026, 12, 22) - timedelta(days=tage)
        db.add(NettoemissionKennzahl(
            ticker=ticker, cik="1", periode_ende=ende, bekannt_ab=ende,
            accession="x", konzept="k", aktien=1.0, aktien_vorjahr=1.0,
            nettoemission=0.0, quelle="t", geladen_am=ende))
    db.commit()
    assert faellige_ticker(db, heute) == ["ALT"]
