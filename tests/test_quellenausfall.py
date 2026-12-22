"""
tests/test_quellenausfall.py — Eine tote Datenquelle darf nicht still bleiben.

Yahoos News-Adresse fiel Anfang Oktober 2026 weg. Der Score verlor damit auch
das Earnings-Signal, und bemerkt wurde es erst nach elf Wochen.
"""

import importlib.util
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import earnings, sentiment
from services.scoring import ScoreResult, _score_sentiment

ROOT = Path(__file__).resolve().parents[1]


def _lage(monkeypatch, news, surprise, alter_tage=20):
    monkeypatch.setattr(sentiment, "analyze_ticker_news", lambda t: (
        {"n_articles": 0} if news is None
        else {"n_articles": 5, "avg_compound": news}))
    event = SimpleNamespace(date=datetime.now() - timedelta(days=alter_tage),
                            surprise_pct=surprise, quarter="Q3")
    monkeypatch.setattr(earnings, "get_earnings_history", lambda t: (
        None if surprise is None else SimpleNamespace(events=[event])))
    result = ScoreResult()
    _score_sentiment("AAPL", result)
    return result


@pytest.mark.parametrize("surprise, punkte", [(12.0, 1), (-12.0, -1), (2.0, 0)])
def test_earnings_zaehlen_auch_ohne_news(monkeypatch, surprise, punkte):
    result = _lage(monkeypatch, None, surprise)
    assert result.cat_scores["sentiment"] == punkte
    assert [z["Indikator"] for z in result.checklist] == ["Earnings Surprise"]
    assert "sentiment_avg" not in result.signals


def test_fehlende_news_wirken_wie_neutrale(monkeypatch):
    ohne, neutral = _lage(monkeypatch, None, 12.0), _lage(monkeypatch, 0.0, 12.0)
    assert ohne.cat_scores == neutral.cat_scores
    assert ohne.cat_max == neutral.cat_max


def test_news_und_earnings_zusammen(monkeypatch):
    result = _lage(monkeypatch, 0.2, 12.0)
    assert (result.cat_scores["sentiment"], result.cat_max["sentiment"]) == (3, 3)


@pytest.mark.parametrize("surprise, alter", [(None, 20), (12.0, 120)])
def test_ohne_news_und_ohne_aktuelle_zahlen_neutral(monkeypatch, surprise, alter):
    result = _lage(monkeypatch, None, surprise, alter)
    assert result.cat_scores["sentiment"] == 0 and result.checklist == []


@pytest.fixture(scope="module")
def pruefen():
    spec = importlib.util.spec_from_file_location(
        "pruefen", ROOT / ".claude/skills/daily-recap/pruefen.py")
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _db(pruefen, tage):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE analyse_snapshots (id INTEGER PRIMARY KEY, "
               "snapshot_zeitpunkt TEXT, datenmodus TEXT)")
    db.execute("CREATE TABLE analyse_snapshot_indikatoren "
               "(snapshot_id INTEGER, indikator_name TEXT)")
    for tag, anzahl, fehlend in tage:
        for i in range(anzahl):
            sid = db.execute("INSERT INTO analyse_snapshots VALUES (NULL, ?, 'LIVE')",
                             (f"{tag} 17:3{i % 10}:00",)).lastrowid
            db.executemany("INSERT INTO analyse_snapshot_indikatoren VALUES (?, ?)",
                           [(sid, n) for n in pruefen.QUELLEN_INDIKATOREN
                            if n not in fehlend])
    return db


@pytest.mark.parametrize("tage, erwartet", [
    ([("2026-12-22", 30, ())], ("2026-12-22", [])),
    ([("2026-12-21", 30, ()), ("2026-12-22", 30, ("News Sentiment",))],
     ("2026-12-22", ["News Sentiment"])),
    # Der kleine Tag sagt nichts aus, also zählt der davor.
    ([("2026-12-21", 30, ()), ("2026-12-22", 3, ("News Sentiment",))],
     ("2026-12-21", [])),
    ([], (None, []))])
def test_recap_meldet_ausgefallene_quellen(pruefen, tage, erwartet):
    ergebnis = pruefen.quellen_ausgefallen(_db(pruefen, tage))
    assert (ergebnis["tag"], ergebnis["fehlend"]) == erwartet
