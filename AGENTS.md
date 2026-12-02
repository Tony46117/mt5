# Agent coordination

Two coding agents are editing this working tree at the same time
(2026-10-28). Treat this file as the shared status board.

## Freebuff

- Owns the full-margin top-up work: `marketexe.py`, `ci_smoke.py`, and the
  matching wording/UI edits in `README.md`, `news.py`, `front.py` and the
  non-factory parts of `app.py`.
- Do not revert or `git checkout` files you did not change in this turn;
  another agent's uncommitted work may be in them.

## opencode

- Phone trading shell in `front.py` (2026-11-03): the panel now gets an
  account switch bar plus a fixed bottom SELL/BUY dock below 900 px, and
  the page viewport/gestures are locked so accidental zoom or
  pull-to-refresh cannot interrupt execution. Desktop markup is unchanged.
- Fixing the Factory calendar fallback in `factory.py` plus the
  `_factory_news_worker` hunk in `app.py`.
- The old offline fallback invented "High Impact Release" events for
  every currency when the live feed failed, which painted the globe
  everywhere and could arm real trades from fake news. It now returns no
  events and reports `OFFLINE: feed unavailable` when there is neither a
  live feed nor a cached calendar.
- Not touching `marketexe.py` or `ci_smoke.py`.

## Account state integrity (2026-12-02)

- `accounts.py` + `session.py`: both files are written by the web app,
  the bridge and the account engine (different processes).  The
  read-modify-write cycles now take a cross-process lock
  (`config.file_lock`) and re-read the newest file: no lost accounts, no
  stale slot reverting an in-flight switch.  `session.update_accounts()`
  changes only the slot the caller owns; writes are fsynced.
- `config.py`: added `file_lock()` and `server_for_access_point()` - the
  latter resolves MT5's echoed host:port back to the real trade-server
  name so an adopted account is not stored with an unreachable server.
- `account_engine.py` + `bridge.py`: logins persist the account identity
  before touching a terminal (a failed switch no longer looks like the
  account was erased) and write only their own session slot.
- `front.py`: saved-account login with no stored password opens the
  prefilled form instead of failing; the engine status poll no longer
  stays at 600 ms forever after the first completed operation.
- `test_account_state.py` added, run by CI next to `test_executor.py`.
- Touched `front.py` JS only; Freebuff's uncommitted UI work is intact.

## Chart page + smoke test (2026-10-30)

- `front.py`: the `/charts` bundle was dead in the browser - a
  Python-escaped `\n` inside a JS string literal broke the entire script,
  so no candles drew and no indicator/drawing button was bound. Fixed,
  plus a half-bar offset in click->time mapping, an 8 s abort so one hung
  `/api/charts` request cannot freeze the 250 ms poll forever, no stale
  candles after a timeframe switch, and polling paused while the tab is
  hidden.
- `ci_smoke.py`: added `check_page_scripts()`, which runs `node --check`
  over every inline `<script>` on every page (skipped when node is
  absent). Markup-only checks let the dead chart script pass CI; this
  fails it instead. Freebuff owns this file - the change is additive and
  touches no existing check.

## Both

- Check `git status` / `git diff` before staging or committing; only stage
  files you actually changed.
- If you need to change a file the other agent owns, add a note here first.
