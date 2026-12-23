# Score 3.0.0: Vorschlag (Plan 3.2)

_2026-12-23 · Entscheidungsvorlage, nichts davon ist eingebaut. Messung: `py score_umbau_cli.py`, nur TRAIN (133.455 Zeilen, 593 Titel, bis 2025-04-20). LIVE-Angaben: 141 Zeilen der Version 2.4.0, nur Merkmale, keine Ergebnisse._

## Kurzfassung

1. **Der Plan stimmt in einem Punkt nicht.** Volumen gehört nicht in den Trendblock. Der Abstand zum VWMA läuft mit RSI, Stochastik und %B (Rangkorrelation 0,91 bis 0,94), nicht mit der SMA 200 (0,46).
2. **Der Umbau macht den Score lesbar, nicht besser.** Keine Variante zeigt auf 7, 30 oder 90 Tagen einen gesicherten Vorsprung gegen den Index. Der heutige Score zeigt auch keinen.
3. **Empfehlung:** Substanz und Timing getrennt ausweisen, nicht addieren. Vorher als kleiner Schritt die Größen ohne Beleg aus dem Score nehmen (Version 2.6.0).

## Was gemessen wurde

### Zwei unabhängige Größen, nicht drei

| Aufbau | Einfluss Trend | Korrelation der Blöcke |
|---|---|---|
| Plan: SMA 200, Cross, POC, VWMA, OBV gegen RSI, Stochastik, %B | 22 % | −0,73 |
| SMA 200, Cross, POC gegen RSI, Stochastik, %B, VWMA; Rang | 51 % | −0,47 |
| wie oben, vorzeichentreu | 42 % | −0,38 |
| wie oben, vorzeichentreu, auf gleiche Streuung gebracht | 50 % | −0,38 |

Im Plan-Aufbau hebt sich der Trendblock zum Teil selbst auf: bei nominell 50 % bleiben 22 % Einfluss.

OBV liegt dazwischen (RSI 0,70, SMA 200 0,43) und bringt keine eigene Größe. Vorschlag: nur anzeigen.

### Das Perzentil gegen die eigene Historie kippt das Vorzeichen

Der Plan will jede Größe als Perzentil gegen die eigenen zwei Jahre. Dann gilt der Trend bei **28 %** der Titel über ihrer SMA 200 als negativ, nur weil sie früher noch weiter darüber lagen. Vorzeichentreu (Richtung aus dem Rohwert, Stärke aus dem Perzentil des Betrags) sind es 8 %. Das ist die verständlichere Lesart.

### Kein Vorsprung, auch kein belegter Schaden

Oberstes gegen unterstes Fünftel derselben Woche, Anteil der Titel über ihrem Index. Fehler über Zeitblöcke von der Länge des Horizonts gebündelt; ab |z| ≈ 2 wäre ein einzelner Wert auffällig, bei 15 Vergleichen erst ab etwa 2,9.

| | 7 Tage | 30 Tage | 90 Tage |
|---|---|---|---|
| Score heute (nur Technik) | +1,8 pp (z 1,4) | −0,4 (−0,2) | −1,6 (−0,7) |
| Trend, vorzeichentreu | +1,5 (0,9) | −0,7 (−0,4) | −2,7 (−1,0) |
| Trend, Rang | −0,4 (−0,3) | −2,3 (−1,4) | −3,9 (−1,6) |
| Überdehnung | +1,9 (1,4) | +1,3 (0,8) | +2,6 (1,7) |
| Trend und Überdehnung gemittelt | +2,5 (1,8) | −0,5 (−0,3) | −0,2 (−0,1) |

Nichts davon erreicht die Schwelle. Das Universum besteht aus heutigen Indexmitgliedern; abgestürzte Titel fehlen, das begünstigt schwache Trends.

### Die Timing-Zahl springt

Sie wechselt von Snapshot zu Snapshot in **44 %** der Fälle die Richtung (heutiger Score: 39 %). Als Kaufempfehlung taugt sie schon deshalb nicht.

### Substanz: heute ohne Beleg gemischt

| Größe | Befund | Vorschlag |
|---|---|---|
| Nettoemission | besteht den Holdout (CONTEXT §2t) | bleibt Abzug |
| Bilanzqualität | 43 minus, 48 null, 50 plus | zählt |
| DCF | 74 von 96 Titeln minus, Median −54 % | zählt erst als Rang im Vergleich zu anderen Titeln, bis dahin nur Anzeige |
| Dividende | 63 plus, 13 minus | zählt nicht; sie beschreibt den Firmentyp |
| Institutioneller Anteil | 110 von 141 plus, nie minus | nur Anzeige |
| Kongress | feuert bei 64 von 141 | nur Anzeige |
| Analysten | kein Vorsprung (CONTEXT §2f) | nur Anzeige |
| Sentiment, Euphorie-Falle | Verfahren ungeeignet (A8) | nur Anzeige |

Belegt ist allein die Nettoemission. Alles andere in der Substanz ist plausibel, aber ungemessen.

### Sentiment (A8)

1.859 LIVE-Zeilen mit Wert (03.09. bis 30.09., nur Merkmale): 88 % sind positiv, 81 % erreichen die Stufe „Stark Bullish“. Der Wert ist ein Dauerzustand. Gegen den eigenen Median des Titels wird er symmetrisch (24 % darüber, 27 % darunter, je 0,05 Abstand). Fünf oder mehr Werte haben aber erst 77 von 599 Titeln. Der Rohwert sollte deshalb weiter gespeichert werden, auch wenn er nicht zählt.

### Fehlende Kategorien

Punkt 4 des Plans (Gewichte umverteilen) ändert auf den 141 LIVE-Zeilen **nichts**. Seit 2.5.0 zählen fehlende Nachrichten absichtlich wie neutrale, damit ein Ausfall der Quelle das Gewicht nicht verschiebt. Mit dem Sentiment fällt diese Frage weg; umverteilt wird dann nur dessen Gewicht.

## Vorschlag

**Schritt 1, Version 2.6.0 (klein).** Institutioneller Anteil, Kongress, Analysten, Sentiment und Euphorie-Falle auf 0, das Gewicht des Sentiments auf die übrigen Kategorien verteilen. Dazu die gespeicherte Richtung der Quartalszahlen an die Schwelle des Scores angleichen (±5 % statt Vorzeichen, Audit §5). Auf den LIVE-Zeilen durchgerechnet (Euphorie-Falle nicht gesondert): KAUF 22 → 17 %, VERKAUF 10 → 19 %, andere Richtung bei 20 % der Titel.

**Schritt 2, Version 3.0.0.**
- **Timing** (0 bis 100): Trend = SMA 200, Cross, POC, vorzeichentreu; Überdehnung = RSI, Stochastik, %B, VWMA. Beide auf gleiche Streuung gebracht, je eine Stimme. Die Streuungen kommen fest aus TRAIN.
- **Substanz** (0 bis 100): Bilanzqualität, DCF als Rang, Abzug Nettoemission.
- **Die Empfehlung folgt der Substanz**, Timing steht als Beschreibung daneben.
- FVG zählt heute im Trend mit und wird reine Anzeige (hier nicht gemessen).

**Folge für die Signal-Engine:** HISTORISCH kann nur Timing nachrechnen, LIVE hätte beides. `confidence` braucht deshalb eine feste Bedeutung. Vorschlag: Timing und Substanz als zwei Felder speichern und getrennt auswerten. Die Kategorieschlüssel (`trend`, `oscillator`, `volume`, `fundamental`, `sentiment`) bleiben, weil `gate.py`, `neugewichtung.py` und die Vorlagen sie lesen. Der Umbau braucht eine Migration der Snapshot-Tabelle und beginnt eine neue Messreihe.

## Zu entscheiden

1. Schritt 1 (2.6.0) jetzt, oder alles zusammen in 3.0.0? _Empfehlung: Schritt 1 zuerst._
2. Trend vorzeichentreu statt reinem Perzentil? _Empfehlung: vorzeichentreu._
3. Folgt die Empfehlung nur der Substanz, oder zählt Timing mit? _Empfehlung: nur Substanz._
4. DCF als Rang im Vergleich, oder ganz heraus? _Empfehlung: Rang; bis dahin Anzeige._
5. Dividende und OBV nur noch anzeigen? _Empfehlung: ja._
