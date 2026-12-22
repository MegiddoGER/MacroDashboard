"""
routers/analysis.py — Analyse-Seite (Herzstueck des Dashboards).

GET  /analysis            → Landing-Page (Analyse-Modus wählen)
GET  /analysis/new        → Ticker-Eingabe (neue Aktie analysieren)
POST /analysis/load       → Laedt vollstaendige Analyse als HTMX-Partial
GET  /analysis/position   → Positions-Analyse (Input-Seite)
POST /analysis/position/load → Laedt Positions-Analyse als HTMX-Partial
GET  /api/analysis/position/recommendation → HTMX-Partial: Empfehlung re-rendern
GET  /analysis/sec-fundamentals → HTMX-Partial: SEC-Bestaende zum Titel
"""

import json
import logging
import math
import traceback
import warnings
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd
from fastapi import APIRouter, Request, Form, Query
from fastapi.responses import HTMLResponse

logger = logging.getLogger(__name__)

from services.cache_core import (
    cached_stock_details, cached_company_news,
    cached_options_overview, cached_events_for_ticker,
    cached_correlation,
)
from services.watchlist import load_watchlist, resolve_ticker
from services.technical import (
    calc_macd, calc_bollinger, calc_stochastic,
    calc_technical_summary, calc_atr, calc_position_sizing,
    detect_liquidity_sweeps, calc_swing_signals, calc_order_flow,
    calc_rsi,
)
from services.fundamental import (
    calc_dcf_valuation, calc_balance_sheet_quality, get_margin_trends,
    get_sector_peers, calc_dividend_analysis, get_insider_institutional,
    get_analyst_consensus,
)
from services.forex import dcf_umrechnen, kurse_umrechnen
from services.position_analysis import generate_position_relevance
from charts import fig_to_json

router = APIRouter(tags=["pages"])


def _safe_float(val, default=None):
    if val is None:
        return default
    try:
        f = float(val)
        return default if math.isnan(f) else f
    except (TypeError, ValueError):
        return default


def _fmt_price(val, suffix=" EUR"):
    if val is None or val == 0 or (isinstance(val, float) and math.isnan(val)):
        return "—"
    return f"{val:,.2f}{suffix}"


def _fmt_big(val):
    if val is None:
        return "—"
    abs_val = abs(val)
    if abs_val >= 1e12:
        return f"{val/1e12:.2f} Bio. EUR"
    if abs_val >= 1e9:
        return f"{val/1e9:.2f} Mrd. EUR"
    if abs_val >= 1e6:
        return f"{val/1e6:.2f} Mio. EUR"
    return f"{val:,.0f} EUR"


# ---------------------------------------------------------------------------
# Page: Analyse Landing (Modus wählen)
# ---------------------------------------------------------------------------

@router.get("/analysis", response_class=HTMLResponse)
async def analysis_landing(request: Request):
    templates = request.app.state.templates
    ctx = {
        "current_path": "/analysis",
    }
    return templates.TemplateResponse(
        request=request,
        name="pages/analysis_landing.html",
        context=ctx,
    )


# ---------------------------------------------------------------------------
# Page: Neue Aktie analysieren (alter /analysis)
# ---------------------------------------------------------------------------

@router.get("/analysis/new", response_class=HTMLResponse)
async def analysis_new_page(request: Request):
    templates = request.app.state.templates
    wl_items = load_watchlist()
    ctx = {
        "current_path": "/analysis",
        "watchlist_items": wl_items,
    }
    return templates.TemplateResponse(
        request=request,
        name="pages/analysis.html",
        context=ctx,
    )


# ---------------------------------------------------------------------------
# HTMX Partial: Vollstaendige Analyse laden
# ---------------------------------------------------------------------------

@router.post("/analysis/load", response_class=HTMLResponse)
async def analysis_load(
    request: Request,
    ticker_input: str = Form(""),
    time_filter: str = Form("1 Jahr"),
):
    import asyncio

    templates = request.app.state.templates

    raw_input = ticker_input.strip()
    if not raw_input:
        return HTMLResponse(
            "<div class='card' style='text-align:center;padding:32px;'>"
            "<p>Bitte einen Ticker oder Firmennamen eingeben.</p></div>"
        )

    # Run all blocking work in a thread so we don't block the event loop
    ctx = await asyncio.to_thread(_build_analysis_context, raw_input, time_filter)

    if isinstance(ctx, str):
        # Error message returned
        return HTMLResponse(ctx)

    return templates.TemplateResponse(
        request=request,
        name="partials/analysis_content.html",
        context=ctx,
    )


def _build_analysis_context(raw_input: str, time_filter: str) -> dict | str:
    """Synchronous function that builds the full analysis context.
    
    Returns a dict for the template context, or a str with an HTML error message.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # Resolve ticker
    resolved = resolve_ticker(raw_input)
    if resolved:
        ticker = resolved["ticker"]
        display_ticker = resolved.get("display", ticker)
    else:
        ticker = raw_input.upper()
        display_ticker = ticker

    # Load stock details (must be sequential — everything depends on it)
    try:
        details = cached_stock_details(ticker)
    except Exception as e:
        return f"<div class='alert alert-danger'>Fehler beim Laden: {e}</div>"

    if details is None:
        return f"<div class='alert alert-danger'>Keine Daten fuer <b>{ticker}</b> gefunden.</div>"

    stats = details["stats"]
    hist = details["hist_1y"]
    hist_score = details["hist_2y"]  # Score-Fenster der Snapshots (A7)
    close = hist["Close"]
    info_data = details.get("info", {})

    # Time filter mapping
    hist_map = {
        "1 Tag": details.get("hist_1d", hist),
        "1 Woche": details.get("hist_1w", hist),
        "1 Monat": details.get("hist_1m", hist),
        "YTD": details.get("hist_ytd", hist),
        "1 Jahr": hist,
        "5 Jahre": details.get("hist_5y", hist),
        "Gesamt": details.get("hist_max", details.get("hist_5y", hist)),
    }
    selected_hist = hist_map.get(time_filter, hist)
    selected_close = selected_hist["Close"] if not selected_hist.empty else pd.Series()

    # === Build all chart JSONs ===
    charts = {}

    from charts import (
        plot_candlestick, plot_rsi, plot_macd as plot_macd_chart,
        plot_bollinger as plot_boll_chart, plot_stochastic as plot_stoch_chart,
        plot_returns_distribution, plot_timeseries,
        plot_liquidity_sweeps as plot_liq_chart,
        plot_swing_overview as plot_swing_chart,
        plot_order_flow as plot_flow_chart,
        plot_financials_chart,
    )

    # --- SMAs for selected_hist ---
    sma_20_sel = selected_close.rolling(20).mean() if len(selected_close) >= 20 else None
    sma_50_sel = selected_close.rolling(50).mean() if len(selected_close) >= 50 else None
    sma_200_sel = selected_close.rolling(200).mean() if len(selected_close) >= 200 else None

    # --- Kerzenmuster (Reiter „Kursverhalten") ---
    # Die Auswertung laeuft auf `hist` (ein Jahr, immer aussagekraeftig), die
    # Chart-Markierungen dagegen auf `selected_hist`, damit sie zu dem passen,
    # was tatsaechlich gezeichnet wird. Beides kostet je rund 30 ms auf einer
    # bereits geladenen Reihe — deshalb kein eigener Cache.
    kursverhalten_data = {"verfuegbar": False, "treffer": [], "lage": {}, "setup": None}
    muster_marker = None
    try:
        from services.kerzenmuster import alle_treffer, kerzen_aus_dataframe
        from services.kursverhalten import kursverhalten

        kursverhalten_data = kursverhalten(hist, stats)
        muster_marker = [t for t in alle_treffer(kerzen_aus_dataframe(selected_hist))
                         if t.richtung != "keine"]
    except Exception:
        logger.exception("Kerzenmuster fuer %s nicht berechenbar", ticker)

    # --- Charts (CPU-bound, fast) ---
    try:
        charts["candlestick"] = fig_to_json(plot_candlestick(
            selected_hist, f"{ticker} — Candlestick ({time_filter})",
            sma_20=sma_20_sel, sma_50=sma_50_sel,
            sma_200=sma_200_sel, treffer=muster_marker,
        ))
    except Exception:
        charts["candlestick"] = "null"

    try:
        rsi_series = calc_rsi(selected_close, 14) if len(selected_close) >= 14 else None
        if rsi_series is not None:
            charts["rsi"] = fig_to_json(plot_rsi(rsi_series, f"RSI (14) — {ticker}"))
        else:
            charts["rsi"] = "null"
    except Exception:
        charts["rsi"] = "null"
    rsi_val = _safe_float(stats.get("rsi"))

    macd_bullish = None
    try:
        macd_line, signal_line, histogram = calc_macd(selected_close)
        charts["macd"] = fig_to_json(plot_macd_chart(
            macd_line, signal_line, histogram, f"MACD — {ticker}"
        ))
        last_macd = float(macd_line.dropna().iloc[-1]) if not macd_line.dropna().empty else 0
        last_signal = float(signal_line.dropna().iloc[-1]) if not signal_line.dropna().empty else 0
        macd_bullish = last_macd > last_signal
    except Exception:
        charts["macd"] = "null"

    boll_signal = None
    try:
        upper, middle, lower = calc_bollinger(selected_close)
        charts["bollinger"] = fig_to_json(plot_boll_chart(
            selected_close, upper, middle, lower, f"Bollinger Baender — {ticker}"
        ))
        last_close = float(selected_close.iloc[-1]) if not selected_close.empty else 0
        last_upper = float(upper.dropna().iloc[-1]) if not upper.dropna().empty else 0
        last_lower = float(lower.dropna().iloc[-1]) if not lower.dropna().empty else 0
        if last_close >= last_upper and last_upper > 0:
            boll_signal = "overbought"
        elif last_close <= last_lower and last_lower > 0:
            boll_signal = "oversold"
        else:
            boll_signal = "normal"
    except Exception:
        charts["bollinger"] = "null"

    last_k = None
    try:
        k_line, d_line = calc_stochastic(selected_hist["High"], selected_hist["Low"], selected_close)
        charts["stochastic"] = fig_to_json(plot_stoch_chart(
            k_line, d_line, f"Stochastic — {ticker}"
        ))
        last_k = float(k_line.dropna().iloc[-1]) if not k_line.dropna().empty else 50
    except Exception:
        charts["stochastic"] = "null"

    returns = details.get("returns")
    returns_stats = {}
    try:
        if returns is not None and not returns.empty:
            charts["returns"] = fig_to_json(plot_returns_distribution(
                returns, f"Taegliche Renditen — {ticker}"
            ))
            returns_stats = {
                "avg": f"{returns.mean()*100:.3f}",
                "max_gain": f"{returns.max()*100:+.2f}",
                "max_loss": f"{returns.min()*100:+.2f}",
                "sharpe": f"{(returns.mean()/returns.std()*np.sqrt(252)):.2f}" if returns.std() > 0 else "—",
            }
        else:
            charts["returns"] = "null"
    except Exception:
        charts["returns"] = "null"

    hist_5y = details.get("hist_5y")
    try:
        if hist_5y is not None and not hist_5y.empty:
            charts["hist5y"] = fig_to_json(plot_timeseries(
                hist_5y, f"{ticker} — 5-Jahres-Uebersicht", color="#a855f7", height=400
            ))
        else:
            charts["hist5y"] = "null"
    except Exception:
        charts["hist5y"] = "null"

    fin_data = details.get("financials", [])
    try:
        if fin_data:
            charts["financials"] = fig_to_json(plot_financials_chart(fin_data))
        else:
            charts["financials"] = "null"
    except Exception:
        charts["financials"] = "null"

    # --- SMC / Swing / Order Flow (CPU-bound from hist, fast) ---
    sweeps = []
    try:
        sweeps = detect_liquidity_sweeps(hist["High"], hist["Low"], close) or []
        if sweeps:
            charts["liquidity"] = fig_to_json(plot_liq_chart(
                hist, sweeps, f"Liquidity Sweeps — {display_ticker}"
            ))
        else:
            charts["liquidity"] = "null"
    except Exception:
        charts["liquidity"] = "null"

    smc_data = None
    try:
        from smc.indicators import analyze_smc
        from smc.charts import plot_smc
        htf_weekly = details.get("hist_max")
        htf_monthly = details.get("hist_monthly")
        smc_data = analyze_smc(hist, htf_df=htf_weekly, monthly_df=htf_monthly)
        if smc_data and "fvgs" in smc_data:
            charts["smc"] = fig_to_json(plot_smc(
                hist, smc_data, f"SMC & Liquiditaetszonen — {display_ticker}"
            ))
        else:
            charts["smc"] = "null"
    except Exception:
        charts["smc"] = "null"

    swing = None
    try:
        swing = calc_swing_signals(hist["High"], hist["Low"], close, hist["Volume"])
        if swing:
            charts["swing"] = fig_to_json(plot_swing_chart(
                hist, swing, f"Swing Trading — {display_ticker}"
            ))
        else:
            charts["swing"] = "null"
    except Exception:
        charts["swing"] = "null"

    flow = None
    try:
        flow = calc_order_flow(hist["High"], hist["Low"], close, hist["Volume"])
        if flow:
            charts["orderflow"] = fig_to_json(plot_flow_chart(
                hist, flow, f"Order Flow — {display_ticker}"
            ))
        else:
            charts["orderflow"] = "null"
    except Exception:
        charts["orderflow"] = "null"

    # === PARALLEL: Independent service calls (I/O-bound) ===
    # Each of these makes independent API/DB calls, so run them all concurrently
    dcf = None
    balance = None
    margins = None
    margins_chart = "null"
    peers_html = ""
    div_data = None
    div_chart = "null"
    insider = None
    analyst = None
    earnings_profile = None
    eps_chart = "null"
    drift_chart = "null"
    opts = None
    company_news: list[Any] = []
    macro_events: list[Any] = []
    quant_data: dict[str, Any] = {}
    signal_history: list[Any] = []
    sum_data: dict[str, Any] = {}

    def _fetch_dcf():
        return calc_dcf_valuation(info_data)

    def _fetch_balance():
        return calc_balance_sheet_quality(info_data)

    def _fetch_margins():
        return get_margin_trends(ticker)

    def _fetch_peers():
        yfin_sector_raw = info_data.get("sector", "")
        yfin_industry_raw = info_data.get("industry", "")
        return get_sector_peers(ticker, yfin_sector_raw, yfin_industry_raw)

    def _fetch_dividend():
        return calc_dividend_analysis(ticker)

    def _fetch_insider():
        return get_insider_institutional(ticker)

    def _fetch_sec_insider():
        from services.insider import anzeige_laden
        return anzeige_laden(ticker)

    def _fetch_analyst():
        return get_analyst_consensus(ticker)

    def _fetch_earnings():
        from services.earnings import get_earnings_history
        return get_earnings_history(ticker)

    def _fetch_options():
        return cached_options_overview(ticker)

    def _fetch_news():
        return cached_company_news(ticker) or []

    def _fetch_events():
        return cached_events_for_ticker(ticker, days=7) or []

    def _fetch_summary():
        return calc_technical_summary(stats, hist_score, info=info_data, ticker=ticker)

    def _fetch_quant():
        from services.valuation import determine_sector_category
        sector_cat, tab_name = determine_sector_category(stats, details)
        result_data = {"sector_cat": sector_cat, "tab_name": tab_name}
        if sector_cat == "finanzen":
            from services.valuation import calc_excess_returns
            result_data["result"] = calc_excess_returns(info_data)
        elif sector_cat == "tech":
            from services.valuation import calc_rule_of_40
            result_data["result"] = calc_rule_of_40(info_data)
        elif sector_cat == "hardware":
            from services.valuation import calc_hardware_cycle
            result_data["result"] = calc_hardware_cycle(info_data)
        elif sector_cat == "pharma":
            from services.valuation import calc_rnpv_proxy
            result_data["result"] = calc_rnpv_proxy(info_data)
        elif sector_cat == "energie":
            from services.valuation import calc_ev_dacf
            result_data["result"] = calc_ev_dacf(info_data)
        elif sector_cat == "telekom":
            from services.valuation import calc_telecom_metrics
            result_data["result"] = calc_telecom_metrics(info_data)
        elif sector_cat == "logistik":
            from services.valuation import calc_logistics_metrics
            result_data["result"] = calc_logistics_metrics(info_data)
        elif sector_cat == "defense":
            from services.valuation import calc_defense_metrics
            result_data["result"] = calc_defense_metrics(info_data)
        elif sector_cat == "auto":
            from services.valuation import calc_auto_metrics
            result_data["result"] = calc_auto_metrics(info_data)
        elif sector_cat == "maschinenbau":
            from services.valuation import calc_machinery_metrics
            result_data["result"] = calc_machinery_metrics(info_data)
        elif sector_cat == "industrie":
            from services.valuation import calc_hgb_proxy
            result_data["result"] = calc_hgb_proxy(info_data)
        elif sector_cat == "csvs":
            from services.valuation import calc_csvs
            result_data["result"] = calc_csvs(info_data)
        return result_data

    def _fetch_signals():
        """Lädt die letzten Snapshots dieses Tickers aus der Signal-Engine.

        Das Nachtragen der Outcomes läuft ausschließlich über den Scheduler —
        früher stieß jeder Seitenaufruf einen Kursabruf an, was die Ladezeit
        unnötig an externe APIs koppelte.
        """
        from database import get_session
        from snapshot_engine.models import AnalyseModus, AnalyseSnapshot
        session = get_session()
        try:
            return [
                s.to_dict() for s in (
                    session.query(AnalyseSnapshot)
                    .filter(AnalyseSnapshot.ticker == ticker.upper())
                    # Nur Einstiegs-Snapshots. Diese Seite zeigt die Historie
                    # des Einstiegs-Scores; Positions-Snapshots tragen eine
                    # andere Confidence-Bedeutung und ein Richtungssignal aus
                    # der Empfehlung — gemischt wäre die Liste unlesbar.
                    .filter(AnalyseSnapshot.analyse_modus == AnalyseModus.NEUE_POSITION)
                    .order_by(AnalyseSnapshot.snapshot_zeitpunkt.desc())
                    .limit(5).all()
                )
            ]
        except Exception:
            return []
        finally:
            session.close()

    def _fetch_correlation():
        benchmarks = ["SPY", "QQQ", "GLD"]
        all_tickers = [ticker] + [b for b in benchmarks if b.upper() != ticker.upper()]
        tickers_str = ",".join(all_tickers)
        labels_str = tickers_str
        return cached_correlation(tickers_str, labels_str, "1y")

    # Run all independent service calls in parallel
    task_map = {
        "dcf": _fetch_dcf,
        "sec_insider": _fetch_sec_insider,
        "balance": _fetch_balance,
        "margins": _fetch_margins,
        "peers": _fetch_peers,
        "dividend": _fetch_dividend,
        "insider": _fetch_insider,
        "analyst": _fetch_analyst,
        "earnings": _fetch_earnings,
        "options": _fetch_options,
        "news": _fetch_news,
        "events": _fetch_events,
        "summary": _fetch_summary,
        "quant": _fetch_quant,
        "signals": _fetch_signals,
        "correlation": _fetch_correlation,
    }

    results_map = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        future_to_key = {pool.submit(fn): key for key, fn in task_map.items()}
        for future in as_completed(future_to_key):
            key = future_to_key[future]
            try:
                results_map[key] = future.result()
            except Exception:
                logger.warning("Analyse %s: Baustein %s fehlt.", ticker, key,
                               exc_info=True)
                results_map[key] = None

    # Unpack parallel results
    dcf = results_map.get("dcf")
    balance = results_map.get("balance")
    margins = results_map.get("margins")
    insider = results_map.get("insider")
    analyst = results_map.get("analyst")
    earnings_profile = results_map.get("earnings")
    opts = results_map.get("options")
    company_news = results_map.get("news") or []
    macro_events = results_map.get("events") or []
    sum_data = results_map.get("summary") or {}
    quant_data = results_map.get("quant") or {}
    signal_history = results_map.get("signals") or []
    div_data = results_map.get("dividend")

    # Signal-Erfassung für die Qualitätsmessung. Die Kadenz-Regel verhindert,
    # dass wiederholte Seitenaufrufe desselben Tickers nahezu identische,
    # überlappende Beobachtungen erzeugen und die Statistik aufblähen.
    try:
        score_result = (sum_data or {}).get("score_result")
        if score_result is not None and stats.get("current_price"):
            from database import get_session
            from snapshot_engine.models import ErstelltVon
            from snapshot_engine.snapshot_service import (
                ist_snapshot_faellig, signal_erfassen,
            )
            session = get_session()
            try:
                if ist_snapshot_faellig(session, ticker):
                    signal_erfassen(
                        session, ticker, score_result,
                        # Originalwährung wie im Scheduler;
                        # stats["current_price"] ist bereits EUR.
                        kurs=float(hist_score["Close"].dropna().iloc[-1]),
                        erstellt_von=ErstelltVon.ANALYSE_SEITE,
                    )
            finally:
                session.close()
    except Exception:
        # Vormals warnings.warn — das landete nirgends, wo jemand es gesehen
        # hätte. Genau deshalb war tagelang unklar, ob der Erfassungspfad
        # überhaupt feuert.
        logger.warning("Signal-Erfassung für %s fehlgeschlagen.", ticker,
                       exc_info=True)

    # Post-process: margins chart
    try:
        if margins and len(margins) >= 2:
            import plotly.graph_objects as go
            fig_m = go.Figure()
            years = [str(m['year']) for m in margins]
            for name, key, color in [
                ("Bruttomarge", "gross_margin", "#22c55e"),
                ("EBITDA-Marge", "ebitda_margin", "#3b82f6"),
                ("Nettomarge", "net_margin", "#a855f7"),
            ]:
                vals = [m.get(key) for m in margins]
                if any(v is not None for v in vals):
                    fig_m.add_trace(go.Scatter(
                        x=years, y=vals, name=name, mode="lines+markers",
                        line=dict(color=color, width=2),
                    ))
            fig_m.update_layout(
                template="plotly_dark", height=350,
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                yaxis_title="Marge (%)", xaxis_title="Jahr",
                legend=dict(orientation="h", yanchor="bottom", y=1.02),
                margin=dict(l=40, r=20, t=30, b=40),
            )
            margins_chart = fig_to_json(fig_m)
    except Exception:
        pass

    # Post-process: peers HTML
    try:
        peers_raw = results_map.get("peers")
        if peers_raw is not None and not peers_raw.empty:
            peers_html = peers_raw.to_html(
                classes="data-table", index=False,
                float_format=lambda x: f"{x:.2f}" if isinstance(x, float) else str(x)
            )
    except Exception:
        pass

    # Post-process: dividend chart
    try:
        if div_data and div_data.get("has_dividends") and div_data.get("annual_dividends"):
            import plotly.graph_objects as go
            div_years = [str(d['year']) for d in div_data['annual_dividends']]
            div_amounts = [d['amount'] for d in div_data['annual_dividends']]
            fig_div = go.Figure(go.Bar(x=div_years, y=div_amounts, marker_color="#22c55e"))
            fig_div.update_layout(
                template="plotly_dark", height=300,
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                yaxis_title="Dividende (EUR)", xaxis_title="Jahr",
                margin=dict(l=40, r=20, t=20, b=40),
            )
            div_chart = fig_to_json(fig_div)
    except Exception:
        pass

    # Post-process: EPS chart + drift chart for Earnings section
    try:
        if earnings_profile and earnings_profile.events:
            import plotly.graph_objects as go

            # EPS chart: last 12 quarters, sorted chronologically
            chart_events = sorted(earnings_profile.events, key=lambda ev: ev.date)[-12:]
            quarters = [ev.quarter for ev in chart_events]
            actuals = [ev.eps_actual for ev in chart_events]
            estimates = [ev.eps_estimate for ev in chart_events]

            fig_eps = go.Figure()
            fig_eps.add_trace(go.Bar(
                x=quarters, y=estimates, name="EPS Estimate",
                marker_color="rgba(100, 200, 255, 0.4)",
                marker_line_color="#64C8FF", marker_line_width=1,
            ))
            bar_colors = []
            for ev in chart_events:
                if ev.result == "Beat": bar_colors.append("#22c55e")
                elif ev.result == "Miss": bar_colors.append("#ef4444")
                else: bar_colors.append("#eab308")
            fig_eps.add_trace(go.Bar(
                x=quarters, y=actuals, name="EPS Actual",
                marker_color=bar_colors, marker_line_width=0,
            ))
            fig_eps.update_layout(
                template="plotly_dark", height=380, barmode="group",
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                yaxis_title="EPS ($)", xaxis_title="Quartal",
                legend=dict(orientation="h", yanchor="bottom", y=1.02),
                margin=dict(l=50, r=20, t=30, b=50), xaxis_tickangle=-45,
                font=dict(family="Inter, sans-serif", size=12, color="#cbd5e1"),
            )
            eps_chart = fig_to_json(fig_eps)

            # Drift chart
            drift_events = sorted(
                [e for e in earnings_profile.events if e.drift_1d is not None],
                key=lambda e: e.date
            )[-12:]
            if drift_events:
                fig_drift = go.Figure()
                d_quarters = [e.quarter for e in drift_events]
                for days_label, get_val, color in [
                    ("1 Tag", lambda e: e.drift_1d, "#64C8FF"),
                    ("5 Tage", lambda e: e.drift_5d, "#a855f7"),
                    ("20 Tage", lambda e: e.drift_20d, "#f97316"),
                ]:
                    vals = [get_val(e) for e in drift_events]
                    fig_drift.add_trace(go.Scatter(
                        x=d_quarters, y=vals, name=days_label,
                        mode="lines+markers", line=dict(color=color, width=2),
                        marker=dict(size=8),
                    ))
                fig_drift.add_hline(y=0, line_dash="dash", line_color="rgba(255,255,255,0.3)")
                fig_drift.update_layout(
                    template="plotly_dark", height=350,
                    paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                    yaxis_title="Kursaenderung (%)", xaxis_title="Quartal",
                    legend=dict(orientation="h", yanchor="bottom", y=1.02),
                    margin=dict(l=50, r=20, t=30, b=50), xaxis_tickangle=-45,
                    font=dict(family="Inter, sans-serif", size=12, color="#cbd5e1"),
                )
                drift_chart = fig_to_json(fig_drift)
    except Exception:
        pass

    # ATR + Position Sizing defaults, in EUR wie stats["current_price"] (A6)
    fx_rate = stats.get("fx_rate") or 1.0
    dcf = dcf_umrechnen(dcf, fx_rate)
    atr_val = None
    try:
        atr_series = calc_atr(hist["High"], hist["Low"], hist["Close"], 14)
        atr_val = float(atr_series.dropna().iloc[-1]) * fx_rate if not atr_series.dropna().empty else None
    except Exception:
        pass

    corr_chart = "null"
    try:
        corr_df = results_map.get("correlation")
        if corr_df is not None and not corr_df.empty:
            from charts import plot_correlation_matrix
            corr_chart = fig_to_json(plot_correlation_matrix(
                corr_df, f"Korrelation — {display_ticker} vs. Benchmarks"
            ))
    except Exception:
        pass

    ps_defaults = None
    try:
        if atr_val and stats.get("current_price"):
            ps_defaults = calc_position_sizing(
                current_price=stats["current_price"],
                atr_val=atr_val,
                portfolio_value=10000,
                max_risk_pct=0.02,
            )
    except Exception:
        pass

    # === Build context ===
    ctx = {
        "ticker": ticker,
        "display_ticker": display_ticker,
        "stats": stats,
        "time_filter": time_filter,
        "charts": charts,
        "rsi_val": rsi_val,
        "macd_bullish": macd_bullish,
        "boll_signal": boll_signal,
        "last_k": last_k,
        "returns_stats": returns_stats,
        "fin_data": fin_data,
        "sweeps": sweeps,
        "smc_data": smc_data,
        "sec_insider": results_map.get("sec_insider"),
        "swing": swing,
        "flow": flow,
        "dcf": dcf,
        "balance": balance,
        "margins": margins,
        "margins_chart": margins_chart,
        "peers_html": peers_html,
        "div_data": div_data,
        "div_chart": div_chart,
        "insider": insider,
        "analyst": analyst,
        "earnings_profile": earnings_profile,
        "eps_chart": eps_chart,
        "drift_chart": drift_chart,
        "atr_val": atr_val,
        "sum_data": sum_data,
        "macro_events": macro_events,
        "opts": opts,
        "company_news": company_news,
        "quant_data": quant_data,
        "signal_history": signal_history,
        "corr_chart": corr_chart,
        "kursverhalten": kursverhalten_data,
        "ps_defaults": ps_defaults,
        "info_data": info_data,
        "fmt_price": _fmt_price,
        "fmt_big": _fmt_big,
    }
    return ctx


# ---------------------------------------------------------------------------
# Page: Positions-Analyse (Input-Seite)
# ---------------------------------------------------------------------------

@router.get("/analysis/position", response_class=HTMLResponse)
async def analysis_position_page(request: Request):
    import asyncio
    templates = request.app.state.templates

    def _load_positions():
        from services.watchlist import get_open_positions
        positions = get_open_positions()
        # Aktuelle Kurse laden für P&L-Anzeige im Dropdown
        enriched = []
        for p in positions:
            ticker = p["ticker"]
            try:
                details = cached_stock_details(ticker)
                if details and details.get("stats"):
                    current_price = _safe_float(details["stats"].get("current_price"), 0)
                    buy_price = p["position"].get("buy_price", 0) or 0
                    quantity = p["position"].get("quantity", 0) or 0
                    if buy_price > 0 and current_price > 0:
                        pnl_pct = ((current_price - buy_price) / buy_price) * 100
                    else:
                        pnl_pct = None
                    p["pnl_pct"] = pnl_pct
                    p["current_price"] = current_price
                else:
                    p["pnl_pct"] = None
                    p["current_price"] = None
            except Exception:
                p["pnl_pct"] = None
                p["current_price"] = None
            enriched.append(p)
        return enriched

    open_positions = await asyncio.to_thread(_load_positions)

    ctx = {
        "current_path": "/analysis",
        "open_positions": open_positions,
    }
    return templates.TemplateResponse(
        request=request,
        name="pages/analysis_position.html",
        context=ctx,
    )


# ---------------------------------------------------------------------------
# HTMX Partial: Positions-Analyse laden
# ---------------------------------------------------------------------------

@router.post("/analysis/position/load", response_class=HTMLResponse)
async def analysis_position_load(
    request: Request,
    ticker: str = Form(""),
    buy_date: str = Form(""),
    buy_price: str = Form(""),
    quantity: str = Form(""),
    stop_loss: str = Form(""),
    take_profit: str = Form(""),
    volume_modifier: str = Form("mittel"),
    input_mode: str = Form("manual"),
    position_select: str = Form(""),
):
    import asyncio
    templates = request.app.state.templates

    def _to_float(v):
        try:
            return float(v) if v else 0.0
        except ValueError:
            return 0.0
            
    buy_price_f = _to_float(buy_price)
    quantity_f = _to_float(quantity)
    stop_loss_f = _to_float(stop_loss)
    take_profit_f = _to_float(take_profit)

    ticker = ticker.strip()
    if not ticker:
        return HTMLResponse(
            "<div class='alert alert-danger'>Bitte einen Ticker angeben.</div>"
        )
    if buy_price_f <= 0 or quantity_f <= 0:
        return HTMLResponse(
            "<div class='alert alert-danger'>Kaufkurs und Stückzahl müssen > 0 sein.</div>"
        )

    ctx = await asyncio.to_thread(
        _build_position_analysis_context,
        ticker, buy_date, buy_price_f, quantity_f,
        stop_loss_f if stop_loss_f > 0 else None,
        take_profit_f if take_profit_f > 0 else None,
        volume_modifier,
        position_select or None,
    )

    if isinstance(ctx, str):
        return HTMLResponse(ctx)

    ctx["input_mode"] = input_mode

    return templates.TemplateResponse(
        request=request,
        name="partials/analysis_position_content.html",
        context=ctx,
    )


def _stop_historie(position_id: str | None) -> dict:
    """Einstiegs- und vorheriger Stop; leer ohne gespeicherte Position."""
    if not position_id:
        return {}
    try:
        from services.watchlist import initialer_stop, vorheriger_stop
        return {"initial_stop": initialer_stop(position_id),
                "previous_stop": vorheriger_stop(position_id)}
    except Exception:
        logger.warning("Stop-Historie für Position %s nicht lesbar.",
                       position_id, exc_info=True)
        return {}


def _build_position_analysis_context(
    raw_ticker: str,
    buy_date: str,
    buy_price: float,
    quantity: float,
    stop_loss: float | None,
    take_profit: float | None,
    volume_modifier: str,
    position_id: str | None = None,
) -> dict | str:
    """Baut den vollständigen Kontext für die Positions-Analyse.

    `position_id` ist nur im Portfolio-Modus gesetzt; im manuellen Modus gibt
    es keine gespeicherte Position und damit keine Stop-Historie. Alles, was
    daran hängt (R-Multiple, Ratchet-Prüfung), bleibt dann leer — das ist
    korrekt, nicht defizitär.
    """
    from datetime import datetime, date

    # Resolve ticker
    resolved = resolve_ticker(raw_ticker)
    if resolved:
        ticker = resolved["ticker"]
        display_ticker = resolved.get("display", ticker)
    else:
        ticker = raw_ticker.upper()
        display_ticker = ticker

    # Lade Aktiendetails
    try:
        details = cached_stock_details(ticker)
    except Exception as e:
        return f"<div class='alert alert-danger'>Fehler beim Laden: {e}</div>"

    if details is None:
        return f"<div class='alert alert-danger'>Keine Daten für <b>{ticker}</b> gefunden.</div>"

    stats = details["stats"]
    # Kaufpreis, Stop und aktueller Kurs stehen auf dieser Seite in EUR, also
    # auch jede Reihe, die mit ihnen verrechnet wird (Audit A6).
    fx_rate = stats.get("fx_rate") or 1.0
    hist = kurse_umrechnen(details["hist_1y"], fx_rate)
    hist_score = kurse_umrechnen(details["hist_2y"], fx_rate)
    info_data = details.get("info", {})
    current_price = _safe_float(stats.get("current_price"), 0)

    if current_price <= 0:
        return "<div class='alert alert-danger'>Kein aktueller Kurs verfügbar.</div>"

    # ── Positionsdaten berechnen ────────────────────────────────
    total_invested = buy_price * quantity
    current_value = current_price * quantity
    pnl_eur = current_value - total_invested
    pnl_pct = ((current_price - buy_price) / buy_price) * 100 if buy_price > 0 else 0

    # Haltedauer
    holding_days = 0
    if buy_date:
        try:
            buy_dt = datetime.strptime(buy_date, "%Y-%m-%d").date()
            holding_days = (date.today() - buy_dt).days
        except ValueError:
            pass

    # Annualisierte Rendite (nur für Positionen >= 30 Tage)
    annualized_return = 0.0
    if holding_days >= 30 and buy_price > 0:
        total_return = current_price / buy_price
        if total_return > 0:
            annualized_return = (total_return ** (365.0 / holding_days) - 1) * 100
    else:
        annualized_return = pnl_pct

    # SMA-Distanzen
    sma20_dist = None
    sma50_dist = None
    sma200_dist = None
    try:
        close = hist["Close"]
        if len(close) >= 20:
            sma20 = float(close.rolling(20).mean().iloc[-1])
            sma20_dist = ((current_price - sma20) / sma20) * 100 if sma20 > 0 else None
        if len(close) >= 50:
            sma50 = float(close.rolling(50).mean().iloc[-1])
            sma50_dist = ((current_price - sma50) / sma50) * 100 if sma50 > 0 else None
        if len(close) >= 200:
            sma200 = float(close.rolling(200).mean().iloc[-1])
            sma200_dist = ((current_price - sma200) / sma200) * 100 if sma200 > 0 else None
    except Exception:
        pass

    # ATR
    atr_val = None
    try:
        atr_series = calc_atr(hist["High"], hist["Low"], hist["Close"], 14)
        atr_val = float(atr_series.dropna().iloc[-1]) if not atr_series.dropna().empty else None
    except Exception:
        pass

    pos_data = {
        "buy_price": buy_price,
        "buy_date": buy_date,
        "quantity": quantity,
        "current_price": current_price,
        "total_invested": total_invested,
        "current_value": current_value,
        "pnl_eur": pnl_eur,
        "pnl_pct": pnl_pct,
        "holding_days": holding_days,
        "annualized_return": annualized_return,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "sma20_dist": sma20_dist,
        "sma50_dist": sma50_dist,
        "sma200_dist": sma200_dist,
        "atr_val": atr_val,
    }

    # Stop-Historie (P3-01). Erst damit sind R-Multiple und die Prüfung auf
    # gelockerte Stops überhaupt berechenbar — die Positionstabelle kennt nur
    # den aktuellen Stop, ein nachgezogener überschreibt den ursprünglichen.
    pos_data["position_id"] = position_id
    pos_data.update(_stop_historie(position_id))

    # ── Scoring (bestehende Engine wiederverwenden) ─────────────
    sum_data = {}
    try:
        sum_data = calc_technical_summary(stats, hist_score, info=info_data, ticker=ticker)
    except Exception:
        pass

    # ── Fundamentaldaten ───────────────────────────────────────
    dcf = None
    balance = None
    try:
        dcf = dcf_umrechnen(calc_dcf_valuation(info_data), fx_rate)
    except Exception:
        pass
    try:
        balance = calc_balance_sheet_quality(info_data)
    except Exception:
        pass

    # ── Enriched Checklist (Positionsrelevanz) ─────────────────
    enriched_checklist = []
    if sum_data and sum_data.get("checklist"):
        enriched_checklist = generate_position_relevance(
            sum_data["checklist"], pos_data
        )

    # ── Position Score + Recommendation (V2 Engine) ──────────────
    rec = {}
    cat_scores = {}
    cat_max = {}
    position_analysis = None
    v2_result = None
    try:
        from services.scoring import calc_full_score
        from services.position_analysis import calc_position_analysis
        score_result = calc_full_score(hist_score, info_data, ticker)
        if score_result:
            v2_result = calc_position_analysis(
                score_result, pos_data, dcf_data=dcf,
                balance_data=balance,
                volume_modifier=volume_modifier,
                hist=hist,
            )
            position_analysis = v2_result.get("position_analysis")
            rec = v2_result.get("legacy_rec", {})
            cat_scores = dict(score_result.cat_scores)
            cat_max = dict(score_result.cat_max)
    except Exception:
        # Der Nutzer bekommt unten eine Ersatzempfehlung zu sehen; ohne
        # Protokoll wäre nicht mehr feststellbar, WARUM sie erschienen ist.
        logger.error("Positions-Scoring (V2) für %s fehlgeschlagen — "
                     "Ersatzempfehlung wird ausgegeben.", ticker, exc_info=True)
        rec = {
            "position_score": 50,
            "action": "HALTEN",
            "action_css": "halten",
            "action_detail": "Position beibehalten — Scoring-Fehler.",
            "rc_color": "rc-blue",
            "reasoning": {
                "technisch": "Scoring-Engine nicht verfügbar.",
                "fundamental": "—",
                "positionsspezifisch": "—",
                "risikofaktoren": ["Scoring-Engine-Fehler — manuelle Prüfung empfohlen."],
            },
            "steps": ["Manuelle Analyse empfohlen."],
            "modifier_badge": "Mittlere Position (5–15% Portfolio)",
            "volume_modifier": volume_modifier,
        }

    # Snapshot des Positionspfads (P3-03). Ohne ihn war keine der zwölf
    # Gewichtungen des Positions-Scores je gegen ein Ergebnis prüfbar — die
    # Messung lässt sich für vergangene Aufrufe nicht nachholen.
    #
    # Die Kadenz-Regel prüft gegen die neue Richtung, nicht nur gegen das
    # Datum: ein Kippen von "halten" auf "verkaufen" ist ein echtes Ereignis
    # und soll erfasst werden, auch wenn der letzte Snapshot jung ist.
    try:
        if position_analysis is not None:
            from database import get_session
            from snapshot_engine.position_snapshot import (
                ist_position_snapshot_faellig, position_snapshot_erfassen,
                richtung_aus_empfehlung,
            )
            richtung = richtung_aus_empfehlung(
                getattr(position_analysis.recommendation, "primary", None),
                side=position_analysis.side,
            )
            session = get_session()
            try:
                if ist_position_snapshot_faellig(session, ticker, richtung):
                    position_snapshot_erfassen(
                        session, ticker, position_analysis,
                        # Originalwährung, siehe Signal-Erfassung oben
                        kurs=float(details["hist_1y"]["Close"].dropna().iloc[-1]),
                    )
            finally:
                session.close()
    except Exception:
        logger.warning("Positions-Snapshot für %s fehlgeschlagen.", ticker,
                       exc_info=True)

    ctx = {
        "ticker": ticker,
        "display_ticker": display_ticker,
        "stats": stats,
        "pos_data": pos_data,
        "dcf": dcf,
        "balance": balance,
        "sum_data": sum_data,
        "enriched_checklist": enriched_checklist,
        "rec": rec,
        "cat_scores": cat_scores,
        "cat_max": cat_max,
        "fmt_price": _fmt_price,
        "fmt_big": _fmt_big,
        # V2 additions
        "pa": position_analysis,
        "v2_result": v2_result,
    }
    return ctx


# ---------------------------------------------------------------------------
# HTMX Partial: Empfehlung re-rendern (Volume-Modifier-Wechsel)
# ---------------------------------------------------------------------------

@router.get("/api/analysis/position/recommendation", response_class=HTMLResponse)
async def position_recommendation_rerender(
    request: Request,
    volume_modifier: str = Query("mittel"),
    rec_ticker: str = Query(""),
    rec_buy_price: float = Query(0),
    rec_quantity: float = Query(0),
    rec_buy_date: str = Query(""),
    rec_current_price: float = Query(0),
    rec_confidence: float = Query(50),
    rec_stop_loss: str = Query(""),
    rec_take_profit: str = Query(""),
    rec_atr_val: str = Query(""),
    rec_sma200_dist: str = Query(""),
    rec_pnl_pct: float = Query(0),
    rec_pnl_eur: float = Query(0),
    rec_holding_days: int = Query(0),
    rec_total_invested: float = Query(0),
    rec_current_value: float = Query(0),
    rec_position_id: str = Query(""),
):
    import asyncio
    templates = request.app.state.templates

    def _rerender():
        ticker = rec_ticker.strip()
        if not ticker:
            return "<div class='alert alert-danger'>Kein Ticker angegeben.</div>"

        pos_data = {
            "buy_price": rec_buy_price,
            "buy_date": rec_buy_date,
            "quantity": rec_quantity,
            "current_price": rec_current_price,
            "stop_loss": _safe_float(rec_stop_loss),
            "take_profit": _safe_float(rec_take_profit),
            "atr_val": _safe_float(rec_atr_val),
            "sma200_dist": _safe_float(rec_sma200_dist),
            "pnl_pct": rec_pnl_pct,
            "pnl_eur": rec_pnl_eur,
            "holding_days": rec_holding_days,
            "total_invested": rec_total_invested,
            "current_value": rec_current_value,
            **_stop_historie(rec_position_id),
        }

        # Re-score mit neuem Volume Modifier
        try:
            details = cached_stock_details(ticker)
            if not details:
                return "<div class='alert alert-danger'>Keine Daten verfügbar.</div>"

            fx_rate = details["stats"].get("fx_rate") or 1.0
            hist = kurse_umrechnen(details["hist_1y"], fx_rate)
            hist_score = kurse_umrechnen(details["hist_2y"], fx_rate)
            info_data = details.get("info", {})

            from services.scoring import calc_full_score
            from services.position_analysis import calc_position_analysis
            score_result = calc_full_score(hist_score, info_data, ticker)
            if score_result:
                dcf = balance = None
                try:
                    dcf = dcf_umrechnen(calc_dcf_valuation(info_data), fx_rate)
                    balance = calc_balance_sheet_quality(info_data)
                except Exception:
                    logger.warning("Bewertung für %s nicht berechenbar.",
                                   ticker, exc_info=True)

                v2_result = calc_position_analysis(
                    score_result, pos_data, dcf_data=dcf,
                    balance_data=balance,
                    volume_modifier=volume_modifier,
                    hist=hist,
                )
                position_analysis = v2_result.get("position_analysis")
                rec = v2_result.get("legacy_rec", {})
                cat_scores = dict(score_result.cat_scores)
                cat_max = dict(score_result.cat_max)
                
                return {
                    "rec": rec, 
                    "cat_scores": cat_scores, 
                    "cat_max": cat_max,
                    "pa": position_analysis,
                    "v2_result": v2_result,
                    "fmt_price": _fmt_price,
                    "fmt_big": _fmt_big,
                }
        except Exception:
            logger.warning("Empfehlungs-Rerender für %s fehlgeschlagen — "
                           "Ersatzempfehlung wird ausgegeben.",
                           rec_ticker or "?", exc_info=True)

        return {
            "rec": {
                "position_score": 50,
                "action": "HALTEN",
                "action_css": "halten",
                "action_detail": "Position beibehalten — Scoring-Fehler.",
                "rc_color": "rc-blue",
                "reasoning": {
                    "technisch": "—", "fundamental": "—",
                    "positionsspezifisch": "—",
                    "risikofaktoren": ["Scoring nicht verfügbar."],
                },
                "steps": ["Manuelle Analyse empfohlen."],
                "modifier_badge": "—",
                "volume_modifier": volume_modifier,
            },
            "cat_scores": {},
            "cat_max": {},
            "pa": None,
            "v2_result": None,
            "fmt_price": _fmt_price,
            "fmt_big": _fmt_big,
        }

    result = await asyncio.to_thread(_rerender)

    if isinstance(result, str):
        return HTMLResponse(result)

    return templates.TemplateResponse(
        request=request,
        name="partials/position_recommendation.html",
        context=result,
    )


@router.get("/analysis/sec-fundamentals", response_class=HTMLResponse)
async def sec_fundamentals_fragment(request: Request,
                                    ticker: str = Query("")):
    """Die SEC-Bestaende zu einem Titel, als HTMX-Fragment nachgeladen.

    Bewusst nicht Teil von `POST /analysis/load`: die Insider-Abfrage laeuft
    fuer einen grossen Titel ueber mehrere tausend Zeilen, und der Reiter wird
    selten geoeffnet. Er laedt deshalb erst beim Anklicken.
    """
    import asyncio

    templates = request.app.state.templates
    titel = (ticker or "").strip().upper()
    if not titel:
        return HTMLResponse(
            "<div class='alert alert-danger'>Kein Ticker angegeben.</div>")

    from services.cache_core import cached_sec_fundamentaldaten

    try:
        daten = await asyncio.to_thread(cached_sec_fundamentaldaten, titel)
    except Exception as e:
        logger.error("SEC-Fundamentaldaten fuer %s fehlgeschlagen: %s",
                     titel, e, exc_info=True)
        return HTMLResponse(
            f"<div class='alert alert-danger'>Fundamentaldaten nicht "
            f"ladbar: {e}</div>")

    return templates.TemplateResponse(
        request=request,
        name="partials/sec_fundamentals.html",
        context={"sec": daten},
    )
