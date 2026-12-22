"""
snapshot_engine/auswertung — Auswertung der Signal-Qualität.

Alle Kennzahlen werden ausschließlich aus der Datenbank berechnet (keine
Kursabrufe). Öffentliche API:

    kennzahlen_berechnen()    — Kernkennzahlen je Horizont und Richtungssignal
    bestand_ermitteln()       — Datenbestand (LIVE vs. HISTORISCH, offen/fertig)
    indikator_leaderboard()   — Bewertung je Einzelindikator
    kategorie_leaderboard()   — Bewertung je Score-Kategorie
    kalibrierung_berechnen()  — Ergebnis je Confidence-Bereich
    kalibrierung_bewerten()   — Kurzfazit zur Aussagekraft der Confidence
    kelly_parameter()         — Trefferquote/CRV für die Positionsgrößen-Rechnung
    grenze_festlegen()        — Train/Holdout-Grenze einmalig festlegen
    split_status()            — Belegung der drei Mengen (Anzeige/Diagnose)
    schwelle_suchen()         — Oszillator-Schwelle auf dem Trainingsteil bestimmen

Sechs Grundsätze gelten überall:
  1. LIVE und HISTORISCH werden nie vermischt (unterschiedliche Datenbasis).
  2. Unterhalb der Mindest-Stichprobe wird keine Quote ausgewiesen — geprüft
     gegen die EFFEKTIVE Stichprobe, nicht gegen die rohe Zeilenzahl.
  3. Neben der Trefferquote steht immer eine risikoadjustierte Kennzahl.
  4. Neben jeder Trefferquote steht ihre Basisrate: ohne Bezugspunkt ist eine
     Quote nicht interpretierbar, weil sie überwiegend die Marktrichtung misst.
  5. Ertragskennzahlen sind richtungsbewusst — bei VERKAUF ist ein fallender
     Kurs ein Gewinn.
  6. Eine Zahl, die eine Änderung rechtfertigen soll, gehört auf den Holdout
     (`teil=HOLDOUT`, siehe holdout.py). Ohne Trennung gerechnete Zahlen sind
     in-sample und belegen nur die Konsistenz der Umsetzung.
"""

from snapshot_engine.auswertung.basis import (
    MIN_STICHPROBE, STATUS_OK, STATUS_ZU_WENIG_DATEN,
    anteil_steigend, basis_trefferquote, effektive_stichprobe,
    fehlerspanne_pp, kennzahlen_aus_returns, mit_basis, vorsprung_signifikant,
)
from snapshot_engine.auswertung.kennzahlen import (
    auf_version_begrenzen, bestand_ermitteln, kennzahlen_berechnen,
    vermischung_pruefen, versionen_ermitteln,
)
from snapshot_engine.auswertung.indikator_stats import (
    indikator_leaderboard, kategorie_leaderboard,
)
from snapshot_engine.auswertung.kalibrierung import (
    kalibrierung_berechnen, kalibrierung_bewerten,
)
from snapshot_engine.auswertung.risk_adjusted import kelly_parameter
from snapshot_engine.auswertung.gate import gate_wirkung
from snapshot_engine.auswertung.holdout import (
    EMBARGO, HOLDOUT, TRAIN, grenze_festlegen, grenze_lesen,
    holdout_zugriffe, split_filter, split_status, split_zuordnen,
)
from snapshot_engine.auswertung.schwellensuche import schwelle_suchen

__all__ = [
    "EMBARGO",
    "HOLDOUT",
    "MIN_STICHPROBE",
    "STATUS_OK",
    "STATUS_ZU_WENIG_DATEN",
    "TRAIN",
    "anteil_steigend",
    "auf_version_begrenzen",
    "basis_trefferquote",
    "bestand_ermitteln",
    "effektive_stichprobe",
    "fehlerspanne_pp",
    "gate_wirkung",
    "grenze_festlegen",
    "grenze_lesen",
    "holdout_zugriffe",
    "mit_basis",
    "vermischung_pruefen",
    "versionen_ermitteln",
    "vorsprung_signifikant",
    "indikator_leaderboard",
    "kalibrierung_berechnen",
    "kalibrierung_bewerten",
    "kategorie_leaderboard",
    "kelly_parameter",
    "kennzahlen_aus_returns",
    "kennzahlen_berechnen",
    "schwelle_suchen",
    "split_filter",
    "split_status",
    "split_zuordnen",
]
