"""Messgrundlage für den Umbau des Scores (Plan 3.2, docs/score-3-0-0-vorschlag.md).

    py score_umbau_cli.py

Liest nur, schreibt nichts, dauert gut eine Minute. Gerechnet wird
ausschließlich auf TRAIN-Zeilen (HISTORISCH, vor der Holdout-Grenze).

Jede Rohgröße wird im selben 500-Bar-Fenster bewertet wie im Snapshot, auf zwei
Arten kodiert:
    rang  Perzentil gegen die eigene Historie, auf [-1, +1]
    vz    Vorzeichen mal Perzentil des Betrags: über der SMA 200 bleibt positiv

Die Fehler sind über Zeitblöcke von der Länge des Horizonts gebündelt. Eine
Zeile je Titel als unabhängig zu zählen, unterschätzt sie: in derselben Woche
bewegen sich Titel gemeinsam.
"""

import os
import sqlite3
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "macrodashboard.db")
DB = f"file:{os.environ.get('MESS_DB', _DB).replace(os.sep, '/')}?mode=ro"
FENSTER = 500
MIN_BEWEGUNG_PP = 0.3
LANG = ["sma200", "cross", "poc"]
KURZ = ["vwma", "rsi", "stoch", "pctb"]
ROH = LANG + KURZ + ["obv"]


def _poc_abstand(hoch, tief, schluss, volumen, i):
    """Wie `calc_order_flow`: volumenstärkster von 30 Preisbereichen aus 252 Tagen."""
    ab = max(0, i - 251)
    unten, oben = tief[ab:i + 1].min(), hoch[ab:i + 1].max()
    if oben <= unten:
        oben = unten + 1
    kanten = np.linspace(unten, oben, 31)
    fach = np.clip(np.searchsorted(kanten, schluss[ab:i + 1]) - 1, 0, 29)
    k = int(np.argmax(np.bincount(fach, weights=volumen[ab:i + 1], minlength=30)))
    return (schluss[i] / ((kanten[k] + kanten[k + 1]) / 2) - 1) * 100


def rohreihen(d: pd.DataFrame) -> pd.DataFrame:
    """Die Rohgrößen der Engine als Tagesreihen."""
    c, h, t, v = d.schluss, d.hoch, d.tief, d.volumen
    s20, s50, s200 = (c.rolling(n).mean() for n in (20, 50, 200))
    vwma = ((h + t + c) / 3 * v).rolling(20).sum() / v.rolling(20).sum().replace(0, np.nan)
    obv = (v * np.sign(c.diff()).fillna(0)).cumsum()
    delta = c.diff()
    auf, ab = (x.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
               for x in (delta.clip(lower=0), (-delta).clip(lower=0)))
    min14, max14, std20 = t.rolling(14).min(), h.rolling(14).max(), c.rolling(20).std()
    felder = [x.to_numpy(float) for x in (h, t, c, v)]
    poc = [np.nan] * 251 + [_poc_abstand(*felder, i) for i in range(251, len(c))]
    return pd.DataFrame({
        "sma200": (c / s200 - 1) * 100, "cross": (s20 / s50 - 1) * 100, "poc": poc,
        "vwma": (c / vwma - 1) * 100, "rsi": 100 - 100 / (1 + auf / ab.replace(0, np.nan)),
        "stoch": 100 * (c - min14) / (max14 - min14).replace(0, np.nan),
        "pctb": (c - (s20 - 2 * std20)) / (4 * std20).replace(0, np.nan),
        "obv": (obv - obv.shift(19)) / v.rolling(20).mean().replace(0, np.nan)})[ROH]


def _perzentil(fenster, wert):
    n = (~np.isnan(fenster)).sum(0)
    return ((fenster < wert).sum(0) + 0.5 * (fenster == wert).sum(0)) / n


def merkmale(auftrag) -> list[tuple]:
    ticker, grenze = auftrag
    con = sqlite3.connect(DB, uri=True)
    kurse = pd.read_sql(
        "SELECT datum, hoch, tief, schluss, volumen FROM kurs_historie "
        "WHERE ticker = ? AND datum <= ? ORDER BY datum", con, params=(ticker, grenze)).dropna()
    zeilen = con.execute(
        "SELECT id, substr(snapshot_zeitpunkt, 1, 10), confidence FROM analyse_snapshots "
        "WHERE ticker = ? AND datenmodus = 'HISTORISCH' AND analyse_modus = 'NEUE_POSITION' "
        "AND snapshot_zeitpunkt < ? ORDER BY 2", (ticker, grenze)).fetchall()
    con.close()
    if len(kurse) < FENSTER:
        return []
    kurse = kurse.reset_index(drop=True)
    werte = rohreihen(kurse).to_numpy(float)
    stelle = {tag: i for i, tag in enumerate(kurse.datum.str[:10])}
    ergebnis = []
    for sid, tag, confidence in zeilen:
        i = stelle.get(tag)
        if i is None or i < FENSTER - 1:
            continue
        # Kein Look-ahead: das Fenster endet am Stichtag.
        fenster = werte[i - FENSTER + 1:i + 1].copy()
        fenster[:199, ROH.index("sma200")] = np.nan
        fenster[:251, ROH.index("poc")] = np.nan
        x = fenster[-1]
        if np.isnan(x).any():
            continue
        ergebnis.append((sid, ticker, tag, confidence, x[0],
                         *(_perzentil(fenster, x) * 2 - 1),
                         *(np.sign(x) * _perzentil(np.abs(fenster), np.abs(x)))[:len(LANG)]))
    return ergebnis


def spanne(g: pd.DataFrame, name: str, horizont: int) -> dict:
    """Oberstes gegen unterstes Fünftel derselben Kalenderwoche."""
    tag = pd.to_datetime(g.tag)
    rang = g.groupby(tag.dt.strftime("%G-%V"))[name].rank(pct=True, method="first")
    oben, unten = (rang > 0.8).to_numpy(), (rang <= 0.2).to_numpy()
    block = ((tag - tag.min()).dt.days // horizont).to_numpy()

    def differenz(y):
        m1, m0 = y[oben].mean(), y[unten].mean()
        einfluss = np.where(oben, (y - m1) / oben.sum(), 0) - np.where(unten, (y - m0) / unten.sum(), 0)
        fehler = np.sqrt((pd.Series(einfluss).groupby(block).sum() ** 2).sum())
        return m1 - m0, (m1 - m0) / fehler

    schlaegt = (g.ueber > 0).to_numpy(float)
    quote, z_quote = differenz(schlaegt)
    rendite, z_rendite = differenz(g.ueber.to_numpy())
    jahr = tag.dt.year.to_numpy()
    jahre = [schlaegt[oben & (jahr == j)].mean() - schlaegt[unten & (jahr == j)].mean()
             for j in np.unique(jahr) if (oben & (jahr == j)).any() and (unten & (jahr == j)).any()]
    return {"Tage": horizont, "Größe": name, "Quote pp": round(quote * 100, 2), "z": round(z_quote, 2),
            "Rendite pp": round(rendite, 2), "z ": round(z_rendite, 2),
            "Jahre > 0": f"{sum(j > 0 for j in jahre)}/{len(jahre)}"}


def main() -> None:
    con = sqlite3.connect(DB, uri=True)
    grenze = con.execute("SELECT value FROM settings WHERE key = 'auswertung_holdout_grenze'"
                         ).fetchone()[0].replace("T", " ")
    ticker = [z[0] for z in con.execute(
        "SELECT DISTINCT ticker FROM analyse_snapshots WHERE datenmodus = 'HISTORISCH'")]
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        zeilen = [z for teil in pool.map(merkmale, [(t, grenze) for t in ticker], chunksize=4) for z in teil]
    vz = [f"vz_{r}" for r in LANG]
    d = pd.DataFrame(zeilen, columns=["sid", "ticker", "tag", "heute", "abstand"] + ROH + vz)
    assert d.tag.max() < grenze
    print(f"TRAIN bis {grenze[:10]}: {len(d)} Zeilen, {d.ticker.nunique()} Titel\n")
    print("Rangkorrelation der Rohgrößen\n", d[ROH].corr().round(2), "\n", sep="")

    trend_rang, trend_vz, dehnung = d[LANG].mean(axis=1), d[vz].mean(axis=1), -d[KURZ].mean(axis=1)
    plan_trend, plan_dehnung = d[LANG + ["vwma", "obv"]].mean(axis=1), -d[["rsi", "stoch", "pctb"]].mean(axis=1)
    for name, a, b in (("Plan: Volumen im Trendblock", plan_trend, plan_dehnung),
                       ("Trend nur lang, Rang", trend_rang, dehnung),
                       ("Trend nur lang, vorzeichentreu", trend_vz, dehnung),
                       ("  dazu auf gleiche Streuung", trend_vz / trend_vz.std(), dehnung / dehnung.std())):
        summe = a + b
        print(f"{name:32} Einfluss Trend {np.cov(a, summe)[0, 1] / summe.var() * 100:3.0f} %, "
              f"Korrelation der Blöcke {a.corr(b):+.2f}, Streuung {a.std():.2f} / {b.std():.2f}")
    ueber = d.abstand > 0
    print(f"\nTrend negativ trotz Kurs über SMA 200: Rang {(trend_rang[ueber] < 0).mean() * 100:.0f} %, "
          f"vorzeichentreu {(trend_vz[ueber] < 0).mean() * 100:.0f} %\n")

    d["trend_rang"], d["trend_vz"], d["dehnung"] = trend_rang, trend_vz, dehnung
    d["timing"] = (trend_vz + dehnung) / 2
    d = d.sort_values(["ticker", "tag"])
    for name, wert in (("heute", d.heute), ("Timing", 50 + 50 * d.timing)):
        richtung = pd.Series(np.select([wert >= 60, wert < 40], [1, -1], 0), index=d.index)
        vorher = richtung.groupby(d.ticker).shift()
        print(f"{name:7} KAUF {(richtung == 1).mean() * 100:.0f} %, NEUTRAL {(richtung == 0).mean() * 100:.0f} %, "
              f"VERKAUF {(richtung == -1).mean() * 100:.0f} %, "
              f"Richtungswechsel je Snapshot {(richtung != vorher)[vorher.notna()].mean() * 100:.0f} %")

    outcomes = pd.read_sql(
        "SELECT o.snapshot_id sid, o.horizont_tage h, o.outcome_return - o.benchmark_return ueber "
        "FROM analyse_snapshot_outcomes o JOIN analyse_snapshots s ON s.id = o.snapshot_id "
        "WHERE s.datenmodus = 'HISTORISCH' AND s.snapshot_zeitpunkt < ? AND o.ausgewertet = 1 "
        "AND o.benchmark_return IS NOT NULL AND o.outcome_return IS NOT NULL", con, params=(grenze,))
    x = outcomes[outcomes.ueber.abs() >= MIN_BEWEGUNG_PP].merge(d, on="sid")
    print("\nOberstes gegen unterstes Fünftel derselben Woche, Anteil über dem Index\n",
          pd.DataFrame([spanne(g, name, int(h)) for h, g in x.groupby("h")
                        for name in ("heute", "trend_vz", "trend_rang", "dehnung", "timing")]).to_string(index=False), sep="")


if __name__ == "__main__":
    main()
