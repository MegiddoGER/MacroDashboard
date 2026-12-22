"""
tests/test_snapshot_waehrung.py — Kurs eines Seiten-Snapshots in Originalwährung.

Der Scheduler speichert `kurs_bei_snapshot` in der Währung der Heimatbörse, die
Analyseseite übergab bis 2026-12-22 den EUR-Kurs aus `stats`. Die Renditen
waren nicht betroffen (die Outcomes lesen ihren Basiskurs selbst aus der
Kursreihe), die Spalte mischte aber zwei Währungen.
"""

import pandas as pd

import database
import snapshot_engine.snapshot_service as snapshot_service
from routers import analysis


def test_seite_uebergibt_den_kurs_der_heimatboerse(monkeypatch):
    kurse = [100.0 + 0.1 * i for i in range(260)]
    hist = pd.DataFrame(
        {"Open": kurse, "High": kurse, "Low": kurse, "Close": kurse,
         "Volume": [1000] * 260},
        index=pd.bdate_range(end="2026-12-22", periods=260))
    details = {"stats": {"current_price": 80.0, "currency": "USD"},
               "info": {}, "hist_1y": hist, "hist_2y": hist}

    class _Sitzung:
        def close(self):
            pass

    erfasst = {}
    monkeypatch.setattr(analysis, "resolve_ticker", lambda t: {"ticker": t})
    monkeypatch.setattr(analysis, "cached_stock_details", lambda t: details)
    monkeypatch.setattr(analysis, "calc_technical_summary",
                        lambda *a, **k: {"score_result": object()})
    # Netzabrufe der Seite: für diese Frage ohne Belang
    for name in ("get_margin_trends", "get_sector_peers", "calc_dividend_analysis",
                 "get_insider_institutional", "get_analyst_consensus",
                 "cached_options_overview", "cached_company_news",
                 "cached_events_for_ticker"):
        monkeypatch.setattr(analysis, name, lambda *a, **k: None)
    from services import earnings
    monkeypatch.setattr(earnings, "get_earnings_history", lambda *a, **k: None)
    monkeypatch.setattr(database, "get_session", _Sitzung)
    monkeypatch.setattr(snapshot_service, "ist_snapshot_faellig",
                        lambda *a, **k: True)
    monkeypatch.setattr(snapshot_service, "signal_erfassen",
                        lambda *a, **k: erfasst.update(k))

    analysis._build_analysis_context("TEST", "1 Jahr")
    assert erfasst["kurs"] == kurse[-1]
