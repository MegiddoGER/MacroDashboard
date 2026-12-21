# SEC contact address (`SEC_USER_AGENT`)

_2026-12-18 · status: **done 2026-12-21**: option 1, a project address is set in `.env` (not recorded here)_

_Original note of 2026-12-18 below._

**Decision.** The owner's personal email is not used here. Do not put it into
`.env`, code, documents or requests. This file records the open item instead.

## What it is

The SEC asks automated clients to name a contact address in the `User-Agent`
header. The app sends `config.SEC_USER_AGENT` (from `.env`) with every SEC
request. It is currently the `example.com` placeholder from `.env.example`.

Used by `services/market_data.py`, `services/accruals.py`,
`services/insider.py` and `services/nettoemission.py`.

## What the placeholder means in practice

- **Nothing in the code stops.** The loaders print a warning and carry on. The
  net-issuance data of 2026-09-09 was loaded after `.env` was last changed
  (2026-08-24), so most likely with this same placeholder.
- **The risk is on the SEC's side:** it may refuse requests without a real
  contact (HTTP 403). That would affect all four modules above.

## Options, if this is picked up again

1. A separate mailbox or forwarding alias used only for this project. It meets
   the SEC's request and is not linked to the personal address.
2. Stay on the placeholder and accept the risk of a block.

To change it, edit the `SEC_USER_AGENT` line in `.env` (gitignored) and restart
the app. Never commit a real address: this repository is pushed to GitHub.

## What waits on this

Plan step 3.1, refreshing `nettoemission_kennzahlen` with
`py -m services.nettoemission`. The owner chooses option 1 or 2 first.
