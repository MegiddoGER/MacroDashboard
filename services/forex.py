"""
services/forex.py — Wechselkurs-Service für EUR-Konvertierung.

Alle Preise im MacroDashboard werden in EUR angezeigt.
Aktien werden von ihrer Heimatbörse gezogen (beste Datenqualität),
aber dann nach EUR umgerechnet.

Cache: 1 Stunde pro Währungspaar.
Fallback: Statische Rates bei API-Fehler.
"""

import warnings
import time
from datetime import timedelta

import yfinance as yf


# ---------------------------------------------------------------------------
# Fallback-Kurse (ungefähre Werte, falls API ausfällt)
# ---------------------------------------------------------------------------

_FALLBACK_RATES_TO_EUR = {
    "EUR": 1.0,
    "USD": 0.92,
    "GBP": 1.16,
    "CHF": 0.95,
    "DKK": 0.134,
    "SEK": 0.088,
    "NOK": 0.086,
    "JPY": 0.0062,
    "CAD": 0.68,
    "AUD": 0.60,
    "HKD": 0.118,
    "CNY": 0.127,
    "KRW": 0.00068,
    "INR": 0.011,
    "BRL": 0.16,
    "ILS": 0.25,
    "TWD": 0.029,
    "SGD": 0.69,
    "ZAR": 0.050,
    "MXN": 0.054,
    "PLN": 0.23,
    "CZK": 0.040,
    "HUF": 0.0026,
    "TRY": 0.027,
}


# ---------------------------------------------------------------------------
# Cache: {currency: (rate, timestamp)}
# ---------------------------------------------------------------------------

_rate_cache: dict[str, tuple[float, float]] = {}
_CACHE_TTL = 3600  # 1 Stunde


def get_rate_to_eur(currency: str) -> float:
    """Gibt den Umrechnungskurs einer Währung nach EUR zurück.

    Beispiele:
        get_rate_to_eur("USD") → 0.92  (1 USD = 0.92 EUR)
        get_rate_to_eur("EUR") → 1.0
        get_rate_to_eur("GBP") → 1.16  (1 GBP = 1.16 EUR)

    Cached für 1 Stunde. Fallback auf statische Rates bei Fehler.
    Untereinheiten ("GBp") nur in Yahoos Schreibweise: nach .upper() ist Pence
    nicht mehr von Pfund zu unterscheiden.
    """
    if currency in _UNTEREINHEITEN:
        return get_rate_to_eur(_UNTEREINHEITEN[currency]) / 100
    currency = currency.upper().strip()

    rate = get_live_rate_to_eur(currency)
    if rate is not None:
        return rate

    # Fallback
    fallback = _FALLBACK_RATES_TO_EUR.get(currency, 1.0)
    warnings.warn(
        f"forex: Kein Live-Kurs für {currency}/EUR verfügbar, "
        f"verwende Fallback-Rate {fallback}"
    )
    return fallback


def get_live_rate_to_eur(currency: str) -> float | None:
    """Wie `get_rate_to_eur`, aber None statt eines statischen Ersatzkurses."""
    currency = currency.upper().strip()

    if currency == "EUR":
        return 1.0

    # Cache prüfen
    now = time.time()
    cached = _rate_cache.get(currency)
    if cached and (now - cached[1]) < _CACHE_TTL:
        return cached[0]

    # Live-Rate holen via yfinance
    rate = _fetch_rate(currency)
    if rate is not None:
        _rate_cache[currency] = (rate, now)
    return rate


# Yahoo notiert manche Börsen in der Untereinheit: London in Pence ("GBp").
_UNTEREINHEITEN = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}


def umrechnungsfaktor(von: str | None, nach: str | None) -> float | None:
    """Faktor von einer Yahoo-Währung in eine andere, Untereinheiten inklusive.

    None, wenn kein Live-Kurs vorliegt: für Bewertungen ist kein Ergebnis
    besser als eines mit veraltetem Ersatzkurs. Fehlt eine der Angaben, gelten
    beide als gleich.
    """
    if not von or not nach or von == nach:
        return 1.0
    haupt_von = _UNTEREINHEITEN.get(von, von).upper()
    haupt_nach = _UNTEREINHEITEN.get(nach, nach).upper()
    faktor = ((0.01 if von in _UNTEREINHEITEN else 1.0)
              / (0.01 if nach in _UNTEREINHEITEN else 1.0))
    if haupt_von == haupt_nach:
        return faktor
    kurs_von = get_live_rate_to_eur(haupt_von)
    kurs_nach = get_live_rate_to_eur(haupt_nach)
    if kurs_von is None or kurs_nach is None:
        return None
    return faktor * kurs_von / kurs_nach


def kurse_umrechnen(hist, faktor: float):
    """Kopie einer OHLCV-Reihe mit umgerechneten Preisen, Volumen unverändert."""
    kopie = hist.copy()
    spalten = [s for s in ("Open", "High", "Low", "Close") if s in kopie.columns]
    kopie[spalten] = kopie[spalten] * faktor
    return kopie


def kursreihe_in_eur(reihe, currency: str):
    """Schlusskursreihe in EUR, jeder Tag mit dem Wechselkurs dieses Tages.

    Ohne Wechselkurshistorie gilt der heutige Kurs für die ganze Reihe.
    """
    haupt = _UNTEREINHEITEN.get(currency, currency).upper()
    if haupt == "EUR" or reihe.empty:
        return reihe
    try:
        fx = yf.Ticker(f"{haupt}EUR=X").history(
            start=(reihe.index[0] - timedelta(days=7)).strftime("%Y-%m-%d"))["Close"]
        fx.index = fx.index.tz_localize(None).normalize()
        fx = fx[~fx.index.duplicated(keep="last")].dropna()
        tage = fx.reindex(reihe.index.normalize(), method="ffill").bfill()
        if not tage.isna().any():
            teiler = 100 if currency in _UNTEREINHEITEN else 1
            return reihe * tage.to_numpy() / teiler
    except Exception as exc:
        warnings.warn(f"forex: keine Kurshistorie für {haupt}/EUR: {exc}")
    return reihe * get_rate_to_eur(currency)


def dcf_umrechnen(dcf: dict | None, faktor: float) -> dict | None:
    """DCF-Ergebnis mit umgerechneten Kursfeldern; Prozentwerte bleiben."""
    if not dcf:
        return dcf
    felder = ("fair_value", "fair_value_low", "fair_value_high", "current_price")
    return {**dcf, **{f: round(dcf[f] * faktor, 2) for f in felder}}


def _fetch_rate(currency: str) -> float | None:
    """Holt den Live-Wechselkurs via yfinance Forex-Pair.

    yfinance Forex-Pairs: EURUSD=X gibt den EUR/USD Kurs
    (d.h. wie viel USD man für 1 EUR bekommt).
    Wir brauchen den inversen: 1 USD → x EUR.
    """
    try:
        # Pair: {currency}EUR=X → gibt "1 {currency} = x EUR"
        pair = f"{currency}EUR=X"
        tk = yf.Ticker(pair)
        hist = tk.history(period="5d")

        if hist is not None and not hist.empty:
            rate = float(hist["Close"].dropna().iloc[-1])
            if 0.0001 < rate < 10000:  # Sanity-Check
                return rate

        # Alternativer Ansatz: EUR{currency}=X (invertiert)
        pair_inv = f"EUR{currency}=X"
        tk_inv = yf.Ticker(pair_inv)
        hist_inv = tk_inv.history(period="5d")

        if hist_inv is not None and not hist_inv.empty:
            rate_inv = float(hist_inv["Close"].dropna().iloc[-1])
            if rate_inv > 0:
                return 1.0 / rate_inv

    except Exception as exc:
        warnings.warn(f"forex._fetch_rate({currency}): {exc}")

    return None


def convert_to_eur(value: float | None, currency: str) -> float | None:
    """Rechnet einen Betrag von einer beliebigen Währung nach EUR um.

    Args:
        value: Betrag in Originalwährung (oder None)
        currency: ISO-Währungscode (z.B. "USD", "EUR", "GBP")

    Returns:
        Betrag in EUR, oder None wenn value None ist
    """
    if value is None:
        return None

    rate = get_rate_to_eur(currency)
    return value * rate


def get_fx_info(currency: str) -> dict:
    """Gibt Wechselkurs-Infos für die UI zurück.

    Returns:
        {"currency": "USD", "rate": 0.92, "is_eur": False, "label": "1 USD = 0.92 EUR"}
    """
    currency = currency.upper().strip()
    rate = get_rate_to_eur(currency)
    is_eur = currency == "EUR"

    return {
        "currency": currency,
        "rate": round(rate, 4),
        "is_eur": is_eur,
        "label": f"1 {currency} = {rate:.4f} EUR" if not is_eur else "EUR (keine Umrechnung)",
    }
