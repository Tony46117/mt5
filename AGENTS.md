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

- Fixing the Factory calendar fallback in `factory.py` plus the
  `_factory_news_worker` hunk in `app.py`.
- The old offline fallback invented "High Impact Release" events for
  every currency when the live feed failed, which painted the globe
  everywhere and could arm real trades from fake news. It now returns no
  events and reports `OFFLINE: feed unavailable` when there is neither a
  live feed nor a cached calendar.
- Not touching `marketexe.py` or `ci_smoke.py`.

## Both

- Check `git status` / `git diff` before staging or committing; only stage
  files you actually changed.
- If you need to change a file the other agent owns, add a note here first.
