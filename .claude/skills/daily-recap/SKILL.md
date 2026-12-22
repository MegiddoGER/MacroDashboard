---
name: daily-recap
description: Daily health check of the signal engine's learning loop — did the 18:30 gating run, which LIVE days are missing, is the historical catch-up alive, are outcomes or queue entries stuck — plus the one safe repair and the report format. Use when running the daily-recap agent, or whenever someone asks whether the daily runs worked.
---

# Daily recap

The learning loop only grows while the app runs. This procedure finds out what was missed,
repairs what can be repaired **through the app's own code paths**, and says plainly what is
lost. It never writes snapshot rows itself.

## 1. Read the state

```
py .claude/skills/daily-recap/pruefen.py
```

Read-only (`mode=ro` on the DB, one GET against the app). Prints JSON; the fields below are
what it returns.

## 2. Interpret

| Field | Meaning | Healthy |
|---|---|---|
| `app_erreichbar` | App answers on `/static/css/tokens.css` | `true` — if `false`, stop after the report: nothing can be repaired |
| `gating_heute_faellig` | Past `laufzeit` (Berlin) and the `gating_letzter_lauf` marker is before today | `false` |
| `live_fehlende_tage` | Calendar days in the last 14 with zero LIVE snapshots | empty; LIVE runs every calendar day, weekends included. A single missed evening costs almost nothing: tickers still due are queued by the next run (checked 2026-12-18 for 11-29, 12-06, 12-09). Name it, but use `ACHTUNG` only for two or more days in a row. The count per day varies with the cadence; a low one (65 on 12-13) is not a fault |
| `queue_offen` / `queue_fehler_haeufigste` | Live queue entries not done | `AUSSTEHEND` drains every 3 min. `FEHLER` matters only if `max(eingereiht_am)` is recent — 116 rows from 2026-08-30 (NOT NULL on `kurs_bei_snapshot`) are a known old leftover |
| `quellen_ausgefallen` | External sources without a single row on the newest LIVE day with ≥ 20 snapshots (`tag`) | `fehlend` empty. Any entry is `ACHTUNG`: the feed is dead and every further LIVE day loses it for good. News and earnings were missing unnoticed from 2026-10-02 to 2026-12-22; for a `tag` up to 2026-12-22 those two are known and fixed |
| `outcomes_geparkt` | Given up after 5 attempts | any value. It rises slowly whenever a company is taken over or delisted, because its prices end before the due date. Not a fault |
| `outcomes_geparkt_trotz_kurs` | Tickers with parked outcomes although the ticker was still captured after the due date | empty. Any entry means audit fix L1 does not hold — report it, do not reset it |
| `outcomes_ueberfaellig` | Unevaluated although the bar that scores them has closed (weekend due dates wait for Monday's close) | small (tens); hundreds that do not shrink while the app runs mean the drain job is not working |
| `aufholung_lebt` | Last backfill job FINISHED ≤ 9 days ago, or one is running | `true` |
| `historisch_letzter_stichtag` | Newest HISTORISCH snapshot | within ~10 days of today |
| `launcher_log` | Error lines from `data/launcher.log` | empty. `"Gating nachholen … was missed by"` means the catch-up job was dropped |

To see the trend for `outcomes_ueberfaellig`, read the previous reports in `data/recap/`.

## 3. Repair — exactly one thing is allowed

**If `app_erreichbar` and `gating_heute_faellig`:** the app's own same-day catch-up
(`scheduler.py`, scheduled 60 s after start) has had its chance and did not run. Trigger
today's run once:

```
curl -s -m 600 -X POST http://127.0.0.1:8501/signals/lauf/manuell
```

It runs gating, ten queue entries and the outcome drain synchronously (can take minutes);
the drain job finishes the rest. A doubled gating run is harmless — it only queues tickers
whose direction or cadence requires it (`nachholen_noetig` docstring). The manual run does
not set the marker, so `gating_heute_faellig` stays `true` afterwards; do not trigger twice.
Confirm instead that the response says `Lauf abgeschlossen` and how many tickers it queued.

## 4. Never

- **Never recreate a missed LIVE day.** A LIVE snapshot is worth something because it
  captured fundamentals, analyst data and news *as known that evening*; Yahoo serves only
  today's values for those. Rebuilt rows would be look-ahead in the one dataset that cannot
  be reproduced (CONTEXT §0c). Missed LIVE days are reported as missed, not rebuilt.
- **The price-based part of missed days is already recovered** by the weekly historical
  replay (`backfill_service.aufholung_pruefen`, run from the drain job): look-ahead-free,
  labelled HISTORISCH. Your job is to confirm it is alive (`aufholung_lebt`), not to run it.
- **Never restart a backfill.** If the last job is `ABGEBROCHEN`, someone cancelled it
  deliberately and `aufholung_pruefen` respects that; report it as needing the owner.
- **Never reset `versuche`, delete queue rows, or write to the DB** in any other way. Never
  run outside the app's HTTP surface while the app is up — two writers race on SQLite.
- Do not edit code or documents. Findings that need a fix go into the report.

## 5. Report

Write `data/recap/<YYYY-MM-DD>.md` (Berlin date; overwrite if it exists), in German, short:

```
# Tagesrecap <date> — OK | REPARIERT | ACHTUNG

| Prüfung | Stand | Bewertung |
|---|---|---|
| App erreichbar | … | … |
| Gating heute | … | … |
| LIVE-Tage (14 T.) | n von 14, fehlend: … | … |
| Historische Aufholung | Job #…, … | … |
| Datenquellen (<tag>) | fehlend: … | … |
| Outcomes geparkt | LIVE …, HIST …; trotz Kurs: … | … |
| Outcomes überfällig | … (Vortag: …) | … |
| Warteschlange | … | … |
| Launcher-Log | … | … |

**Ausgeführt:** none | the one manual run and its result
**Braucht den Besitzer:** none | each item, one line, with the reason
**Nächster Schritt im Plan:** one line
```

The next step is the first open item under "Next session: start here" in the newest
`PLAN-*.md` in the repository root. Only name it; it never makes the status `ACHTUNG`.

`OK` = nothing to do. `REPARIERT` = the manual run fired and succeeded. `ACHTUNG` = anything
under *Braucht den Besitzer*. Finish with a single line on stdout in the same form
(`Tagesrecap <date>: <STATUS> — <one-clause summary>`); the scheduled task appends it to
`data/recap/verlauf.log`.
