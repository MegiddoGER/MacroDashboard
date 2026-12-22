"""
snapshot_engine/auswertung_adapter.py — Kompatibilitätsschicht.

Stellt die Funktionssignaturen der abgelösten services/signal_history.py
bereit, bedient sie aber aus der Signal-Qualitäts-Engine. Die Aufrufer
(services/cache_core.py, services/technical.py) arbeiten ohne DB-Session —
diese Schicht öffnet und schließt sie daher selbst.

Die Kennzahlen stammen jetzt aus einer einzigen Quelle: doppelte, voneinander
abweichende Trefferquoten an verschiedenen Stellen des Dashboards gibt es
damit nicht mehr.
"""

import logging

from database import get_session
from snapshot_engine.auswertung import (
    auf_version_begrenzen, kelly_parameter, versionen_ermitteln,
)
from snapshot_engine.auswertung.kennzahlen import vorsprung_im_training
from snapshot_engine.models import Datenmodus

logger = logging.getLogger(__name__)


def _haupt_version(session, datenmodus: str | None = None) -> None:
    """Rechnet nur auf der Score-Version mit dem größten Bestand."""
    versionen = versionen_ermitteln(session, datenmodus)
    auf_version_begrenzen(session, versionen[0][0] if versionen else None)


def calc_hit_rate(days: int = 90) -> dict:
    """Trefferquote mit Bezugspunkt: Vorsprung vor Basisrate und Markt.

    Nur der Trainingsteil der historischen Reihe, siehe `vorsprung_im_training`.

    `days` wird auf den nächstgelegenen verfügbaren Horizont abgebildet.
    """
    from snapshot_engine.models import HORIZONTE_TAGE

    horizont = min(HORIZONTE_TAGE, key=lambda h: abs(h - days))
    session = get_session()
    try:
        _haupt_version(session, Datenmodus.HISTORISCH)
        werte = vorsprung_im_training(session, horizont)
        return {
            "evaluated": werte.get("n_bewertbar", 0),
            "overall_hit_rate": werte.get("trefferquote"),
            "horizon_days": horizont,
            "effective_n": werte.get("n_effektiv", 0),
            "base_rate": werte.get("basis_trefferquote"),
            "lead_pp": werte.get("vorsprung_pp"),
            "lead_error_pp": werte.get("vorsprung_fehler_pp"),
            "market_lead_pp": werte.get("markt_vorsprung_pp"),
            "market_error_pp": werte.get("markt_fehler_pp"),
        }
    except Exception as e:
        logger.error("calc_hit_rate fehlgeschlagen: %s", e, exc_info=True)
        return {"evaluated": 0, "overall_hit_rate": None, "horizon_days": horizont}
    finally:
        session.close()


def kelly_kennzahlen() -> dict | None:
    """Trefferquote und Gewinn/Verlust-Verhältnis für die Positionsgrößen-Rechnung."""
    session = get_session()
    try:
        _haupt_version(session)
        return kelly_parameter(session)
    except Exception as e:
        logger.error("kelly_kennzahlen fehlgeschlagen: %s", e, exc_info=True)
        return None
    finally:
        session.close()
