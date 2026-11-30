"""
tests/test_gating_nachholen.py — Der verpasste Gating-Lauf wird am selben Abend nachgeholt.

Die LIVE-Reihe wächst nur über das tägliche Gating, und das hing bisher an
genau einer Minute: lief die App um 18:30 nicht, war der Tag verloren (10 von
17 Tagen bis 2026-11-30). Getestet wird die Entscheidung `nachholen_noetig`
und dass `_gating_job` den Merker nur nach einem erfolgreichen Lauf setzt —
ein falsch gesetzter Merker verschluckt den Tag still.
"""

from datetime import date, datetime

import pytest

from snapshot_engine import scheduler
from snapshot_engine.scheduler import BERLIN, GATING_LETZTER_LAUF_KEY, nachholen_noetig

HEUTE = date(2026, 11, 30)
GESTERN = date(2026, 11, 29)


def _um(stunde: int, minute: int) -> datetime:
    return datetime(2026, 11, 30, stunde, minute, tzinfo=BERLIN)


@pytest.mark.parametrize("jetzt, letzter, erwartet", [
    (_um(17, 0), GESTERN, False),   # vor der Uhrzeit: der Cron kommt noch
    (_um(18, 30), GESTERN, True),   # genau zur Uhrzeit gestartet
    (_um(18, 36), GESTERN, True),   # der Fall vom 2026-11-30
    (_um(23, 59), GESTERN, True),   # spät am Abend: gilt noch
    (_um(19, 0), HEUTE, False),     # heute schon gelaufen
    (_um(19, 0), None, True),       # noch nie gelaufen (Merker fehlt)
    (_um(0, 5), GESTERN, False),    # nach Mitternacht: nicht den Vortag nachholen
])
def test_nachholen_noetig(jetzt, letzter, erwartet):
    assert nachholen_noetig(jetzt, letzter, uhrzeit="18:30") is erwartet


def test_andere_uhrzeit_aus_konfiguration():
    assert nachholen_noetig(_um(19, 0), GESTERN, uhrzeit="20:00") is False
    assert nachholen_noetig(_um(20, 0), GESTERN, uhrzeit="20:00") is True


@pytest.fixture
def merker(monkeypatch):
    """Fängt Setting-Schreibzugriffe ab und ersetzt die DB-Session."""
    geschrieben: dict[str, str] = {}
    monkeypatch.setattr(scheduler, "set_setting",
                        lambda key, value: geschrieben.__setitem__(key, value))

    class _Session:
        def close(self):
            pass

    monkeypatch.setattr(scheduler, "get_session", lambda: _Session())
    return geschrieben


def test_erfolgreicher_lauf_setzt_merker(merker, monkeypatch):
    monkeypatch.setattr("snapshot_engine.snapshot_service.gating_lauf",
                        lambda db: {"eingereiht": 0, "geprueft": 592})
    scheduler._gating_job()
    assert merker[GATING_LETZTER_LAUF_KEY] == datetime.now(BERLIN).date().isoformat()


def test_fehlgeschlagener_lauf_setzt_keinen_merker(merker, monkeypatch):
    def _kaputt(db):
        raise RuntimeError("Batch-Download fehlgeschlagen")

    monkeypatch.setattr("snapshot_engine.snapshot_service.gating_lauf", _kaputt)
    scheduler._gating_job()
    assert GATING_LETZTER_LAUF_KEY not in merker


@pytest.mark.parametrize("wert, erwartet", [
    ("2026-11-29", GESTERN),
    (None, None),
    ("kaputt", None),
])
def test_merker_lesen(monkeypatch, wert, erwartet):
    monkeypatch.setattr(scheduler, "get_setting", lambda key: wert)
    assert scheduler._letzter_gating_lauf() == erwartet
