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
  prefilled form instead of failing; the saved list refreshes after a
  successful login.
- `test_account_state.py` added, run by CI next to `test_executor.py`.
- Touched `front.py` JS only; the phone-shell markup is unchanged.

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

## CXM accounts (2026-11-09, Freebuff)

- Both CXM accounts authorize on `CXMDirect-Live` (journal proof for 796780
  and 796782), but the SpotDump EA never initialises on that server, so no
  `trades.csv`/`spots.csv` appears and the panel sees no balances.
- Cause is not our code: `bases/CXMDirect-Live/ticks` stays EMPTY and
  `bases/CXMDirect-Live/history` only has two stale (26 Oct) `.hcc` files,
  while `bases/HFMarketsKE-Demo2/ticks` has 100+ live files. MT5 never
  delivers bars/ticks for that server in this Wine install, so the chart
  sits in MT5's "no data" state and `OnInit` is never called (journal logs
  `expert SpotDump (...) loaded successfully`, no Experts-log init line).
- `account_engine.py` now treats "journal says authorized, EA header still
  lagging" as success-with-sync-pending instead of failing and rolling the
  session back, so a slow CXM authorization can no longer leave the
  terminal on an account the app does not expect. Its status slots also fall
  back to the journal when no EA header exists, so an EA-less terminal reads
  `login=<account> verified syncing no_ea` instead of looking logged out.
- `bridge.py`: the boot verify and the feed-heal both accept that journal
  proof, so a terminal on a no-data server is never rebooted in a loop (it
  only costs ALGO OFF for 40-90 s per attempt).
- Both terminals currently run the CXM accounts: T1 796780, T2 796782
  (session.json). HFM 57525387/57525389 are only in `known_accounts.json` -
  switch back with the account panel once a demo slot is needed.

## Tunnel resets = "offline" (2026-11-30, Freebuff)

- Symptom: the panel/chart claimed OFFLINE while local `/health` was clean.
- Cause: the public ngrok path (US edge, ~380 ms) resets new TLS
  connections. 12 fresh curls: 8 x 200, 4 x connection reset; the same 12
  on one keep-alive connection or spaced 3 s apart: 12/12. A Cloudflare
  quick tunnel from this host measured 12/12 at 1.5 s. No app fault.
- `front.py` (opencode's file, additive hunk): polls now retry once on a
  transport failure (never on an HTTP error the app sent), and a recovered
  chart clears the previously sticky CHART OFFLINE pill. No existing poll,
  chart-paint or mobile-dock code changed.
- Still open: four duplicate USDCAD.Z news plans exist in
  `news_plans.json` for the 09:30 UTC event (ids d4e01991, 9b616fc2,
  7e7e28c8, cb0732a4), created minutes apart while the UI was lagging -
  left on disk for the owner to cancel or consolidate.

## Token gate + cloudflared default (2026-11-30, Freebuff)

- `MT5_API_TOKEN` now lives in `keys.txt` (gitignored, mode 600).
  `app.py`, `ci_smoke.py` and `tunnel.sh` all read it (the environment
  still wins), so a hand-started `app.py` and the launcher cannot disagree
  about whether the gate is on - that mismatch made `tunnel.sh` refuse to
  start ("app.py is not enforcing MT5_API_TOKEN").
- `ci_smoke.py`: the factory-map gzip check used a bare `urlopen`, so it
  401'd once the gate was on; it now sends `X-API-Token` like `fetch()`.
- `tunnel.sh` (opencode's file, additive edits): `./tunnel.sh` with no
  argument prefers cloudflared (ngrok still works via
  `./tunnel.sh ngrok`), streams `[tunnel]` + last 40 lines of `[app]` while
  it runs instead of sitting on a silent `wait`, reuses a cloudflared that
  is already running (Ctrl-C then stops watching, not the tunnel), and
  keeps `stop`/`status` behaviour.
- Auth surface: `/health` stays public; every page/API needs `?token=`
  once (sets an HttpOnly cookie) or `X-API-Token`. A GET page without the
  cookie is 302'd to the token URL by `authenticate()`, so a browser never
  sees the "Unauthorized" text - only a tokenless `/api/*` call gets 401.
  curl example:
  `curl -H "X-API-Token: $(sed -n 's/^MT5_API_TOKEN=//p' keys.txt | head -1)" ...`
- `bridge.py` never calls the web API (file-based), `run.sh` only probes
  `/health`, so the gate breaks neither.

## Wrong-side pending orders + token-url loop (2026-12-01, Freebuff)

- Symptom: 10 SELL LIMITs "at 3654" instantly became trades. The EA log and
  `exec_audit.log` show every leg went out as `SELLLIMIT XAUUSDc 0.01
  3645.16000000` - the live bid, not the typed level.
- Cause 1 (panel): `openOrderModal` fired THREE concurrent `/api/spots`
  requests and each reply wrote the level boxes. Over the tunnel (~1.2 s per
  reply) a late one reset 3654 back to the bid. It now prefills once and
  never after the operator has touched either box; the symbol list also
  comes from that account's spreads (it was hardcoded to account 1).
- Cause 2 (no server check): `/api/order` sent whatever level arrived.
  `pending_level_error()` now refuses a level on the market side of the
  live quote (floored at the broker's stops/freeze points) - "SELL LIMIT
  3645.16 must sit ABOVE the bid 3645.16 - at or below it the market fills
  it instantly". Digits now come from the quote STRING: float 1.0915 lost
  its trailing zero and moved a 5-digit pair a whole pip.
- Cause 3 (EA): the boundary check used `<`/`>`, so a level exactly on the
  quote passed - and MT5 fills a sell limit at the bid. `SpotDump.mq5` now
  refuses equality on all four pending types. Terminals need the rebuilt
  EA for that half; the Python guards already refuse it.
- `ci_smoke.py`: additive `pending_level_guard()` and `auth_redirect()`.
- Tunnel: commit 26bac7b dropped the token redirect but kept the no-token
  branch, which redirected to the same URL WITHOUT a token - an endless
  302 loop (ERR_TOO_MANY_REDIRECTS). `/health` stayed 200, so it read as a
  network fault. `authenticate()` now sets the cookie and redirects to the
  clean path once, never re-redirects a request that already carries a
  token, and `/api/*` still 401s.
- `tunnel.sh`: the tunnel is DETACHED (setsid) - it prints the link and
  returns to the prompt, with NO continuous log. The meter is opt-in
  (`TUNNEL_METER=1` or `./tunnel.sh latency`) and the tunnel stays up after
  the script exits (`./tunnel.sh stop` to end it). If cloudflared's QUIC
  precheck fails it restarts once over `--protocol http2` - the QUIC path
  here published a URL that answered Cloudflare 1033.
- Stop-order news module: verified end to end (arms at its own
  `stop_lead_s`, 2 pairs -> 2 BUY STOP + 2 SELL STOP at 0.02 with SL/TP on
  the same OrderSend, closer deletes the pendings at T+lag). No change.
- `app.py` was restarted (no `MT5_MACHINE_KEY`, same as the bridge) so the
  fixes are live; `ci_smoke.py` passes and `session.json` was unchanged.

## Both

- Check `git status` / `git diff` before staging or committing; only stage
  files you actually changed.
- If you need to change a file the other agent owns, add a note here first.

## API speed + tunnel launch (2026-11-07)

- opencode owns this change set: optional `MT5_API_TOKEN` auth gate in
  `app.py`, waitress thread/connection tuning in `config.py` + `app.py`,
  in-flight poll guards and poll timeouts in `front.py`, and a new
  `tunnel.sh` launcher for ngrok/cloudflared.
- The `app.py` hunks are additive (auth middleware, health redaction,
  waitress options); gzip, rate-limit and all route bodies are untouched.
  Freebuff's gzip/UI work stays as-is.
- `ci_smoke.py` needed one additive line for the same reason: its HTTP
  helper now sends `X-API-Token` when `MT5_API_TOKEN` is exported, so a
  token-gated shell can still run the page/API smoke checks.
git token: never commit it - keep it in a gitignored file (keys.txt) or $GIT_TOKEN.

## Scheduled-trade lot/time audit (2026-11-10, Freebuff)

- `marketexe.py`: a broker margin rate was cached by (account, symbol, side)
  only. After a terminal switch (T1 went KES demo 57525387 -> live USC
  55059996 at 09:57) the previous rate was applied to the new account's free
  margin, and the CPI plan previewed **40.81 lots per position** (204 lots
  total) instead of 0.14 x 5. The cache key now includes the login, and a
  MARGIN ack whose currency differs from the account's is refused - with no
  leverage-formula fallback, which would repeat the same 100x error. The
  prewarm cache also rejects funds from a login that no longer matches.
- `bridge.py`: the reconnect branch required `b != "live"` AND `b == "live"`
  (dead code). Kept "never yank a live feed" and dropped the contradictory
  line, so a wrong-account terminal with a live feed is left alone and a dead
  one still follows the session.
- `front.py` (opencode's uncommitted hunk, kept): news plan rows print local
  time with the UTC value in the tooltip, matching the page's "times are YOUR
  clock" header. The rows were printing UTC next to a local "next fire"
  column - that is why the CPI plan read 13:29 instead of 16:29 EAT.
- `ci_smoke.py`: additive `margin_currency_guard()`.
- Current state: T1 = 55059996 HFMarketsKE-Live2 (USC, 726.72), T2 =
  57525389 HFMarketsKE-Demo2 (USD, 99571.81). The CPI plan is armed on
  account 1, which is the LIVE account: full margin there is 5 x 0.14 =
  0.7 lots. If it was meant for the KES demo 57525387, switch the slot back.

## Sizing follow-up: the symbol must match the account (2026-11-10, Freebuff)

- Terminal 1 was moved to the KES demo 57525387 @ HFMarketsKE-Demo2 at
  15:17 (a "no live execution" request) and then logged back into the cent
  account 55059996 @ HFMarketsKE-Live2 at 15:28:36. Plans follow the SLOT,
  so the CPI plan is back on the cent account.
- The plan must carry the symbol the CURRENT account quotes: XAUUSDc on the
  cent account, XAUUSD on the KES demo. It is now #41a6574c XAUUSDc (same
  release, T-10 s / T+15 s, full margin); the XAUUSD version (#6a42cee7)
  was cancelled.
- `app.py`: `/api/news/plan` and the legacy full-margin route now refuse a
  symbol missing from the account's own terminal catalogue, so a plan can
  no longer be armed on the other account's symbol and silently fire
  "unknown symbol" at the release.
- `marketexe.py`: the leverage formula's contract-size fallback is a
  notional in the SYMBOL's margin currency, so on a KES balance it sized
  212 lots of gold instead of 0.8. It is now refused unless the broker's
  own tick economics (quoted in account currency) are present.
- Demo sizing: broker OrderCalcMargin ~264,940 KES/lot -> 5 x 0.16 = 0.81.
- Latency drill (1 x 0.01 lot, XAUUSD, T-10 s / T+15 s): entry filled
  423 ms after its deadline (broker OrderSend; our bookkeeping is 0.55 ms
  and the EA round trip 1.2 ms), closer command written 0 ms late and flat
  259 ms later.

## Simultaneous close on both terminals (2026-11-14, Freebuff)

- `executor.SendCommand.dispatch()` writes an EA command and returns without
  waiting for the ack; the EA drains every `exec_in.*.txt` in one pass, so the
  command is flighted when the file lands.
- `close.close_all_now()` dispatches CLOSEALL to every terminal in the same
  tick (one thread each, no ack wait); `/api/close-all` now answers on
  dispatch, with the existing per-account `_close_verify_worker` proving the
  book flat off the request path.  Before this, the red CLOSE bar returned on
  the ack, so the slowest broker reply decided when the request came back and
  the two books visibly closed in turn.
## Take-profit button (2026-11-26, Freebuff)

- New green **TP** button beside STOP in each account header opens the
  take-profit mirror of the STOP section: one target per pair (exact price
  or pips from the closing price) written onto every open position in one
  `TPPOS` batch, stops untouched.
- Additive only: `takeprofit.py` (new), `SpotDump.mq5` TPPOS handler +
  version 1.83, `/api/tps` and the `takeprofit` import in `app.py`, the
  `.btn.tp` style + TP modal JS + header button in `front.py`, and a
  `takeprofit_defaults()` check in `ci_smoke.py`.  No existing STOP, news
  or mobile-dock hunk was edited.  Terminals need a recompiled EA (v1.83)
  before the button's real send can succeed; the endpoint reports
  "terminal EA predates TPPOS" until then.
- `keys.txt` is gitignored now and the git-token line in this file was
  replaced with a pointer (never commit it).  That token is still in commit
  `b8269cf` history - rotate it.

## Magic-0 order invariant (2026-11-30, Freebuff)

- On 2026-11-30 the demo 57525387 was being traded in sub-second 0.01/0.10
  XAUUSD bursts (tickets 144619760/61/64/66/67 then 144620158..190, all
  `magic=0`, empty comment). They were NOT placed by this stack: every
  Python caller passes an explicit bridge magic and `exec_audit.log` has no
  OPEN at those times. The account's last authorizations came from
  102.208.44.34 (Konnect Data, Nakuru) while this machine is on
  154.159.237.92 (Airtel, Nakuru) - a different client, logged in with the
  master password.
- The reason that could not be proven from the journal alone: OPEN is sent
  with `OrderSendAsync`, and MT5 does **not** write async requests to the
  terminal journal. A controlled test (T2, 0.01 XAUUSD) produced a fill and
  an `exec_out.csv` line but zero journal entries. A missing request line is
  therefore NOT evidence, and the old "no request line = foreign" note in
  this file is superseded.
- `SpotDump.mq5` v1.84: OPEN and PENDING now refuse `magic <= 0` with
  `refused OPEN: magic 0 is not a bridge magic` (OPEN had no guard at all),
  and every executed command is `Print`ed as `EXEC_IN <id> <line>` into
  `MQL5/logs/YYYYMMDD.log` (flushed periodically, survives the EA deleting
  each `exec_in.*.txt`).
- `executor.py`: `_check_magic()` runs in `_write_cmd`, the single funnel for
  `send`/`send_batch`, and raises on OPEN/PENDING with a blank or 0 magic
  before anything is written. Covers manual, news, scheduler, stop and
  market paths.
- `test_executor.py`: `OrderMagicTest` (4 cases) and `ci_smoke.py`:
  `order_magic_guard()` assert both the Python refusal and the EA source
  string, so a future EA rebuild cannot silently lose the guard.
- Cannot evict the other session from code. Change the 57525387 master
  password (or kill sessions) in the HFM cabinet; the panel keeps listing
  foreign tickets under `system.foreign_positions` until then.

## TP/STOP on resting orders (2026-11-26, Freebuff)

- STOP and TP now also cover the account's resting stop/limit orders
  (`orders.csv`), not just open positions: each order takes the same per-pair
  level, resolved against its own ORDER price, and is sent as the EA's
  existing `MODIFY` (`sl=0` or `tp=0` keeps that side untouched).  No EA
  change - `MODIFY` has shipped since v1.78.
- Additive edits to `front.py` (opencode's file): `stopGroups()` merges
  `pendings` into the per-pair groups, plus count/chips/labels/tooltips in
  the STOP and TP modals.  No mobile-dock, chart or STOP/TP send logic was
  rewritten; the existing position path is unchanged.
- `stopsl.py` / `takeprofit.py` add a `kind` field (`position` / `pending`)
  to plan rows and `pending_orders` to the response; `ci_smoke.py` fixtures
  gained a resting BUY LIMIT + SELL STOP case in both checks.

## News stop-order lot (2026-11-30, Freebuff)

- `front.py` (opencode's file): the STOP ORDER card has its own **LOT EACH**
  field (`#newsStopLot`, default = the market lot, 0.01..100).  It feeds
  `plan.lot`, which `stopexe.place_stopexe_news` writes on every BUY STOP and
  SELL STOP, so 2 pairs at 0.02 puts 4 x 0.02 on the broker.  The shared lot
  row is now "Lot per position" and is hidden in stop mode, so two competing
  sizes can never disagree; the stop chips, plan row and TRADE STOPS tooltip
  print the lot.  No mobile-dock, chart or STOP/TP send logic was touched.
- Same card: the WINDOW chip and the tooltip used the market lead (T-5 s) even
  though a straddle arms at `stop_lead_s`; both follow the stop lead now.
- `news.py` docstring says `lot` is per resting stop; `ci_smoke.news_timing()`
  asserts it (0.02 on 2 pairs) and refuses 0/-0.01/101, and the `/panel`
  needles include `newsStopLot`.
- Operational trap found while testing: `bridge.py` runs WITHOUT
  `MT5_MACHINE_KEY`, so starting `app.py` WITH the key from `.env` makes each
  process write a session the other cannot decrypt (panel reads `?` and a 0
  balance).  Start `app.py` with the same key presence as the bridge (or via
  `run.sh`, which starts both), otherwise re-run `account_engine.py --adopt`
  for both slots afterwards.

## News STOP ORDER mode (2026-11-30, Freebuff)

- New third size mode in the NEWS panel, between FIXED POSITIONS and FULL
  MARGIN: STOP ORDER arms N buy stops + N sell stops together at the plan's
  entry time, with a per-plan pip gap between the two levels and optional
  TP pips on both legs (SL stays the desk's 0.5-pip / broker-floored level).
- `broker_prober.py` now keeps a rolling per-terminal/symbol spread history
  and exposes `spread_snapshot()` / `spread_guard()`; the guard widens a
  stop gap that would sit inside the live spread + broker minimum instead
  of refusing it.  New `GET /api/news/spread` serves it to the panel.
- `stopexe.py` adds `stopexe_gap_levels()` and `place_stopexe_news()`: both
  legs go in one `send_batch` of PENDING commands, each carrying SL and TP
  on the same OrderSend (no EA change; PENDING has had SL/TP since v1.78).
- `news.py` accepts `mode="stop_order"` and its closer now verifies the
  pending book too (so resting stops are deleted, not just positions).
- Edits to `app.py` / `front.py` are additive hunks in the news endpoint and
  news modal; no existing fixed/full-margin path was rewritten.

## Foreign-position guard + command audit (2026-11-30, Freebuff)

- Account 1 (demo 57525387) was being scalped with 5 x 0.1-lot XAUUSD
  bursts.  Those positions carry `magic=0` and an empty comment: every order
  this app sends is stamped 777001/777002 (manual / pending), 777003
  (stopexe), 777004 (marketexe) or 777000+slot (scheduler), always with a
  comment.  The terminal journal also showed `previous successful
  authorization performed from 102.208.44.34`, and at 08:03:13 - while the
  whole stack was stopped - a sync found 11 positions already open.  So the
  book is another terminal/EA/phone session on the same login, not this app.
- `monitor.py`: `OUR_MAGICS`, `is_foreign_position()`, `foreign_positions()`.
- `app.py` `/api/panel`: per-account `foreign_positions` plus
  `system.foreign_positions` counts (additive).
- `metrics.py`: logs one WARNING per foreign ticket ("not placed by this app").
- `executor.py`: `exec_audit.log` (gitignored via `*.log`) records every
  command handed to a terminal - time, slot, id, caller, full command - since
  the EA deletes each `exec_in.*.txt` and `exec_out.csv` is not durable.
- Killing this app cannot stop that other session; the login itself has to be
  changed/killed at the broker, then re-saved here.

## Stop-order arming time (2026-11-30, Freebuff)

- A STOP ORDER news plan armed `open_lead_s` seconds before the release -
  the market entry's lead, default 5 s.  That is why the bracket appeared
  "some seconds early": the straddle had no offset of its own.
- `news.py`: `stop_lead_s` (0..600 s, default 5 s) is now per plan and
  independent of `open_lead_s`; `_arm_lead()` decides when the entry thread
  wakes, `open_ms` is derived from it, and the "release already over" guard
  uses it.  A plan saved before the split falls back to its own
  `open_lead_s`, so old plans keep the timing they were created with.
- `app.py`: `/api/news/plan` accepts `stop_before_s` / `stop_lead_s`
  (`_stop_lead`), passes it to `news.plan_event`, and the arm message says
  "stops set at T-x s".
- `front.py`: the STOP ORDER card has a **SET (s BEFORE)** field (2x2 grid
  now), it is sent as `stop_before_s`, the market "Open before release"
  field is hidden in that mode, and plan chips/clocks use `newsPlanLead()`
  so they show the offset the plan actually uses.
- `ci_smoke.py`: `news_timing()` asserts a stop plan's `stop_lead_s` drives
  `open_ms` / `_arm_lead` and that -1 s and 601 s are refused.

## Tunnel lag: adaptive polling (2026-11-30, Freebuff)

- Remote access is ngrok (`ngrok http 8000`, public
  `https://footer-ludicrous-italics.ngrok-free.dev`).  It routes this box
  through ngrok's US edge - `ngrok diagnose` reports `region: 'us',
  latency: 376.66 ms` - so every browser<->panel request is roughly 1.2 s
  even though the app answers in 3-240 ms locally.  Measured through the
  tunnel: `/api/panel` 9.6 s, `/panel` 17.5 s cold, 2.4 s warm; local
  `/panel` 0.003 s, `/api/panel` 0.24 s.
- Cause was NOT server speed: every page polled on a fixed timer (600 ms
  panel, 250 ms chart candles, 1 s dashboard, 2 s scheduled, 1.5 s chart
  book) that ignored how long the tunnel took, so each poll queued behind
  the last and the UI fell further behind.
- `front.py` (opencode's file; additive): `pollLoop(fn, base)` in
  COMMON_JS replaces those fixed `setInterval`s.  Each loop awaits its own
  request, then sleeps `max(base, 2 x duration)` capped at 15 s -
  byte-identical cadence on localhost/LAN, self-throttling on a slow
  forward.  `loadNewsPlans()` now returns its promise so it can be timed.
  `ci_smoke.py`'s node check covers the new helper on every page.
- This does not lower ngrok's floor: ngrok v3 has no region flag and auto
  picks `us` here.  A Cloudflare quick tunnel (Nairobi/Jo'burg edge) or a
  nearer paid endpoint is the only way to cut the ~1.2 s round trip.

## Tunnel: link first, live latency after (2026-11-30, Freebuff)

- `tunnel.sh` no longer streams the `[tunnel]`/`[app]` logs. It prints the
  link, then runs `tunnel_latency.py watch`: one line per probe with the
  round trip through Cloudflare, the same `/health` against the local app,
  and a rolling p50/p95 and state, so "tunnel slow" and "app slow" are
  distinguishable at a glance. The provider log stays in `data/tunnel/`;
  `TUNNEL_METER=0` starts quietly and `TUNNEL_PING_INTERVAL` sets the pace.
- New `tunnel_latency.py` (stdlib only). `./tunnel.sh latency` attaches the
  meter to a running tunnel; `./tunnel.sh improve` measures the live link,
  spins a throwaway quick tunnel with a candidate flag (IPv4/IPv6 edge, or
  `--candidates "..."`), measures it the same way, and writes the winner to
  `data/tunnel/cloudflared.flags` only when p50 drops >=10% and p95 does not
  regress. `start_cloudflare` appends that file on the next quick-tunnel
  start (new URL).
- A just-created quick tunnel is often missing from the local resolver
  (stale NXDOMAIN), so candidate probes connect to an edge anycast IP taken
  from the running cloudflared log with the tunnel hostname as SNI; the
  edge routes by Host header, so no DNS is needed.
- `meter()` backgrounds the Python meter and writes `data/tunnel/meter.pid`,
  so `./tunnel.sh stop` also stops a meter left behind.
- Measured here (edge mba01/mba03, quic): tunnel p50 600-1200 ms, local app
  `/health` 2-20 ms idle. `--edge-ip-version 4` was not faster in the
  sample, so no flag was saved; IPv6 to the edge never answered.
