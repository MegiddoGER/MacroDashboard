"""PEAD-Miss-Seite je Größenklasse (Plan 3.3, CONTEXT.md §2e).

    py pead_groesse_cli.py

Liest nur Snapshots auf TRAIN, 7 Tage, dauert etwa 15 Sekunden.

Geprüft wird die Gegenhypothese aus Martineau (2022): der Effekt lebt nur noch in
kleinen Titeln. Die Regel stand vor dem Lauf fest. Sie gilt hier als widerlegt,
wenn das schlechteste Fünftel der Überraschungen in den Größenklassen 3 bis 5
zusammen schlechter abschneidet als der Rest (|z| > 1,96, Fehler je
Kalenderwoche gebündelt) und in mindestens acht von neun Jahren negativ ist.
"""

import numpy as np
import pandas as pd

from database import get_session
from services.pead import ereignisse_je_ticker, letztes_ereignis_vor
from snapshot_engine.auswertung.groesse import groessen_klassen
from snapshot_engine.auswertung.holdout import TRAIN, grenze_lesen, split_filter
from snapshot_engine.auswertung.pead import ereignis_raenge, quintil
from snapshot_engine.benchmark import benchmark_fuer
from snapshot_engine.models import AnalyseModus, AnalyseSnapshot as S, AnalyseSnapshotOutcome as O

HORIZONT = 7
MIN_BEWEGUNG_PP = 0.3


def beobachtungen(db) -> pd.DataFrame:
    abfrage = (db.query(S.id, S.ticker, S.snapshot_zeitpunkt, O.outcome_return, O.benchmark_return)
               .join(O, O.snapshot_id == S.id)
               .filter(O.horizont_tage == HORIZONT, O.ausgewertet.is_(True),
                       O.outcome_return.isnot(None), O.benchmark_return.isnot(None),
                       S.datenmodus == "HISTORISCH", S.analyse_modus == AnalyseModus.NEUE_POSITION))
    zeilen = split_filter(abfrage, TRAIN, grenze_lesen()).all()
    raenge, reihen = ereignis_raenge(db), ereignisse_je_ticker(db)
    klassen, _ = groessen_klassen(db, {z[0]: (z[1], z[2]) for z in zeilen}, benchmark_fuer)
    daten = []
    for sid, ticker, tag, rendite, index in zeilen:
        ereignis = letztes_ereignis_vor(reihen.get(ticker), tag)
        rang = raenge.get((ticker, ereignis[0])) if ereignis else None
        if rang is None or sid not in klassen or abs(rendite - index) < MIN_BEWEGUNG_PP:
            continue
        daten.append((tag, klassen[sid], quintil(rang) == 1, rendite > index))
    d = pd.DataFrame(daten, columns=["tag", "klasse", "miss", "schlaegt"])
    d["woche"], d["jahr"] = d.tag.dt.strftime("%G-%V"), d.tag.dt.year
    return d


def abstand(d: pd.DataFrame) -> tuple[float, float]:
    """Schlechtestes Fünftel gegen den Rest: Prozentpunkte und Standardfehler."""
    miss, y = d.miss.to_numpy(), d.schlaegt.to_numpy(float)
    m1, m0 = y[miss].mean(), y[~miss].mean()
    einfluss = np.where(miss, (y - m1) / miss.sum(), -(y - m0) / (~miss).sum())
    fehler = np.sqrt((pd.Series(einfluss).groupby(d.woche.to_numpy()).sum() ** 2).sum())
    return (m1 - m0) * 100, fehler * 100


def main() -> None:
    db = get_session()
    try:
        d = beobachtungen(db)
    finally:
        db.close()
    print(f"{len(d)} Beobachtungen, Basis {d.schlaegt.mean() * 100:.1f} % über dem Index")
    gruppen = [(f"Klasse {k}", [k]) for k in range(1, 6)]
    for name, klassen in gruppen + [("Klassen 1-2", [1, 2]), ("Klassen 3-5", [3, 4, 5]), ("alle", [1, 2, 3, 4, 5])]:
        g = d[d.klasse.isin(klassen)]
        pp, fehler = abstand(g)
        jahre = [abstand(j)[0] for _, j in g.groupby("jahr")]
        print(f"{name:12} {pp:+.2f} pp, z {pp / fehler:+.2f}, "
              f"negativ in {sum(j < 0 for j in jahre)}/{len(jahre)} Jahren")


if __name__ == "__main__":
    main()
