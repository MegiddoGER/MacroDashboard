---
name: next-step
description: Pick up the next open step of the MacroDashboard work plan and carry it out. Use when the owner says "work on the next step", "next step", "continue with the plan", "nächster Schritt" or "mach weiter", including when they ask the recap agent for it.
---

# Next step

Runs in the main session. Do the work here, not in a subagent.

## 1. Find the step

1. Open the newest `PLAN-*.md` in the repository root and read "Next session: start here".
   The first numbered item that is not done is the next step. If it bundles several fixes,
   take the first open one only (for a release "A4, A7, …", that is A4).
2. Read that item's own section or table row: code location, how to verify, size. The IDs
   L/A/W/P refer to `AUDIT-2026-11-16.md`; read the matching finding there.
3. Check `git status` and `git log`: is it already done, or half done in the working tree?
4. Read the newest report in `data/recap/`. If it needs the owner for something that affects
   this step or is losing data, say so first.

If the owner names a step, take that one instead.

## 2. Do it

- Say in one line which step it is, then start. No second confirmation is needed.
- **Stop and ask** if the step is marked ⚑ DECISION and not decided, spends the holdout
  access, or deletes data. If only the owner can unblock it, name it and offer the next item
  that can be done.
- A changed calculation needs a test (`quant-testing`). Finish with `ship-check`.
- The app runs from the working tree, so an edit goes live with the next app start. Do not
  leave a step half-edited at the end of a session.

## 3. Close it

1. Mark the step done in the plan, with the date, and correct "Next session: start here" so
   the first item is again the next thing to do.
2. Report what changed, the test result, and the step that follows. Do not start that one.
3. Ask before committing and pushing to `main`. Leave `data/stock_listings.csv` out.
