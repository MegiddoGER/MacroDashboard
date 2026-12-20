# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **Read first, in this order:** the newest `PLAN-*.md` (live work plan, "Status" section);
> `AUDIT-2026-11-16.md` (finding IDs L/A/W/P); then `CONTEXT.md` — measured signal-engine
> findings not to be re-derived (Stand 2026-09-14, partly superseded, see its header) and its §0
> failure modes: working tree behind HEAD, `.gitignore` losing `*.db-wal`, deleted snapshot
> generation with backup, pushes go straight to `main`.

## What this is

A personal, professional-grade analysis terminal — Bloomberg as the bar for rigor, not a feature
clone. The goal is that the user does no calculations by hand and can rely on its figures and
recommendations; the snapshot engine is how that trust is earned, by measuring every
recommendation against realized, market-adjusted outcomes, day by day.

Stack: FastAPI + Jinja2 + HTMX frontend, SQLAlchemy/SQLite persistence, APScheduler background
jobs, Plotly charts, yfinance/pandas_datareader/SEC/Quiver for data. It covers portfolio tracking,
a technical+fundamental screener, single-stock deep analysis (SMC/liquidity, sector-adaptive quant
scoring), backtesting, automatic trade journaling (no journal page), sector heatmaps, and the
snapshot engine. See `Benutzerhandbuch.md` for the full end-user feature walkthrough (German).

Code comments and commit messages are largely in German; keep that convention when editing
existing modules unless the user asks otherwise.

## Commands

Run everything with the `py` launcher (Windows).

```
py -m uvicorn main:app --reload --port 8501    # dev server with reload
py launcher.py                                  # server + start dialog (desktop app / browser) + tray
py -m pytest -q                                  # 39 files, ~790 tests, a few seconds
py -m pytest tests/test_position_management.py -k test_long_target_reached   # single test
py backfill_cli.py                               # historical snapshot backfill, no server needed
```

Other root `*_cli.py` scripts are long-running research runs that write to the DB — read the
docstring first. In Windows PowerShell 5.1 read source files with `Get-Content -Encoding UTF8`.

**Git: work and push directly on `main` — never create a feature branch.** A branch once made
commits land off `main` unnoticed and misled the owner repeatedly (CONTEXT.md §0d).

There is no lint/format/typecheck config committed (no `pyproject.toml`, `mypy.ini`, or CI
workflow) despite a `.mypy_cache/` existing — type checking has historically been run ad hoc with
`py -m mypy <files>`, not as a repeatable step. Don't assume a `mypy` or `ruff` config exists;
check before relying on one.

## Architecture

### Layering

`routers/*.py` → `services/*.py` → `models/*.py` + `database.py`. Routers stay thin (parse
request, call a service, render a template or HTMX partial); business logic lives in `services/`.
Persistence goes through `database.py` (`get_session()`), which services import directly;
`models/` holds dataclasses, not a DB layer. Keep DB access out of routers in new code.

`main.py` wires the FastAPI app: DB init, Jinja2 templates (`app.state.templates`), one router
include per feature area, and a `lifespan` that also boots the snapshot engine's scheduler.

### Configuration (`config.py` + `.env`)

`config.py` is the single entry point for all environment configuration. Importing it loads
`.env` from the project root once via `python-dotenv` (`override=False`, so real OS env vars win
— that matters for server deployment). Any module needing a setting imports `config`, which makes
import order irrelevant. `.env` is gitignored; `.env.example` is the committed template and
documents *every* external API the project touches, including the keyless ones.

- Secrets: `config.get_api_token(key)` reads the DB `Setting` table first (the `/settings` UI),
  then falls back to `.env`. Used by `services/quiver.py` and `services/news.py` (Finnhub).
  DB-first means a token entered in the UI overrides `.env` without a restart.
- Plain values are module-level constants in `config.py`.

Add new external config here rather than reading `os.environ` ad hoc, and document it in
`.env.example`. Note `config.get_api_token()` imports `database` lazily — `database.py` imports
`config`, so a top-level import would be circular.

### Two different "models"

- `database.py` — the actual SQLAlchemy ORM layer: engine/session factory (`get_session()`),
  the app's tables, and a one-time JSON→SQLite migration in `init_db()`. Snapshot-engine
  tables live in `snapshot_engine/models.py` with their own `init_snapshot_db()`.
- `models/*.py` — plain dataclasses / domain types used by services (e.g. `models/watchlist.py`
  defines a `WatchlistItem` dataclass distinct from `database.py`'s ORM `WatchlistItem`). Don't
  confuse the two when tracing a bug — check which module a name was imported from.

SQLite runs in WAL mode with foreign keys on; `DATABASE_URL` in `.env` switches the engine.
**No Alembic:** `create_all()` never adds columns to existing tables — schema changes need a
hand-written migration (pattern: `_schema_migrieren` in `snapshot_engine/models.py`).

### Caching

`services/cache_core.py` holds all `TTLCache`s (TTLs hardcoded; `_market_ttl()` is unused).
`clear_all_caches()` is the force-refresh hook (`POST /api/cache/clear`). New external fetch →
add a `cached_*` wrapper there, never cache ad hoc in a service or router.

### Scoring and position analysis

- `services/scoring.py` — the signal score (`calc_full_score`, `calc_quick_score`,
  `calc_technical_score`) for analysis, screener, backtesting and the snapshot engine.
  **`SCORE_VERSION` is written into every signal snapshot (LIVE and HISTORICAL): bump it whenever
  the same prices would give a different cat_score** (rules in the comment above it). Otherwise
  measurement series mix. Position snapshots write `POSITION_SCORE_VERSION` into the same
  `score_version` field; migrated legacy rows carry `"1.0.0"`.
- Position management: `services/position_analysis.py` (`calc_position_analysis`,
  `generate_position_relevance`) combines `target_stop_validator`, `position_state_engine`,
  `position_metrics_engine`, `position_scoring`, `recommendation_engine`, `trailing_stop_engine`
  and `data_quality_engine`, all typed via `position_types.py`.

### Snapshot engine

`snapshot_engine/` is self-contained: own models, router (prefix `/signals`; `/snapshot` only
redirects), and two APScheduler jobs started from `main.py`'s lifespan (`scheduler.py`):
- **Gating** (cron, `SNAPSHOT_RUN_TIME`, default 18:30 Berlin) queues due tickers.
- **Drain** (every 3 min): `queue_abarbeiten` → `outcomes_nachtragen` → backfill step. The order
  is invariant: outcomes need existing snapshots.

**LIVE snapshots cannot be recreated.** A day the app is not running after the run time is lost
(catch-up only on the same day). `autostart_einrichten.ps1` and the daily-recap agent exist for
this. HISTORICAL rows can be replayed at any time.

### Frontend

Jinja2 pages/partials + HTMX + vanilla CSS, no build step. CSS load order in `base.html` matters.
Plotly figures are built server-side (`charts.py`, `fig_to_json`) and rendered via
`renderPlotly`. Recipe: skill `new-surface`.

## Known rough edges (see REVIEW.md for full detail)

- ~215 broad `except Exception`, one bare `except:` (`services/portfolio.py`). `logging` is the
  norm (skill `observability`); `print()` remains in `database.py`, `main.py`, `launcher.py` and
  the signal-family services (accruals, analyst_revisions, insider, nettoemission, pead).
  Swallowed exceptions are the usual cause of "missing data" reports.
- `services/quiver.py` has unverified field-mapping TODOs (Quiver API response fields never
  confirmed against real responses); without `QUIVER_API_TOKEN` it falls back to yfinance.
- `data/stock_listings.csv` is tracked but rewritten by `market_data.get_stock_listings()` once
  older than 24 h, which makes the tree dirty and shifts universe counts. Don't commit it
  incidentally.
