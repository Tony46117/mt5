#!/usr/bin/env bash
# Public tunnel launcher for the MT5 web terminal.
#
#   ./tunnel.sh auto          # ngrok when configured, else cloudflared
#   ./tunnel.sh ngrok
#   ./tunnel.sh cloudflare
#   ./tunnel.sh status
#   ./tunnel.sh stop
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
TOKEN="${MT5_API_TOKEN:-}"
STATE_DIR="${TUNNEL_STATE_DIR:-$HERE/data/tunnel}"
mkdir -p "$STATE_DIR"

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'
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
  say "local app  : $BASE"
  if [ -n "$TOKEN" ]; then
    say "open once  : $url/?token=$TOKEN"
    say "             (token is kept out of history after the redirect and"
    say "              stored as an HttpOnly cookie)"
  fi
  say "logs       : $STATE_DIR"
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

ACTIVE_PIDFILE=""
cleanup_tunnel() {
  [ -n "$ACTIVE_PIDFILE" ] && stop_pidfile "$ACTIVE_PIDFILE"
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
  ngrok "${args[@]}" >"$log" 2>&1 &
  echo $! >"$pidfile"
  ACTIVE_PIDFILE="$pidfile"
  trap cleanup_tunnel INT TERM EXIT

  local url="" i
  for i in $(seq 1 80); do
    url="$(ngrok_url || true)"
    [ -n "$url" ] && break
    kill -0 "$(cat "$pidfile")" 2>/dev/null || break
    sleep 0.25
  done
  if [ -z "$url" ]; then
    tail -n 20 "$log" >&2 || true
    die "ngrok did not publish a URL (see $log)"
  fi
  print_access "$url"
  wait "$(cat "$pidfile")"
}

start_cloudflare() {
  command -v cloudflared >/dev/null 2>&1 || die "cloudflared is not installed"
  local args=(tunnel) url="" named="" log="$STATE_DIR/cloudflared.log"
  local pidfile="$STATE_DIR/cloudflared.pid"
  if [ -n "${CF_TUNNEL_TOKEN:-}" ]; then
    args=(tunnel run --token "$CF_TUNNEL_TOKEN")
    named=1
  elif [ -n "${CF_TUNNEL_NAME:-}" ]; then
    args=(tunnel run "$CF_TUNNEL_NAME")
    named=1
  else
    args=(tunnel --url "$BASE" --no-autoupdate)
  fi
  [ -n "$named" ] && [ -n "${CF_HOSTNAME:-}" ] && url="https://${CF_HOSTNAME}"

  say "starting cloudflared -> $BASE ..."
  cloudflared "${args[@]}" >"$log" 2>&1 &
  echo $! >"$pidfile"
  ACTIVE_PIDFILE="$pidfile"
  trap cleanup_tunnel INT TERM EXIT

  if [ -n "$named" ] && [ -z "$url" ]; then
    sleep 2
    kill -0 "$(cat "$pidfile")" 2>/dev/null \
      || { tail -n 30 "$log" >&2 || true; die "cloudflared exited (see $log)"; }
    say "named tunnel started; set CF_HOSTNAME to print its public URL."
    say "local app  : $BASE"
    say "logs       : $STATE_DIR"
    wait "$(cat "$pidfile")"
    return 0
  fi

  local i
  for i in $(seq 1 120); do
    if [ -z "$url" ]; then
      url="$(sed -n 's#.*\(https://[a-z0-9-]*\.trycloudflare\.com\).*#\1#p' \
             "$log" 2>/dev/null | head -n 1)"
    fi
    [ -n "$url" ] && break
    kill -0 "$(cat "$pidfile")" 2>/dev/null || break
    sleep 0.25
  done
  if [ -z "$url" ]; then
    tail -n 30 "$log" >&2 || true
    die "cloudflared did not publish a URL (see $log)"
  fi
  print_access "$url"
  wait "$(cat "$pidfile")"
}

choose_provider() {
  case "${1:-auto}" in
    ngrok) printf 'ngrok\n' ;;
    cloudflare|cf) printf 'cloudflare\n' ;;
    auto)
      if [ -n "${CF_TUNNEL_TOKEN:-}${CF_TUNNEL_NAME:-}" ]; then
        printf 'cloudflare\n'
      elif [ -f "$HOME/.config/ngrok/ngrok.yml" ] \
           && grep -q '^authtoken:' "$HOME/.config/ngrok/ngrok.yml" 2>/dev/null; then
        printf 'ngrok\n'
      elif command -v ngrok >/dev/null 2>&1; then
        printf 'ngrok\n'
      elif command -v cloudflared >/dev/null 2>&1; then
        printf 'cloudflare\n'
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
    stop_pidfile "$STATE_DIR/ngrok.pid"
    stop_pidfile "$STATE_DIR/cloudflared.pid"
    say "stopped tunnels launched by this script"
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
  *) die "unknown command '$CMD' (auto, ngrok, cloudflare, status, stop)" ;;
esac
