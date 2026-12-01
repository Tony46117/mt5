#!/usr/bin/env bash
# Public tunnel launcher for the MT5 web terminal.
#
#   ./tunnel.sh              # cloudflared: start it in the background,
#                            # print the public link once, and exit
#   ./tunnel.sh ngrok
#   ./tunnel.sh cloudflare
#   ./tunnel.sh latency      # measure the running tunnel (opt-in meter)
#   ./tunnel.sh improve      # measure, then test a faster cloudflared flag
#   ./tunnel.sh status
#   ./tunnel.sh stop
#
# The tunnel is DETACHED: this script prints the link and returns to the
# prompt, and the tunnel keeps serving until `./tunnel.sh stop`.  Nothing is
# streamed to the terminal - the provider log stays in data/tunnel/ and
# `./tunnel.sh latency` is the on-demand measurement.
#
# The app stays bound to 127.0.0.1; both providers connect to it locally.
# When MT5_API_TOKEN is exported here (and app.py was started with it),
# the launcher verifies that the app really enforces it before exposing
# anything, and prints a one-time ?token= URL for the phone/browser.
#
# Optional environment:
#   MT5_WEB_HOST / MT5_WEB_PORT       local app address (127.0.0.1:8000)
#   MT5_API_TOKEN                     bearer token enforced by app.py
#   TUNNEL_ALLOW_ANONYMOUS=1          allow a public URL with no token
#   TUNNEL_METER=1                    also run the latency meter after
#                                     printing the link (default: off)
#   TUNNEL_PING_INTERVAL              seconds between probes (default 1)
#   TUNNEL_PYTHON                     interpreter for tunnel_latency.py
#   NGROK_REGION                      us, eu, ap, au, sa, jp, in (config)
#   NGROK_DOMAIN                      reserved ngrok hostname (paid plans)
#   NGROK_POOLING=1                   pool connections (needs NGROK_DOMAIN)
#   CF_TUNNEL_TOKEN                   run a named Cloudflare tunnel by token
#   CF_TUNNEL_NAME                    run a named Cloudflare tunnel by name
#   CF_HOSTNAME                       public hostname of the named tunnel
#   TUNNEL_STATE_DIR                  pid/log directory (default data/tunnel)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST="${MT5_WEB_HOST:-127.0.0.1}"
PORT="${MT5_WEB_PORT:-8000}"
BASE="http://${HOST}:${PORT}"

# Token: the environment wins, else the gitignored keys.txt that app.py also
# reads - so the launcher and the app can never disagree about the gate.
if [ -z "${MT5_API_TOKEN:-}" ] && [ -f "$HERE/keys.txt" ]; then
  MT5_API_TOKEN="$(sed -n 's/^MT5_API_TOKEN=//p' "$HERE/keys.txt" \
    | head -n 1 | tr -d '\r')"
  export MT5_API_TOKEN
fi
TOKEN="${MT5_API_TOKEN:-}"
STATE_DIR="${TUNNEL_STATE_DIR:-$HERE/data/tunnel}"
mkdir -p "$STATE_DIR"

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
usage: ./tunnel.sh [cloudflare|ngrok|auto|latency|improve|status|stop]

  (no argument)  cloudflared by default: start it in the background, print
                 the link, and return to the prompt (no log stream)
  latency        measure the tunnel that is already running
  improve        measure the tunnel, test a throwaway tunnel with a
                 candidate cloudflared flag, keep the faster one in
                 data/tunnel/cloudflared.flags (used on the next start)
  status         what is running, and on which URL
  stop           stop the tunnel this script started
EOF
}

health_args=()
[ -n "$TOKEN" ] && health_args=(-H "X-API-Token: $TOKEN")

app_code() {
  # status code of an authenticated-only endpoint; 401 proves app.py has
  # MT5_API_TOKEN enabled, 200 proves it does not
  curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$BASE/api/clock" || true
}

wait_health() {
  local i code
  for i in $(seq 1 40); do
    # "degraded" is a normal boot state (no MT5 feed yet) and answers 503;
    # both codes prove app.py is the process behind the port
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 \
            "${health_args[@]}" "$BASE/health" 2>/dev/null || true)"
    case "$code" in 200|503) return 0 ;; esac
    sleep 0.25
  done
  return 1
}

preflight() {
  say "checking local app at $BASE ..."
  wait_health || die "app.py is not answering at $BASE/health - start ./run.sh first"
  local code
  code="$(app_code)"
  if [ -n "$TOKEN" ]; then
    [ "$code" = "401" ] || die \
      "app.py is not enforcing MT5_API_TOKEN (GET /api/clock -> ${code:-no answer})."$'\n' \
      "  restart ./run.sh with MT5_API_TOKEN exported in the same shell"
  else
    if [ "$code" = "401" ]; then
      die "app.py requires MT5_API_TOKEN but this shell does not have it set."$'\n' \
          "  export the same token before running ./tunnel.sh"
    fi
    if [ "${TUNNEL_ALLOW_ANONYMOUS:-0}" != "1" ]; then
      die "MT5_API_TOKEN is not set; refusing to expose a trading terminal."$'\n' \
          "  export MT5_API_TOKEN=... before ./run.sh, or set TUNNEL_ALLOW_ANONYMOUS=1"
    fi
    say "WARNING: no MT5_API_TOKEN - anyone with the public URL can trade."
  fi
}

print_access() {
  local url="$1"
  say ""
  say "public URL : $url"
  if [ -n "$TOKEN" ]; then
    say "open once  : $url/?token=$TOKEN"
    say "             (token is kept out of history after the redirect and"
    say "              stored as an HttpOnly cookie)"
  fi
}

stop_pidfile() {
  local file="$1"
  [ -f "$file" ] || return 0
  local pid comm args
  pid="$(cat "$file" 2>/dev/null || true)"
  comm="$(ps -p "${pid:-0}" -o comm= 2>/dev/null | sed 's#.*/##' || true)"
  args="$(ps -p "${pid:-0}" -o args= 2>/dev/null || true)"
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null \
     && { [ "$comm" = "ngrok" ] || [ "$comm" = "cloudflared" ] \
          || printf '%s' "$args" | grep -Eq '(^|/)(ngrok|cloudflared)( |$)'; }; then
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
  rm -f "$file"
}

# ---- starting / stopping -------------------------------------------------
# The tunnel runs DETACHED (setsid + its own log file): this script prints
# the link and exits, so there is no continuous log to scroll and nothing
# dies when the terminal closes.  `./tunnel.sh stop` is the only thing that
# stops it.
PYTHON="${TUNNEL_PYTHON:-python3}"
METER_INTERVAL="${TUNNEL_PING_INTERVAL:-1}"

spawn_detached() {  # spawn_detached <log> <pidfile> <cmd...>
  local log="$1" pidfile="$2"
  shift 2
  : >"$log"
  if command -v setsid >/dev/null 2>&1; then
    setsid "$@" >"$log" 2>&1 </dev/null &
  else
    nohup "$@" >"$log" 2>&1 </dev/null &
  fi
  printf '%s\n' "$!" >"$pidfile"
}

cf_url_from_log() {
  sed -n 's#.*\(https://[a-z0-9-]*\.trycloudflare\.com\).*#\1#p' "$1" \
    2>/dev/null | head -n 1
}

cf_wait_url() {  # cf_wait_url <log> <pidfile> <seconds>
  local log="$1" pidfile="$2" secs="$3" i url=""
  for i in $(seq 1 $((secs * 4))); do
    url="$(cf_url_from_log "$log")"
    [ -n "$url" ] && { printf '%s' "$url"; return 0; }
    kill -0 "$(cat "$pidfile" 2>/dev/null)" 2>/dev/null || return 1
    sleep 0.25
  done
  return 1
}

# ---- latency meter (opt-in) ----------------------------------------------
# Off by default: one line per probe forever is exactly the continuous log
# the operator does not want.  `./tunnel.sh latency` runs it on demand.
meter() {  # meter <url>
  local url="$1"
  if [ "${TUNNEL_METER:-0}" != "1" ]; then
    say "measure it  : ./tunnel.sh latency   (live tunnel/local round trip)"
    return 0
  fi
  if ! command -v "$PYTHON" >/dev/null 2>&1; then
    say "latency meter off (no $PYTHON); log: $STATE_DIR"
    return 0
  fi
  "$PYTHON" "$HERE/tunnel_latency.py" --state-dir "$STATE_DIR" watch \
    --url "$url" --local "$BASE" --interval "$METER_INTERVAL" --keep &
  local mpid=$!
  printf '%s\n' "$mpid" >"$STATE_DIR/meter.pid"
  wait "$mpid" || true
  rm -f "$STATE_DIR/meter.pid"
}

running_url() {
  local url=""
  url="$(sed -n 's#.*\(https://[a-z0-9-]*\.trycloudflare\.com\).*#\1#p' \
         "$STATE_DIR/cloudflared.log" 2>/dev/null | head -n 1)"
  if [ -n "$url" ]; then
    printf '%s' "$url"
    return 0
  fi
  ngrok_url 2>/dev/null || true
}

ngrok_url() {
  curl -fsS --max-time 1 http://127.0.0.1:4040/api/tunnels 2>/dev/null \
    | sed -n 's/.*"public_url":"\(https:[^"]*\)".*/\1/p' | head -n 1
}

start_ngrok() {
  command -v ngrok >/dev/null 2>&1 || die "ngrok is not installed"
  local existing
  existing="$(ngrok_url || true)"
  if [ -n "$existing" ]; then
    say "an ngrok agent is already running; leaving it alone."
    print_access "$existing"
    return 0
  fi

  local args=(http "$BASE" --log stdout --log-format logfmt)
  if [ -n "${NGROK_REGION:-}" ]; then
    local region_cfg="$STATE_DIR/ngrok-region.yml"
    printf 'version: "2"\nregion: "%s"\n' "$NGROK_REGION" >"$region_cfg"
    if [ -f "$HOME/.config/ngrok/ngrok.yml" ]; then
      args+=(--config "$HOME/.config/ngrok/ngrok.yml" --config "$region_cfg")
    else
      args+=(--config "$region_cfg")
    fi
  fi
  if [ -n "${NGROK_DOMAIN:-}" ]; then
    args+=(--url "https://$NGROK_DOMAIN")
    if [ "${NGROK_POOLING:-0}" = "1" ]; then
      args+=(--pooling-enabled)
    fi
  elif [ "${NGROK_POOLING:-0}" = "1" ]; then
    say "note: NGROK_POOLING=1 needs NGROK_DOMAIN; ignoring it."
  fi

  local log="$STATE_DIR/ngrok.log" pidfile="$STATE_DIR/ngrok.pid"
  say "starting ngrok -> $BASE (region ${NGROK_REGION:-default}) ..."
  spawn_detached "$log" "$pidfile" ngrok "${args[@]}"

  local url="" i
  for i in $(seq 1 80); do
    url="$(ngrok_url || true)"
    [ -n "$url" ] && break
    kill -0 "$(cat "$pidfile")" 2>/dev/null || break
    sleep 0.25
  done
  if [ -z "$url" ]; then
    tail -n 20 "$log" >&2 || true
    stop_pidfile "$pidfile"
    die "ngrok did not publish a URL (see $log)"
  fi
  print_access "$url"
  say ""
  say "the tunnel is running in the background; it stays up after this"
  say "script exits.  ./tunnel.sh stop   stops it"
  meter "$url"
}

start_cloudflare() {
  command -v cloudflared >/dev/null 2>&1 || die "cloudflared is not installed"
  local args=(tunnel) url="" named="" log="$STATE_DIR/cloudflared.log"
  local pidfile="$STATE_DIR/cloudflared.pid"
  if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile" 2>/dev/null)" 2>/dev/null; then
    say "a cloudflared tunnel is already running (pid $(cat "$pidfile"))."
    url="$(running_url)"
    [ -n "$url" ] || die "the running cloudflared has no published URL in $log"
    print_access "$url"
    meter "$url"
    return 0
  fi
  if [ -n "${CF_TUNNEL_TOKEN:-}" ]; then
    args=(tunnel run --token "$CF_TUNNEL_TOKEN")
    named=1
  elif [ -n "${CF_TUNNEL_NAME:-}" ]; then
    args=(tunnel run "$CF_TUNNEL_NAME")
    named=1
  else
    # flags kept by `./tunnel.sh improve` (one flag set per line)
    local extra=() line
    if [ -f "$STATE_DIR/cloudflared.flags" ]; then
      while IFS= read -r line; do
        case "$line" in ''|'#'*) continue ;; esac
        # shellcheck disable=SC2206
        extra+=($line)
      done <"$STATE_DIR/cloudflared.flags"
    fi
    args=(tunnel --url "$BASE" --no-autoupdate "${extra[@]}")
  fi
  [ -n "$named" ] && [ -n "${CF_HOSTNAME:-}" ] && url="https://${CF_HOSTNAME}"

  say "starting cloudflared -> $BASE ..."
  spawn_detached "$log" "$pidfile" cloudflared "${args[@]}"

  if [ -n "$named" ] && [ -z "$url" ]; then
    sleep 2
    kill -0 "$(cat "$pidfile")" 2>/dev/null \
      || { tail -n 30 "$log" >&2 || true; stop_pidfile "$pidfile";
           die "cloudflared exited (see $log)"; }
    say "named tunnel started in the background; set CF_HOSTNAME to print"
    say "its public URL.  local app: $BASE"
    return 0
  fi

  url="$(cf_wait_url "$log" "$pidfile" 30)" || true
  if [ -z "$url" ]; then
    tail -n 30 "$log" >&2 || true
    stop_pidfile "$pidfile"
    die "cloudflared did not publish a URL (see $log)"
  fi

  # A quick tunnel that publishes a URL can still be unable to carry
  # traffic: on networks that drop UDP the QUIC precheck fails and every
  # request comes back as Cloudflare error 1033.  cloudflared's own precheck
  # reports TCP as healthy, so restart once over http2 instead of leaving a
  # dead link on screen.
  if grep -q "QUIC connection failed" "$log" 2>/dev/null \
     && ! printf '%s' "${args[*]}" | grep -q -- "--protocol"; then
    say "quic is blocked here - restarting the tunnel over http2 ..."
    stop_pidfile "$pidfile"
    sleep 1
    spawn_detached "$log" "$pidfile" cloudflared tunnel --url "$BASE" \
      --no-autoupdate --protocol http2 "${extra[@]}"
    url="$(cf_wait_url "$log" "$pidfile" 30)" || true
    if [ -z "$url" ]; then
      tail -n 30 "$log" >&2 || true
      stop_pidfile "$pidfile"
      die "cloudflared did not publish a URL over http2 (see $log)"
    fi
  fi

  print_access "$url"
  say ""
  say "the tunnel is running in the background; it stays up after this"
  say "script exits.  ./tunnel.sh stop   stops it"
  meter "$url"
}

choose_provider() {
  case "${1:-auto}" in
    ngrok) printf 'ngrok\n' ;;
    cloudflare|cf) printf 'cloudflare\n' ;;
    auto)
      # cloudflared first: its edge is reached with a much shorter path than
      # ngrok's from here (measured: 12/12 fresh connections vs 8/12, and
      # ~1.5 s vs 1.7-10.8 s for /api/panel).  `./tunnel.sh ngrok` still works.
      if [ -n "${CF_TUNNEL_TOKEN:-}${CF_TUNNEL_NAME:-}" ]; then
        printf 'cloudflare\n'
      elif command -v cloudflared >/dev/null 2>&1; then
        printf 'cloudflare\n'
      elif [ -f "$HOME/.config/ngrok/ngrok.yml" ] \
           && grep -q '^authtoken:' "$HOME/.config/ngrok/ngrok.yml" 2>/dev/null; then
        printf 'ngrok\n'
      elif command -v ngrok >/dev/null 2>&1; then
        printf 'ngrok\n'
      else
        die "neither ngrok nor cloudflared is installed"
      fi ;;
    *) die "unknown provider '$1' (use auto, ngrok or cloudflare)" ;;
  esac
}

show_status() {
  local url
  url="$(ngrok_url || true)"
  if [ -n "$url" ]; then
    say "ngrok      : $url -> $BASE"
  else
    say "ngrok      : no local agent on :4040"
  fi
  if [ -f "$STATE_DIR/cloudflared.pid" ] \
     && kill -0 "$(cat "$STATE_DIR/cloudflared.pid" 2>/dev/null)" 2>/dev/null; then
    url="$(sed -n 's#.*\(https://[a-z0-9-]*\.trycloudflare\.com\).*#\1#p' \
           "$STATE_DIR/cloudflared.log" 2>/dev/null | head -n 1)"
    say "cloudflared: running (pid $(cat "$STATE_DIR/cloudflared.pid")) ${url:-}"
  else
    say "cloudflared: not running (started by this script)"
  fi
}

CMD="${1:-auto}"
case "$CMD" in
  -h|--help|help) usage ;;
  status) show_status ;;
  stop)
    if [ -f "$STATE_DIR/meter.pid" ]; then
      MPID="$(cat "$STATE_DIR/meter.pid" 2>/dev/null || true)"
      MCMD="$(ps -p "${MPID:-0}" -o args= 2>/dev/null || true)"
      case "$MCMD" in *tunnel_latency.py*) kill "${MPID:-0}" 2>/dev/null || true ;; esac
      rm -f "$STATE_DIR/meter.pid"
    fi
    stop_pidfile "$STATE_DIR/ngrok.pid"
    stop_pidfile "$STATE_DIR/cloudflared.pid"
    say "stopped tunnels launched by this script"
    ;;
  latency)
    shift
    URL="$(running_url)"
    [ -n "$URL" ] || die "no tunnel is running - ./tunnel.sh first"
    command -v "$PYTHON" >/dev/null 2>&1 || die "$PYTHON is not installed"
    exec "$PYTHON" "$HERE/tunnel_latency.py" --state-dir "$STATE_DIR" \
      watch --url "$URL" --local "$BASE" "$@"
    ;;
  improve)
    shift
    command -v "$PYTHON" >/dev/null 2>&1 || die "$PYTHON is not installed"
    exec "$PYTHON" "$HERE/tunnel_latency.py" --state-dir "$STATE_DIR" \
      improve --origin "$BASE" "$@"
    ;;
  auto|ngrok|cloudflare|cf)
    preflight
    PROVIDER="$(choose_provider "$CMD")"
    say "provider   : $PROVIDER"
    case "$PROVIDER" in
      ngrok) start_ngrok ;;
      cloudflare) start_cloudflare ;;
    esac
    ;;
  *) die "unknown command '$CMD' (auto, ngrok, cloudflare, latency, improve, status, stop)" ;;
esac
