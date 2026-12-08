"""
tests/test_dividende.py — Dividendenanalyse (`calc_dividend_analysis`).

Audit A5, drei unabhängige Fehler:

* **Einheit.** Yahoo liefert `dividendYield` in Prozent (Apple 0.31, Coca-Cola
  2.2) und `payoutRatio` als Bruchteil (Realty Income 2.2226). Die frühere
  `< 1`-Heuristik zeigte Apple mit 31 % und ließ 222 % Ausschüttung als
  "2,2 %" durch — unter der 60-%-Schwelle, also "nachhaltig".
* **Laufendes Jahr.** Bis zur letzten Zahlung liegt es unter dem Vorjahr; die
  Serie stand deshalb fast das ganze Jahr auf 0.
* **Lücken.** Jahre ohne Dividende fehlten in der Reihe, die Jahre davor und
  danach galten als benachbart.

Die Jahre sind relativ zum heutigen gesetzt (`J`), weil die Funktion das
laufende Jahr selbst bestimmt.
"""

from types import SimpleNamespace

import pandas as pd
import pytest

from services import fundamental
from services.fundamental import calc_dividend_analysis

J = pd.Timestamp.now().year


def _zahlungen(je_jahr: dict[int, list[float]]) -> pd.Series:
    """Dividendenreihe wie von yfinance: eine Zeile je Zahlung, mit Zeitzone."""
    tage, betraege = [], []
    for jahr, zahlungen in je_jahr.items():
        for quartal, betrag in enumerate(zahlungen):
            tage.append(pd.Timestamp(year=jahr, month=1 + 3 * quartal, day=1,
                                     tz="America/New_York"))
            betraege.append(betrag)
    return pd.Series(betraege, index=pd.DatetimeIndex(tage), dtype=float)


@pytest.fixture
def yahoo(monkeypatch):
    """Ersetzt den einen Netzaufruf der Funktion."""
    def _setzen(dividends: pd.Series, **info):
        monkeypatch.setattr(fundamental.yf, "Ticker", lambda ticker: SimpleNamespace(
            dividends=dividends, info=info))
    return _setzen


# Jahressummen 1,60 … 2,04 über sieben volle Jahre, je vier Zahlungen.
_STETIG = {J - 7 + i: [summe / 4] * 4
           for i, summe in enumerate([1.60, 1.64, 1.68, 1.76, 1.84, 1.94, 2.04])}


# ---------------------------------------------------------------------------
# Einheiten
# ---------------------------------------------------------------------------

def test_rendite_ist_schon_prozent(yahoo):
    """Apple: 0.31 heißt 0,31 % — nicht 31 %."""
    yahoo(_zahlungen(_STETIG), dividendYield=0.31, payoutRatio=0.118)
    div = calc_dividend_analysis("AAPL")
    assert div["current_yield"] == 0.31
    assert div["payout_ratio"] == 11.8


def test_ausschuettung_ueber_hundert_prozent(yahoo):
    """Realty Income: 2.2226 heißt 222,3 % — weit über der 85-%-Warnschwelle."""
    yahoo(_zahlungen(_STETIG), dividendYield=5.5, payoutRatio=2.2226)
    assert calc_dividend_analysis("O")["payout_ratio"] == 222.3


def test_ohne_dividende_gleiche_einheiten(yahoo):
    """Auch der Zweig ohne Historie rechnet die Quote in Prozent um."""
    yahoo(pd.Series(dtype=float), dividendYield=0.0, payoutRatio=0.25)
    div = calc_dividend_analysis("AMZN")
    assert div["has_dividends"] is False
    assert div["payout_ratio"] == 25.0
    assert div["streak"] == 0


# ---------------------------------------------------------------------------
# Serie und Wachstum
# ---------------------------------------------------------------------------

def test_laufendes_jahr_bricht_die_serie_nicht(yahoo):
    """Coca-Cola im Februar: erst eine von vier Zahlungen des Jahres.

    Sieben volle Jahre ohne Kürzung ergeben eine Serie von 7 und ein
    Wachstum von 4,1 % p. a. (2,04 / 1,60 über sechs Schritte). Mit dem
    angebrochenen Jahr gerechnet wären es 0 und −14,6 %.
    """
    yahoo(_zahlungen({**_STETIG, J: [0.53]}), dividendYield=2.2, payoutRatio=0.62)
    div = calc_dividend_analysis("KO")
    assert div["streak"] == 7
    assert div["growth_rate"] == 4.1


def test_jahre_ohne_dividende_beenden_die_serie(yahoo):
    """Apple: Dividende ausgesetzt, Jahre später wieder aufgenommen.

    Die Serie zählt nur die Jahre seit der Wiederaufnahme (5), nicht die
    davor, als lägen sie direkt nebeneinander (8).
    """
    yahoo(_zahlungen({
        J - 12: [1.0], J - 11: [1.1], J - 10: [1.2],
        # J-9 … J-6: keine Zahlung
        J - 5: [1.5], J - 4: [2.0], J - 3: [2.1], J - 2: [2.2], J - 1: [2.3],
    }), dividendYield=0.5, payoutRatio=0.15)
    assert calc_dividend_analysis("AAPL")["streak"] == 5


def test_kuerzung_im_letzten_vollen_jahr(yahoo):
    """Eine Kürzung setzt die Serie auf 0, gleich wie lang sie vorher war."""
    yahoo(_zahlungen({**_STETIG, J - 1: [0.25] * 4}),
          dividendYield=1.0, payoutRatio=0.5)
    assert calc_dividend_analysis("T")["streak"] == 0


def test_erste_dividende_im_laufenden_jahr(yahoo):
    """Noch kein volles Jahr: keine Serie, kein Wachstum — aber Dividendenzahler."""
    yahoo(_zahlungen({J: [0.2]}), dividendYield=0.4, payoutRatio=0.1)
    div = calc_dividend_analysis("META")
    assert div["has_dividends"] is True
    assert div["streak"] == 0
    assert div["growth_rate"] is None
