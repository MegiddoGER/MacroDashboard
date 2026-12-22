"""
tests/test_vorsprung_startseite.py — Kennzahl der Startseite (Audit W6).

Die Karte zeigte eine Trefferquote ohne Bezugspunkt und aus allen Beständen,
den Holdout eingeschlossen.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from snapshot_engine.auswertung import kennzahlen
from snapshot_engine.models import (
    AnalyseModus, AnalyseSnapshot, AnalyseSnapshotOutcome, Datenmodus,
)

GRENZE = datetime(2025, 4, 20)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    AnalyseSnapshot.metadata.create_all(engine)
    monkeypatch.setattr(kennzahlen, "grenze_lesen", lambda: GRENZE)
    return sessionmaker(bind=engine)()


def _zeilen(db, anzahl, signal, rendite, zeitpunkt, datenmodus=Datenmodus.HISTORISCH):
    for _ in range(anzahl):
        snapshot = AnalyseSnapshot(
            ticker="AAA", snapshot_zeitpunkt=zeitpunkt, kurs_bei_snapshot=100.0,
            confidence=65.0, richtungssignal=signal, datenmodus=datenmodus,
            analyse_modus=AnalyseModus.NEUE_POSITION)
        db.add(snapshot)
        db.flush()
        db.add(AnalyseSnapshotOutcome(
            snapshot_id=snapshot.id, horizont_tage=7, ausgewertet=True,
            faellig_am=zeitpunkt + timedelta(days=7), outcome_return=rendite,
            benchmark_return=0.0,
            war_erfolgreich=None if signal == "NEUTRAL" else rendite > 0))


def test_vorsprung_gegen_die_basisrate_nur_aus_dem_training(db):
    """100 Käufe, 60 richtig; dazu 100 neutrale, 40 davon gestiegen.

    Von 200 Fenstern steigen 100: Basisrate 50 %, Trefferquote 60 %, also
    +10 pp. Holdout und LIVE bestehen nur aus Fehlschlägen und dürfen die Zahl
    nicht bewegen.
    """
    training = GRENZE - timedelta(days=30)
    _zeilen(db, 60, "KAUF", 5.0, training)
    _zeilen(db, 40, "KAUF", -5.0, training)
    _zeilen(db, 40, "NEUTRAL", 5.0, training)
    _zeilen(db, 60, "NEUTRAL", -5.0, training)
    _zeilen(db, 200, "KAUF", -5.0, GRENZE + timedelta(days=200))
    _zeilen(db, 200, "KAUF", -5.0, training, Datenmodus.LIVE)
    db.commit()

    werte = kennzahlen.vorsprung_im_training(db, 7)
    assert werte["n"] == 200
    assert werte["trefferquote"] == 60.0
    assert werte["basis_trefferquote"] == 50.0
    assert werte["vorsprung_pp"] == 10.0
    assert werte["markt_vorsprung_pp"] == 10.0
