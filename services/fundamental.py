
#fundamental.py — Fundamentale Analyse-Funktionen.
#Enthält: DCF, Bilanzqualität, Margen-Trends, Peer-Vergleich,Dividendenanalyse, Insider/Institutionelle, Analysten-Konsens.
import warnings
import pandas as pd
import numpy as np
import yfinance as yf

from services import sector_map
from services.forex import umrechnungsfaktor
from services.sector_map import normalize_sector

# ---------------------------------------------------------------------------
# Dynamische Risk-Free Rate (Live Treasury Yield)
# ---------------------------------------------------------------------------

_cached_risk_free: dict[str, float | None] = {"value": None, "timestamp": 0}

def _get_live_risk_free_rate(fallback: float = 0.03) -> float:
    """Zieht den aktuellen 10Y US-Treasury Yield als Risk-Free Rate.
    
    Cached den Wert für 1 Stunde, um API-Calls zu minimieren.
    Fallback: 3 % bei Fehler oder fehlenden Daten.
    """
    import time
    now = time.time()
    cached_ts = _cached_risk_free["timestamp"] or 0
    if _cached_risk_free["value"] is not None and (now - cached_ts) < 3600:
        return _cached_risk_free["value"]
    try:
        tnx = yf.Ticker("^TNX").history(period="5d")
        if tnx is not None and not tnx.empty:
            rate = float(tnx["Close"].iloc[-1]) / 100  # z.B. 4.5 → 0.045
            rate = max(0.005, min(rate, 0.12))  # Clamp: 0.5% – 12%
            _cached_risk_free["value"] = rate
            _cached_risk_free["timestamp"] = now
            return rate
    except Exception as exc:
        warnings.warn(f"_get_live_risk_free_rate: {exc}")
    return fallback

# ---------------------------------------------------------------------------
# DCF Fair Value Berechnung
# ---------------------------------------------------------------------------

# Grenzen für das Beta: Yahoos Werte streuen weit darüber hinaus (BP −0,21),
# und ein Beta nahe null ergibt Eigenkapitalkosten unter dem Anleihezins.
BETA_GRENZEN = (0.5, 2.0)
# Gesetzt, nicht gemessen: darüber sagt das Ergebnis mehr über die Eingaben
# als über die Aktie (Vodafone +544 % trotz geprüfter Eingaben).
MAX_UPSIDE_PCT = 200.0


def _zahl_oder_none(wert) -> float | None:
    try:
        zahl = float(wert)
    except (TypeError, ValueError):
        return None
    return zahl if np.isfinite(zahl) else None


def umsatzwachstum_pro_jahr(jahreswerte: list[float] | None) -> float | None:
    """Jährliches Umsatzwachstum über die vorliegenden Geschäftsjahre (max. 4).

    Yahoos `revenueGrowth` ist ein einzelnes Quartal gegen das Vorjahr und
    taugt nicht zum Fortschreiben über fünf Jahre (BP +41 % gegen −8 %).
    """
    jahre = (jahreswerte or [])[:4]
    if len(jahre) < 2 or jahre[0] <= 0 or jahre[-1] <= 0:
        return None
    return (jahre[0] / jahre[-1]) ** (1 / (len(jahre) - 1)) - 1


def calc_dcf_valuation(info: dict) -> dict | None:
    """Berechnet den DCF Fair Value mit dynamischer Kapitalstruktur.

    WACC-Berechnung nutzt die tatsächliche EK/FK-Gewichtung des Unternehmens
    statt einer pauschalen 70/30-Annahme. Terminal Growth Rate variiert
    nach Sektor für realistischere Bewertungen.

    Der Free Cashflow ist das Mittel der letzten drei (mindestens zwei)
    Geschäftsjahre aus der Kapitalflussrechnung (`info["fcf_jahreswerte"]`,
    gesetzt von `get_stock_details`); ohne sie gibt es keinen Wert.

    None auch für Finanzwerte und REITs: bei Banken ist der operative Cashflow
    Bilanzbewegung, bei REITs fehlen die Objektkäufe im Capex.

    `nicht_belastbar` nennt die Gründe, aus denen das Ergebnis nicht in einen
    Score eingehen darf (fehlende Eingaben, unplausibles Ergebnis).
    """
    try:
        if normalize_sector(info.get("sector")) == sector_map.FINANCIALS:
            return None
        if "REIT" in (info.get("industry") or ""):
            return None

        jahre = (info.get("fcf_jahreswerte") or [])[:3]
        if len(jahre) < 2:
            return None
        fcf = sum(jahre) / len(jahre)
        # FCF, Schulden und Cash gelten für das ganze Unternehmen, der Teiler
        # muss es auch: `sharesOutstanding` zählt nur die gelistete Gattung
        # (Alphabet 5,89 statt 12,29 Mrd. → Wert je Aktie 2,09× zu hoch).
        shares = info.get("impliedSharesOutstanding") or info.get("sharesOutstanding")
        # Cashflow, Schulden und Cash stehen in der Berichtswährung, der Kurs in
        # der Handelswährung (TSMC: TWD gegen USD). Gerechnet wird in der
        # Berichtswährung, der Wert je Aktie am Ende zurückgerechnet.
        kurs_faktor = umrechnungsfaktor(info.get("currency"),
                                        info.get("financialCurrency"))
        if not kurs_faktor:
            return None
        current_price = info.get("currentPrice") or info.get("regularMarketPrice")
        nicht_belastbar: list[str] = []
        rev_growth = umsatzwachstum_pro_jahr(info.get("umsatz_jahreswerte"))
        if rev_growth is None:
            nicht_belastbar.append("kein Umsatz aus zwei Jahresabschlüssen")
            rev_growth = 0.0
        beta_roh = _zahl_oder_none(info.get("beta"))
        if beta_roh is None:
            nicht_belastbar.append("kein Beta")
            beta_roh = 1.0
        beta = min(max(beta_roh, BETA_GRENZEN[0]), BETA_GRENZEN[1])
        total_debt = info.get("totalDebt", 0) or 0
        total_cash = info.get("totalCash", 0) or 0

        is_proxy_fcf = False
        if fcf <= 0:
            total_rev = info.get("totalRevenue")
            if total_rev and total_rev > 0:
                fcf = total_rev * 0.10  # Proxy: 10% FCF Marge für Growth-Aktien
                is_proxy_fcf = True
            else:
                return None

        if not shares or shares <= 0:
            return None

        # --- Dynamische Kapitalstruktur ---
        # EK-Wert: Aktienanzahl × Kurs, in Berichtswährung wie die Schulden
        market_cap = current_price * shares * kurs_faktor if current_price else None

        # Enterprise Value → Anteil FK / Gesamt
        if market_cap and market_cap > 0 and total_debt >= 0:
            total_capital = market_cap + total_debt
            debt_weight = total_debt / total_capital if total_capital > 0 else 0.0
            equity_weight = 1.0 - debt_weight
        else:
            # Fallback: konservative Annahme
            equity_weight = 0.70
            debt_weight = 0.30

        # Clamp auf sinnvollen Bereich (min 20% EK, max 95% EK)
        equity_weight = max(0.20, min(0.95, equity_weight))
        debt_weight = 1.0 - equity_weight

        # --- WACC ---
        risk_free = _get_live_risk_free_rate()
        erp = 0.055
        cost_of_equity = risk_free + beta * erp

        # After-Tax Cost of Debt (Proxy: Risk-Free + 1.5% Spread, Tax Shield 25%)
        cost_of_debt_pretax = risk_free + 0.015
        tax_rate = 0.25
        cost_of_debt = cost_of_debt_pretax * (1.0 - tax_rate)

        wacc = equity_weight * cost_of_equity + debt_weight * cost_of_debt
        wacc = max(wacc, 0.06)

        # --- Terminal Growth Rate nach Sektor ---
        # Normalisiert, weil yfinance ("Healthcare") und GICS ("Health Care")
        # unterschiedlich schreiben. Der frühere Direktvergleich auf
        # "health care" traf für yfinance-Daten nie — jede Gesundheits-Aktie
        # bekam lautlos den Default statt der Sektor-Rate.
        sector = normalize_sector(info.get("sector"))
        if sector in (sector_map.UTILITIES, sector_map.REAL_ESTATE):
            terminal_growth = 0.020  # Versorger/Immobilien: stabile ~2%
        elif sector in (sector_map.TECHNOLOGY, sector_map.COMMUNICATION):
            terminal_growth = 0.030  # Tech: höheres langfristiges Wachstum ~3%
        elif sector == sector_map.HEALTHCARE:
            terminal_growth = 0.028  # Gesundheit: leicht über Durchschnitt
        else:
            terminal_growth = 0.025  # Default: ~2.5% (nominales BIP)

        # Sicherheit: Terminal Growth darf nicht >= WACC sein
        if terminal_growth >= wacc:
            terminal_growth = wacc * 0.5

        growth = min(max(rev_growth, -0.05), 0.25)

        projected_fcfs = []
        current_fcf = float(fcf)
        for year in range(1, 6):
            year_growth = growth * (1 - (year - 1) * 0.15)
            current_fcf *= (1 + year_growth)
            discounted = current_fcf / ((1 + wacc) ** year)
            projected_fcfs.append(discounted)

        terminal_fcf = current_fcf * (1 + terminal_growth)
        terminal_value = terminal_fcf / (wacc - terminal_growth)
        discounted_terminal = terminal_value / ((1 + wacc) ** 5)

        dcf_ev = sum(projected_fcfs) + discounted_terminal
        equity_value = dcf_ev - total_debt + total_cash
        fair_value_per_share = equity_value / shares / kurs_faktor

        upside_pct = ((fair_value_per_share - current_price) / current_price) * 100 if current_price and current_price > 0 else 0.0
        if upside_pct > MAX_UPSIDE_PCT:
            nicht_belastbar.append(
                f"Ergebnis über +{MAX_UPSIDE_PCT:.0f} % unplausibel")
        margin_of_safety = (not nicht_belastbar
                            and fair_value_per_share > current_price * 1.2) if current_price else False

        # --- Sensitivitätsanalyse: WACC ±1%, Terminal Growth ±0.5% ---
        def _dcf_point(w, tg):
            """Schnelle DCF-Neuberechnung für Sensitivität."""
            if tg >= w:
                tg = w * 0.5
            cf = float(fcf)
            pv_sum = 0.0
            for yr in range(1, 6):
                yg = growth * (1 - (yr - 1) * 0.15)
                cf *= (1 + yg)
                pv_sum += cf / ((1 + w) ** yr)
            tv = cf * (1 + tg) / (w - tg) / ((1 + w) ** 5)
            eq = (pv_sum + tv) - total_debt + total_cash
            return eq / shares / kurs_faktor

        fv_base = fair_value_per_share
        fv_bull = _dcf_point(wacc - 0.01, terminal_growth + 0.005)
        fv_bear = _dcf_point(wacc + 0.01, terminal_growth - 0.005)
        fv_low = min(fv_base, fv_bull, fv_bear)
        fv_high = max(fv_base, fv_bull, fv_bear)

        return {
            "fair_value": round(fair_value_per_share, 2),
            "fair_value_low": round(fv_low, 2),
            "fair_value_high": round(fv_high, 2),
            "current_price": round(current_price, 2) if current_price else 0,
            "upside_pct": round(upside_pct, 1),
            "margin_of_safety": margin_of_safety,
            "wacc": round(wacc * 100, 1),
            "growth_used": round(growth * 100, 1),
            "beta_used": round(beta, 2),
            "nicht_belastbar": nicht_belastbar,
            "terminal_growth_used": round(terminal_growth * 100, 1),
            "equity_weight": round(equity_weight * 100, 1),
            "fcf": fcf,
            "is_proxy_fcf": is_proxy_fcf,
            "dcf_ev": round(dcf_ev, 0),
        }
    except Exception as exc:
        warnings.warn(f"calc_dcf_valuation: {exc}")
        return None


# ---------------------------------------------------------------------------
# Bilanzqualität & Verschuldung
# ---------------------------------------------------------------------------

def calc_balance_sheet_quality(info: dict) -> dict | None:
    """Bewertet die Bilanzqualität anhand von Verschuldungs-Kennzahlen."""
    try:
        debt_to_equity = info.get("debtToEquity")
        current_ratio = info.get("currentRatio")
        quick_ratio = info.get("quickRatio")
        total_debt = info.get("totalDebt", 0) or 0
        total_cash = info.get("totalCash", 0) or 0
        ebitda = info.get("ebitda")

        net_debt = total_debt - total_cash
        net_debt_ebitda = (net_debt / ebitda) if ebitda and ebitda > 0 else None

        warnings_list = []
        score = 0

        if debt_to_equity is not None:
            if debt_to_equity < 50:
                score += 1
            elif debt_to_equity > 150:
                score -= 1
                warnings_list.append("Hohe Verschuldung (D/E > 150%)")

        if current_ratio is not None:
            if current_ratio > 1.5:
                score += 1
            elif current_ratio < 1.0:
                score -= 1
                warnings_list.append("Kurzfristige Liquidität kritisch (CR < 1.0)")

        if net_debt_ebitda is not None:
            if net_debt_ebitda < 2.0:
                score += 1
            elif net_debt_ebitda > 4.0:
                score -= 1
                warnings_list.append(f"Hohe Nettoverschuldung ({net_debt_ebitda:.1f}x EBITDA)")

        if score >= 2:
            label = "Solide "
        elif score >= 0:
            label = "Akzeptabel "
        else:
            label = "Kritisch "

        return {
            "debt_to_equity": round(debt_to_equity, 1) if debt_to_equity else None,
            "current_ratio": round(current_ratio, 2) if current_ratio else None,
            "quick_ratio": round(quick_ratio, 2) if quick_ratio else None,
            "total_debt": total_debt,
            "total_cash": total_cash,
            "net_debt": net_debt,
            "net_debt_ebitda": round(net_debt_ebitda, 1) if net_debt_ebitda else None,
            "label": label,
            "score": score,
            "warnings": warnings_list,
        }
    except Exception as exc:
        warnings.warn(f"calc_balance_sheet_quality: {exc}")
        return None


# ---------------------------------------------------------------------------
# Margen- & Cashflow-Trends (Multi-Year)
# ---------------------------------------------------------------------------

def get_margin_trends(ticker: str) -> list[dict] | None:
    """Extrahiert Margen und Cashflow über mehrere Jahre."""
    try:
        tk = yf.Ticker(ticker)
        fin = tk.financials
        cf = tk.cashflow

        if fin is None or fin.empty:
            return None

        years = sorted(fin.columns)
        records = []

        for yr in years:
            yr_data = fin[yr]
            revenue = yr_data.get("Total Revenue")
            gross_profit = yr_data.get("Gross Profit")
            ebitda_val = yr_data.get("EBITDA")
            net_income = yr_data.get("Net Income")

            gross_margin = (gross_profit / revenue * 100) if revenue and gross_profit and revenue != 0 else None
            ebitda_margin = (ebitda_val / revenue * 100) if revenue and ebitda_val and revenue != 0 else None
            net_margin = (net_income / revenue * 100) if revenue and net_income and revenue != 0 else None

            fcf = None
            if cf is not None and not cf.empty and yr in cf.columns:
                cf_data = cf[yr]
                op_cf = cf_data.get("Operating Cash Flow") or cf_data.get("Total Cash From Operating Activities")
                capex = cf_data.get("Capital Expenditure") or cf_data.get("Capital Expenditures")
                if op_cf is not None and capex is not None and not pd.isna(op_cf) and not pd.isna(capex):
                    fcf = float(op_cf) + float(capex)

            records.append({
                "year": yr.year if hasattr(yr, "year") else str(yr)[:4],
                "revenue": float(revenue) if revenue and not pd.isna(revenue) else None,
                "gross_margin": round(float(gross_margin), 1) if gross_margin and not pd.isna(gross_margin) else None,
                "ebitda_margin": round(float(ebitda_margin), 1) if ebitda_margin and not pd.isna(ebitda_margin) else None,
                "net_margin": round(float(net_margin), 1) if net_margin and not pd.isna(net_margin) else None,
                "fcf": round(fcf, 0) if fcf else None,
            })

        return records if records else None
    except Exception as exc:
        warnings.warn(f"get_margin_trends({ticker}): {exc}")
        return None


# ---------------------------------------------------------------------------
# Peer-Vergleich (Sektor)
# ---------------------------------------------------------------------------

def get_sector_peers(ticker: str, sector: str, industry: str, max_peers: int = 5) -> pd.DataFrame | None:
    """Findet Peers im gleichen Sektor und vergleicht Kennzahlen."""
    try:
        from services.market_data import get_sp500_components
        sp500 = get_sp500_components()
        if sp500 is None or sp500.empty:
            return None

        peers_df = pd.DataFrame()
        if industry:
            peers_df = sp500[sp500["GICS Sub-Industry"].str.contains(industry, case=False, na=False)]
        if peers_df.empty and sector:
            peers_df = sp500[sp500["GICS Sector"].str.contains(sector, case=False, na=False)]

        if peers_df.empty:
            return None

        peer_tickers = [t for t in peers_df["Symbol"].tolist() if t.upper() != ticker.upper()][:max_peers]
        all_tickers = [ticker] + peer_tickers

        records = []
        for t in all_tickers:
            try:
                tk_peer = yf.Ticker(t)
                pinfo = tk_peer.info or {}
                records.append({
                    "Ticker": t,
                    "Name": (pinfo.get("shortName", t) or t)[:25],
                    "KGV": round(pinfo.get("trailingPE", 0) or 0, 1),
                    "EV/EBITDA": round(pinfo.get("enterpriseToEbitda", 0) or 0, 1),
                    "Marge (%)": round((pinfo.get("profitMargins", 0) or 0) * 100, 1),
                    "Wachstum (%)": round((pinfo.get("revenueGrowth", 0) or 0) * 100, 1),
                    "Div. Rendite (%)": round(pinfo.get("dividendYield", 0) or 0, 2),
                })
            except Exception:
                continue

        if not records:
            return None
        return pd.DataFrame(records)
    except Exception as exc:
        warnings.warn(f"get_sector_peers({ticker}): {exc}")
        return None


# ---------------------------------------------------------------------------
# Dividendenanalyse
# ---------------------------------------------------------------------------

def calc_dividend_analysis(ticker: str) -> dict | None:
    """Analysiert die Dividendenhistorie einer Aktie."""
    try:
        tk = yf.Ticker(ticker)
        dividends = tk.dividends
        info = tk.info or {}

        # Yahoo liefert die Rendite in Prozent (KO 2.2), die Ausschüttungsquote
        # als Bruchteil (KO 0.62, Realty Income 2.22) — geprüft am 2026-12-08.
        current_yield = round(info.get("dividendYield", 0) or 0, 2)
        payout_ratio = round((info.get("payoutRatio", 0) or 0) * 100, 1)

        if dividends is None or dividends.empty:
            return {
                "has_dividends": False,
                "current_yield": current_yield,
                "payout_ratio": payout_ratio,
                "annual_dividends": [],
                "growth_rate": None,
                "streak": 0,
            }

        annual = dividends.groupby(dividends.index.year).sum()
        annual_records = [{"year": int(yr), "amount": round(float(val), 4)} for yr, val in annual.items()]

        # Nur abgeschlossene Kalenderjahre: das laufende Jahr ist bis zur
        # letzten Zahlung kleiner als das Vorjahr und bräche jede Serie. Jahre
        # ohne Dividende zählen als 0 und beenden die Serie, statt zu fehlen.
        voll = annual.reindex(
            range(int(annual.index[0]), pd.Timestamp.now().year), fill_value=0.0)

        streak = 0
        values = list(voll.values)
        if len(values) >= 2 and values[-1] >= values[-2] > 0:
            streak = 1  # Start at 1 year (the first year of the comparison)
            for i in range(len(values) - 1, 0, -1):
                if values[i] >= values[i - 1] > 0:
                    streak += 1
                else:
                    break

        growth_rate = None
        if len(values) >= 3 and values[0] > 0:
            years_span = len(values) - 1
            growth_rate = ((values[-1] / values[0]) ** (1 / years_span) - 1) * 100

        return {
            "has_dividends": True,
            "current_yield": current_yield,
            "payout_ratio": payout_ratio,
            "annual_dividends": annual_records,
            "growth_rate": round(growth_rate, 1) if growth_rate else None,
            "streak": streak,
        }
    except Exception as exc:
        warnings.warn(f"calc_dividend_analysis({ticker}): {exc}")
        return None


# ---------------------------------------------------------------------------
# Insider-Transaktionen & Institutionelle Halter
# ---------------------------------------------------------------------------

def get_insider_institutional(ticker: str) -> dict | None:
    """Lädt Insider-Transaktionen, Kongress-Trades und institutionelle Halter.

    Quellen:
    - Corporate Insider + Institutionen: yfinance (kostenlos, immer verfügbar)
    - Kongress-Trades: Kadoa Congress Trading Monitor (kostenlos, kein Token)

    Rückgabe-Dict enthält:
    === Scoring-kompatible Felder (für services/scoring.py) ===
    - purchases_count, sales_count, net_shares, has_summary
    - insider_pct, institutional_pct

    === Kongress-Daten (Kadoa) ===
    - congress_trades: list[dict] — Normalisierte Kongress-Trades
    - has_congress_data: bool

    === DataFrames (für Templates) ===
    - insider_df, institutional_df
    """
    try:
        tk = yf.Ticker(ticker)
        info = tk.info or {}

        # ── Holdings-Anteile aus yfinance info (immer verfügbar) ──
        insider_pct = info.get("heldPercentInsiders")
        institutional_pct = info.get("heldPercentInstitutions")

        # ── yfinance-Daten laden (Insider + Institutionen) ──
        result = _fetch_via_yfinance(ticker, tk, info, insider_pct, institutional_pct)

        # ── Kongress-Trades über Kadoa hinzufügen (kostenlos, kein Token) ──
        try:
            from services.congress_data import fetch_congress_trades
            congress_trades = fetch_congress_trades(ticker)
            # Kadoa wurde erfolgreich abgefragt — Badge immer aktualisieren,
            # auch wenn keine Trades für diesen Ticker existieren.
            result["kadoa_queried"] = True
            result["data_source"] = "yfinance+kadoa"
            if congress_trades:
                result["congress_trades"] = congress_trades
                result["has_congress_data"] = True
        except Exception as exc:
            warnings.warn(f"get_insider_institutional({ticker}): Kadoa-Daten fehlgeschlagen: {exc}")

        return result

    except Exception as exc:
        warnings.warn(f"get_insider_institutional({ticker}): {exc}")
        return None


def _fetch_via_yfinance(ticker: str, tk, info: dict,
                        insider_pct, institutional_pct) -> dict:
    """Lädt Insider- und Institutionelle Daten über yfinance."""

    # ── 1. Aggregierte Insider-Statistik ──
    purchases_count, sales_count = 0, 0
    purchases_shares, sales_shares, net_shares = 0, 0, 0
    has_summary = False
    try:
        ip = tk.insider_purchases
        if ip is not None and not ip.empty:
            has_summary = True
            for _, row in ip.iterrows():
                label = str(row.iloc[0]).strip().lower()
                shares_val = row.get("Shares", 0)
                trans_val = row.get("Trans", 0)
                if pd.isna(shares_val):
                    shares_val = 0
                if pd.isna(trans_val):
                    trans_val = 0
                if label == "purchases":
                    purchases_count = int(trans_val)
                    purchases_shares = int(shares_val)
                elif label == "sales":
                    sales_count = int(trans_val)
                    sales_shares = int(shares_val)
                elif label.startswith("net") and "purchased" in label:
                    net_shares = int(shares_val)
    except Exception:
        pass

    # ── 2. Insider-Transaktionen Detail-Tabelle ──
    insider_df = None
    try:
        ins = tk.insider_transactions
        if ins is not None and not ins.empty:
            display_cols = {}
            if "Insider" in ins.columns:
                display_cols["Insider"] = "Name"
            if "Position" in ins.columns:
                display_cols["Position"] = "Position"
            if "Text" in ins.columns:
                display_cols["Text"] = "Transaktion"
            if "Shares" in ins.columns:
                display_cols["Shares"] = "Aktien"
            if "Value" in ins.columns:
                display_cols["Value"] = "Wert ($)"
            if "Start Date" in ins.columns:
                display_cols["Start Date"] = "Datum"

            available = [c for c in display_cols.keys() if c in ins.columns]
            insider_df = ins[available].head(10).rename(columns=display_cols)

            if "Datum" in insider_df.columns:
                insider_df["Datum"] = pd.to_datetime(
                    insider_df["Datum"], errors="coerce"
                ).dt.strftime("%d.%m.%Y")
    except Exception:
        pass

    # ── 3. Institutionelle Halter ──
    institutional_df = None
    try:
        inst = tk.institutional_holders
        if inst is not None and not inst.empty:
            inst_display = inst.head(15).copy()  # Erhöht von 10 auf 15
            col_map = {
                "Holder": "Halter",
                "Shares": "Aktien",
                "Value": "Wert ($)",
                "pctHeld": "Anteil (%)",
                "pctChange": "Änderung (%)",
                "Date Reported": "Berichtsdatum",
            }
            inst_display = inst_display.rename(
                columns={k: v for k, v in col_map.items() if k in inst_display.columns}
            )
            if "Anteil (%)" in inst_display.columns:
                inst_display["Anteil (%)"] = (
                    inst_display["Anteil (%)"].apply(
                        lambda x: f"{x * 100:.2f}%" if pd.notna(x) else "—"
                    )
                )
            if "Änderung (%)" in inst_display.columns:
                inst_display["Änderung (%)"] = (
                    inst_display["Änderung (%)"].apply(
                        lambda x: f"{x * 100:+.2f}%" if pd.notna(x) else "—"
                    )
                )
            if "Berichtsdatum" in inst_display.columns:
                inst_display["Berichtsdatum"] = pd.to_datetime(
                    inst_display["Berichtsdatum"], errors="coerce"
                ).dt.strftime("%d.%m.%Y")

            institutional_df = inst_display
    except Exception:
        pass

    return {
        "insider_df": insider_df,
        "institutional_df": institutional_df,
        "purchases_count": purchases_count,
        "sales_count": sales_count,
        "purchases_shares": purchases_shares,
        "sales_shares": sales_shares,
        "net_shares": net_shares,
        "insider_pct": round(insider_pct * 100, 2) if insider_pct else None,
        "institutional_pct": round(institutional_pct * 100, 2) if institutional_pct else None,
        "has_summary": has_summary,
        "has_insider_data": insider_df is not None and not insider_df.empty,
        "has_institutional_data": institutional_df is not None and not institutional_df.empty,
        # Leere Quiver-Felder für Template-Kompatibilität
        "quiver_institutional": [],
        "congress_trades": [],
        "quiver_insider_trades": [],
        "net_sentiment_90d": {"buys_count": 0, "sells_count": 0,
                              "buy_value": 0, "sell_value": 0,
                              "net_value": 0, "net_shares": 0},
        "has_congress_data": False,
        "has_quiver_insider": False,
        "has_quiver_institutional": False,
        "data_source": "yfinance",
    }


def _build_insider_df_from_quiver(trades: list[dict]):
    """Baut ein pandas DataFrame aus Quiver-Insider-Trades (Legacy-Kompatibilität)."""
    if not trades:
        return None
    try:
        df = pd.DataFrame(trades[:15])
        rename_map = {
            "name": "Name",
            "role": "Position",
            "trade_type": "Transaktion",
            "shares": "Aktien",
            "value": "Wert ($)",
            "date": "Datum",
        }
        available = {k: v for k, v in rename_map.items() if k in df.columns}
        df = df[list(available.keys())].rename(columns=available)
        return df
    except Exception:
        return None


def _build_institutional_df_from_quiver(holdings: list[dict]):
    """Baut ein pandas DataFrame aus Quiver-Institutional-Holdings (Legacy-Kompatibilität)."""
    if not holdings:
        return None
    try:
        df = pd.DataFrame(holdings[:15])
        rename_map = {
            "institution": "Halter",
            "shares": "Aktien",
            "value": "Wert ($)",
            "shares_change_pct": "Änderung (%)",
            "date": "Berichtsdatum",
        }
        available = {k: v for k, v in rename_map.items() if k in df.columns}
        df = df[list(available.keys())].rename(columns=available)
        if "Änderung (%)" in df.columns:
            df["Änderung (%)"] = df["Änderung (%)"].apply(
                lambda x: f"{x:+.2f}%" if x is not None else "—"
            )
        return df
    except Exception:
        return None



# ---------------------------------------------------------------------------
# Analysten-Konsens
# ---------------------------------------------------------------------------

def get_analyst_consensus(ticker: str) -> dict | None:
    """Lädt Analysten-Kursziele und Empfehlungen."""
    try:
        tk = yf.Ticker(ticker)
        info = tk.info or {}

        target_low = info.get("targetLowPrice")
        target_mean = info.get("targetMeanPrice")
        target_high = info.get("targetHighPrice")
        target_median = info.get("targetMedianPrice")
        current_price = info.get("currentPrice") or info.get("regularMarketPrice")
        num_analysts = info.get("numberOfAnalystOpinions")
        recommendation = info.get("recommendationKey", "—")
        recommendation_mean = info.get("recommendationMean")

        upside_pct = None
        if target_mean and current_price and current_price > 0:
            upside_pct = ((target_mean - current_price) / current_price) * 100

        recs_df = None
        try:
            recs = tk.recommendations
            if recs is not None and not recs.empty:
                recs_df = recs.tail(1)
        except Exception:
            pass

        return {
            "target_low": round(target_low, 2) if target_low else None,
            "target_mean": round(target_mean, 2) if target_mean else None,
            "target_high": round(target_high, 2) if target_high else None,
            "target_median": round(target_median, 2) if target_median else None,
            "current_price": round(current_price, 2) if current_price else None,
            "upside_pct": round(upside_pct, 1) if upside_pct else None,
            "num_analysts": num_analysts,
            "recommendation": recommendation,
            "recommendation_mean": round(recommendation_mean, 1) if recommendation_mean else None,
            "recs_df": recs_df,
        }
    except Exception as exc:
        warnings.warn(f"get_analyst_consensus({ticker}): {exc}")
        return None
