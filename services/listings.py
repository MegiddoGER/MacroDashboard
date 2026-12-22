"""
services/listings.py — Verzeichnis der gelisteten Titel als Historie.

Ersetzt `data/stock_listings.csv` als 24-Stunden-Zwischenspeicher (Entscheidung
D5 vom 2026-12-21). Die Datei kannte nur den heutigen Stand und änderte mit
jeder Auffrischung den Arbeitsbaum. Hier steht je Titel, seit wann und bis wann
er gesehen wurde; `gelistet_am` gibt das Verzeichnis eines Stichtags zurück.

**Grenze.** Die Historie beginnt mit der ersten Auffrischung. `erstmals_gesehen`
ist an diesem Tag ein Aufzeichnungsbeginn, kein Börsengang. Für die Zeit davor
bleibt `EmittentPunktInZeit` zuständig.

**Ein Quellenausfall ist kein Delisting.** Abgänge werden nur eingetragen, wenn
alle Quellen geantwortet haben und höchstens `MAX_ABGANG_ANTEIL` fehlt.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import Listing, get_setting, set_setting

logger = logging.getLogger(__name__)

_STAND_KEY = "listings_stand"        # ISO-Zeitpunkt der letzten Auffrischung
AUFFRISCHEN_NACH = timedelta(hours=24)

# An einem Tag verschwinden wenige Dutzend von rund 17.000 Titeln. Fehlen mehr
# als fünf Prozent, ist die Antwort unvollständig und nicht der Markt.
MAX_ABGANG_ANTEIL = 0.05


def ist_frisch(jetzt: Optional[datetime] = None) -> bool:
    roh = get_setting(_STAND_KEY)
    if not roh:
        return False
    return (jetzt or datetime.now()) - datetime.fromisoformat(roh) < AUFFRISCHEN_NACH


def stand_vermerken(jetzt: Optional[datetime] = None) -> None:
    set_setting(_STAND_KEY, (jetzt or datetime.now()).isoformat())


def historie_fortschreiben(db: Session, eintraege: dict[str, tuple[str, str]],
                           heute: date, vollstaendig: bool) -> dict:
    """Trägt nur die Änderungen gegenüber dem letzten Stand ein.

    Args:
        eintraege: {Kürzel: (Name, Börse)} der aktuellen Auffrischung
        vollstaendig: False, wenn eine Quelle ausfiel — dann keine Abgänge

    Returns:
        {"neu", "geaendert", "entfernt"}
    """
    offen = {z.ticker: z for z in db.query(Listing).filter(
        Listing.entfernt_am.is_(None))}
    statistik = {"neu": 0, "geaendert": 0, "entfernt": 0}

    for ticker, (name, boerse) in eintraege.items():
        zeile = offen.get(ticker)
        if zeile is None:
            # Auch ein wiedervergebenes Kürzel: die alte Zeile bleibt geschlossen.
            db.add(Listing(ticker=ticker, name=name, boerse=boerse,
                           erstmals_gesehen=heute))
            statistik["neu"] += 1
        elif (zeile.name, zeile.boerse) != (name, boerse):
            zeile.name, zeile.boerse = name, boerse
            statistik["geaendert"] += 1

    fehlend = [z for t, z in offen.items() if t not in eintraege]
    if fehlend and not vollstaendig:
        logger.warning("Listings: Quelle ausgefallen, %d mögliche Abgänge nicht "
                       "eingetragen.", len(fehlend))
    elif len(fehlend) > MAX_ABGANG_ANTEIL * len(offen):
        logger.error("Listings: %d von %d Titeln fehlen — unplausibel, keine "
                     "Abgänge eingetragen.", len(fehlend), len(offen))
    else:
        for zeile in fehlend:
            zeile.entfernt_am = heute
        statistik["entfernt"] = len(fehlend)

    db.commit()
    logger.info("Listings: %(neu)d neu, %(geaendert)d geändert, "
                "%(entfernt)d entfernt.", statistik)
    return statistik


def gelistet_am(db: Session, stichtag: Optional[date] = None) -> pd.DataFrame:
    """Verzeichnis eines Stichtags, ohne Angabe das aktuelle.

    Returns:
        DataFrame [Kürzel, Name, Börse], nach Kürzel sortiert. Leer für
        Stichtage vor der ersten Auffrischung.
    """
    query = db.query(Listing.ticker, Listing.name, Listing.boerse)
    if stichtag is None:
        query = query.filter(Listing.entfernt_am.is_(None))
    else:
        query = query.filter(
            Listing.erstmals_gesehen <= stichtag,
            or_(Listing.entfernt_am.is_(None), Listing.entfernt_am > stichtag))
    return pd.DataFrame(query.order_by(Listing.ticker).all(),
                        columns=["Kürzel", "Name", "Börse"])
