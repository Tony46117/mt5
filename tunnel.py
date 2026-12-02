#!/usr/bin/env python3
"""One-file public tunnel: launcher, live latency graph, watchdog and tuner.

    ./tunnel.py                 ensure the tunnel, then show the green wave
    ./tunnel.py start           ensure it and print the link (used by run.sh)
    ./tunnel.py supervise       headless watchdog: heal + auto-tune (events only)
    ./tunnel.py watch           attach the wave to a tunnel that is running
    ./tunnel.py improve         measure and keep a faster cloudflared flag set
    ./tunnel.py status          what is running, and on which URL
    ./tunnel.py stop            stop the supervisor and the tunnel

The tunnel is detached: Ctrl-C in the wave view stops only the view, the
public URL keeps serving.  `run.sh` starts the supervisor automatically and
`run.sh stop` stops it again.  The provider log stays in data/tunnel/; this
script never streams it.  Instead it probes /health through the public URL
and the local app once per second and draws the real round trip as a smooth
oscillating green waveform (braille, in place - no scrolling log).

Troubleshooting is automatic, not a manual read of the log:

  * a quick tunnel that publishes a URL but cannot carry traffic (QUIC
    blocked, Cloudflare 1033) is restarted once over http2;
  * repeated failed probes restart the agent (local app still healthy) and
    preserve the public link when it changes;
  * QUIC instability in the provider log switches the quick tunnel to
    http2 for good;
  * a sustained high p50 makes the supervisor test throwaway tunnels with
    candidate flags (protocol/edge IP) and keep the winner only when p50
    drops >=10% without p95 regressing;
  * if cloudflared cannot start at all, auto mode falls back to ngrok.

Only stdlib; no dependency on the app's virtualenv.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import shutil
import signal
import socket
import ssl
import statistics
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import quote, urlparse

HERE = Path(__file__).resolve().parent
UA = "mt5-tunnel/2.0"
TRY_CF = re.compile(r"https?://[a-z0-9-]+\.trycloudflare\.com")
SSL_CTX = ssl.create_default_context()

GREEN = "\033[38;5;46m"
BRIGHT = "\033[1;38;5;48m"
DIM = "\033[38;5;29m"
RED = "\033[38;5;203m"
YELLOW = "\033[38;5;220m"
RESET = "\033[0m"
HIDE_CURSOR = "\033[?25l"
SHOW_CURSOR = "\033[?25h"
ALT_SCREEN = "\033[?1049h"
EXIT_SCREEN = "\033[?1049l"

BRAILLE_BITS = ((0x01, 0x02, 0x04, 0x40), (0x08, 0x10, 0x20, 0x80))


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def env_num(name: str, default: float, low: float | None = None,
            high: float | None = None) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        value = default
    if low is not None:
        value = max(low, value)
    if high is not None:
        value = min(high, value)
    return value


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def state_dir_default() -> str:
    return os.environ.get("TUNNEL_STATE_DIR") or str(HERE / "data" / "tunnel")


def local_base() -> str:
    host = os.environ.get("MT5_WEB_HOST", "127.0.0.1")
    port = os.environ.get("MT5_WEB_PORT", "8000")
    return f"http://{host}:{port}"


def load_token() -> str:
    token = os.environ.get("MT5_API_TOKEN", "").strip()
    if token:
        return token
    try:
        with open(HERE / "keys.txt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("MT5_API_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""


def atomic_write(path: str | Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_text(path: str | Path, limit: int = 0) -> str:
    try:
        with open(path, "r", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    return text[-limit:] if limit and len(text) > limit else text


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def read_pid(path: str | Path) -> int:
    try:
        return int(Path(path).read_text().strip() or 0)
    except (OSError, ValueError):
        return 0


def process_args(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        return subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "args="],
            stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def stop_pidfile(path: str | Path, needles=("cloudflared", "ngrok")) -> bool:
    pid = read_pid(path)
    args = process_args(pid)
    if pid and any(n in args for n in needles):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.time() + 5
        while time.time() < deadline and pid_alive(pid):
            time.sleep(0.1)
        if pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            os.unlink(path)
        except OSError:
            pass
        return True
    try:
        os.unlink(path)
    except OSError:
        pass
    return False


def spawn_detached(cmd, log_path: str, pidfile: str, truncate: bool = True) -> int:
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if truncate else "ab"
    with open(log_path, mode) as log:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True)
    atomic_write(pidfile, f"{proc.pid}\n")
    return proc.pid


def quote_link(url: str, token: str) -> str:
    if not token:
        return ""
    return url.rstrip("/") + "/?token=" + quote(token, safe="")


def fit(text: str, width: int) -> str:
    if width <= 0:
        return ""
    return text if len(text) <= width else text[:max(0, width - 1)] + "\u2026"


# ---------------------------------------------------------------------------
# events (a line is written only when something changes)
# ---------------------------------------------------------------------------
class Events:
    def __init__(self, state: str, quiet: bool = False, stdout: bool = True):
        self.path = os.path.join(state, "events.log")
        self.quiet = quiet
        self.stdout = stdout
        try:
            os.makedirs(state, exist_ok=True)
        except OSError:
            pass

    def __call__(self, message: str, stdout: bool | None = None) -> None:
        line = f"{time.strftime('%H:%M:%S')} {message}"
        try:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
        loud = self.stdout if stdout is None else stdout
        if loud and not self.quiet:
            print(line, flush=True)


# ---------------------------------------------------------------------------
# provider discovery / persistence
# ---------------------------------------------------------------------------
def cf_url_from_log(path: str) -> str:
    hits = TRY_CF.findall(read_text(path))
    return hits[-1] if hits else ""


def cf_edge_colo(path: str) -> str:
    cols = re.findall(r"location=([a-z]{3}\d{2})", read_text(path, 200_000))
    return cols[-1] if cols else ""


def cf_edge_ips(path: str) -> list[str]:
    ips: list[str] = []
    text = read_text(path, 200_000)
    for ip in re.findall(r'(?:"ip":"|(?:^|\s)ip=)([0-9a-fA-F:.]+)', text,
                         re.MULTILINE):
        if ip not in ips:
            ips.append(ip)
    return ips


def cf_quic_trouble(path: str) -> bool:
    text = read_text(path, 200_000)
    return any(marker in text for marker in (
        "Failed to dial a quic connection",
        "QUIC connection failed",
        "failed to accept incoming stream requests",
        "timeout: no recent network activity",
    ))


def ngrok_url() -> str:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 4040, timeout=1)
        conn.request("GET", "/api/tunnels")
        body = conn.getresponse().read().decode("utf-8", "replace")
        conn.close()
    except OSError:
        return ""
    links = re.findall(r'"public_url":"(https?://[^"]+)"', body)
    for link in links:
        if link.startswith("https://"):
            return link
    return links[0] if links else ""


def read_flags(state: str) -> list[str]:
    path = os.path.join(state, "cloudflared.flags")
    flags: list[str] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    flags.extend(line.split())
    except OSError:
        pass
    return flags


def write_flags(state: str, flags) -> None:
    path = os.path.join(state, "cloudflared.flags")
    try:
        body = "# appended to cloudflared quick-tunnel args by tunnel.py\n"
        if flags:
            body += " ".join(flags) + "\n"
        atomic_write(path, body)
    except OSError as exc:
        print(f"could not write {path}: {exc}", file=sys.stderr)


def has_protocol(flags) -> bool:
    return any(str(f) in ("--protocol", "--protocol=") or
               str(f).startswith("--protocol=") for f in flags)


# ---------------------------------------------------------------------------
# probe engine
# ---------------------------------------------------------------------------
class Probe:
    __slots__ = ("ms", "status", "reused", "error", "bytes", "body")

    def __init__(self, ms, status, reused, error="", size=0, body=b""):
        self.ms = ms
        self.status = status
        self.reused = reused
        self.error = error
        self.bytes = size
        self.body = body

    @property
    def ok(self) -> bool:
        """The request reached the app: transport is fine.

        /health answers 503 while the MT5 feed is still booting - that is
        the app talking, not a broken tunnel, so it must not trigger a
        restart.  Cloudflare's 502/1033 pages are not JSON and stay failed.
        """
        if self.error or not self.status:
            return False
        if self.status < 500:
            return True
        return self.status == 503 and self.body.lstrip().startswith(b"{")

    @property
    def state(self) -> str:
        if self.error:
            return self.error
        if self.ok:
            return "ok" if self.status < 400 else f"http {self.status}"
        return f"http {self.status}"


class Prober:
    """One keep-alive connection, the way a phone keeps the panel open.

    With ``edge_ips`` the TCP connection goes straight to a Cloudflare edge
    IP and TLS still carries the tunnel hostname as SNI - the edge routes
    by Host header, so a just-created quick tunnel can be measured before
    the local resolver knows its name.
    """

    def __init__(self, base: str, timeout: float = 6.0, edge_ips=None):
        u = urlparse(base)
        self.scheme = u.scheme or "https"
        self.host = u.hostname or ""
        self.port = u.port or (443 if self.scheme == "https" else 80)
        self.prefix = u.path.rstrip("/")
        self.timeout = timeout
        self.edge_ips = list(edge_ips or [])
        self._ip_idx = -1
        self.conn = None

    def _open(self):
        if self.scheme == "https" and self.edge_ips:
            self._ip_idx = (self._ip_idx + 1) % len(self.edge_ips)
            raw = socket.create_connection(
                (self.edge_ips[self._ip_idx], self.port),
                timeout=self.timeout)
            sock = SSL_CTX.wrap_socket(raw, server_hostname=self.host)
            conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=SSL_CTX)
            conn.sock = sock
            return conn
        if self.scheme == "https":
            return http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=SSL_CTX)
        return http.client.HTTPConnection(
            self.host, self.port, timeout=self.timeout)

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        self.conn = None

    def probe(self, path: str = "/health", fresh: bool = False) -> Probe:
        if fresh:
            self.close()
        reused = self.conn is not None
        t0 = time.perf_counter()
        try:
            if self.conn is None:
                self.conn = self._open()
            self.conn.request(
                "GET", self.prefix + path,
                headers={"User-Agent": UA, "Connection": "keep-alive",
                         "Cache-Control": "no-store"})
            resp = self.conn.getresponse()
            body = resp.read(8192)
            ms = (time.perf_counter() - t0) * 1000
            if resp.will_close:
                self.close()
            return Probe(ms, resp.status, reused, size=len(body), body=body)
        except (OSError, http.client.HTTPException) as exc:
            self.close()
            return Probe(None, 0, reused, error=type(exc).__name__)


def stats(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    idx = min(len(vals) - 1, int(round(0.95 * (len(vals) - 1))))
    return {
        "n": len(vals), "min": vals[0], "p50": statistics.median(vals),
        "p95": vals[idx], "max": vals[-1], "avg": statistics.fmean(vals),
    }


def wait_public(url: str, timeout: float = 25.0, edge_ips=None) -> bool:
    if not url:
        return False
    prober = Prober(url, timeout=6.0, edge_ips=edge_ips)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if prober.probe(fresh=True).ok:
                return True
            time.sleep(0.5)
    finally:
        prober.close()
    return False


def measure(url: str, samples: int, interval: float, fresh: bool = False,
            edge_ips=None):
    """Probe times after one warm-up request (the TLS handshake is not the
    steady-state number a click pays, and it swamps a short sample)."""
    prober = Prober(url, edge_ips=edge_ips)
    out = []
    try:
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if prober.probe(fresh=True).ok:
                break
            time.sleep(0.5)
        else:
            return []
        prober.probe(fresh=fresh)
        for i in range(samples):
            out.append(prober.probe(fresh=fresh).ms)
            if i + 1 < samples:
                time.sleep(interval)
    finally:
        prober.close()
    return out


def beats(candidate, baseline):
    if not baseline or not candidate:
        return False, "no data"
    if candidate["p50"] > baseline["p50"] * 0.90:
        return False, (f"p50 {candidate['p50']:.0f}ms not 10% under "
                       f"{baseline['p50']:.0f}ms")
    if candidate["p95"] > max(baseline["p95"] * 1.5, baseline["p95"] + 250):
        return False, (f"p95 {candidate['p95']:.0f}ms worse than "
                       f"{baseline['p95']:.0f}ms")
    return True, ""


# ---------------------------------------------------------------------------
# local app preflight
# ---------------------------------------------------------------------------
def wait_health(base: str, token: str, timeout: float = 10.0) -> bool:
    # /health is public, so the token is not needed here; app_code() below
    # proves the gate is really on.
    prober = Prober(base, timeout=2.0)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if prober.probe("/health").status in (200, 503):
                return True
            time.sleep(0.25)
    finally:
        prober.close()
    return False


def app_code(base: str) -> str:
    prober = Prober(base, timeout=3.0)
    try:
        p = prober.probe("/api/clock")
        return str(p.status or 0)
    finally:
        prober.close()


def preflight(base: str, token: str) -> None:
    print(f"checking local app at {base} ...", flush=True)
    if not wait_health(base, token):
        raise SystemExit(
            f"ERROR: app.py is not answering at {base}/health - start ./run.sh first")
    code = app_code(base)
    if token:
        if code != "401":
            raise SystemExit(
                f"ERROR: app.py is not enforcing MT5_API_TOKEN "
                f"(GET /api/clock -> {code or 'no answer'}).\n"
                "  restart ./run.sh with MT5_API_TOKEN exported in the same shell")
    else:
        if code == "401":
            raise SystemExit(
                "ERROR: app.py requires MT5_API_TOKEN but this shell does not have it set.\n"
                "  export the same token before running ./tunnel.py")
        if not env_flag("TUNNEL_ALLOW_ANONYMOUS", False):
            raise SystemExit(
                "ERROR: MT5_API_TOKEN is not set; refusing to expose a trading terminal.\n"
                "  export MT5_API_TOKEN=... before ./run.sh, or set TUNNEL_ALLOW_ANONYMOUS=1")
        print("WARNING: no MT5_API_TOKEN - anyone with the public URL can trade.")


# ---------------------------------------------------------------------------
# the tunnel itself
# ---------------------------------------------------------------------------
class TunnelError(RuntimeError):
    pass


class Tunnel:
    def __init__(self, state: str, provider: str = "auto", token: str = "",
                 events: Events | None = None):
        self.state = state
        self.requested = provider
        self.token = token
        self.provider = ""
        self.url = ""
        self.flags: list[str] = []
        self.events = events or Events(state, stdout=False)
        os.makedirs(state, exist_ok=True)

    # -- files ---------------------------------------------------------
    @staticmethod
    def _prefix(provider: str) -> str:
        # Keep the old tunnel.sh filenames so a running cloudflared and its
        # log stay visible across the upgrade.
        return "cloudflared" if provider == "cloudflare" else provider

    def pidfile(self, provider: str | None = None) -> str:
        provider = provider or self.provider
        return os.path.join(self.state, f"{self._prefix(provider)}.pid")

    def logfile(self, provider: str | None = None) -> str:
        provider = provider or self.provider
        return os.path.join(self.state, f"{self._prefix(provider)}.log")

    @property
    def link_file(self) -> str:
        return os.path.join(self.state, "link.txt")

    # -- state ---------------------------------------------------------
    def pid(self, provider: str | None = None) -> int:
        return read_pid(self.pidfile(provider))

    def alive(self, provider: str | None = None) -> bool:
        provider = provider or self.provider
        if not provider:
            return False
        pid = self.pid(provider)
        if not pid_alive(pid):
            return False
        args = process_args(pid)
        return provider in args

    def current_url(self, provider: str | None = None) -> str:
        provider = provider or self.provider
        if provider == "cloudflare":
            hostname = os.environ.get("CF_HOSTNAME", "").strip()
            named = os.environ.get("CF_TUNNEL_TOKEN") or os.environ.get(
                "CF_TUNNEL_NAME")
            if hostname and named:
                return f"https://{hostname.lstrip('https://').rstrip('/')}"
            return cf_url_from_log(self.logfile(provider))
        if provider == "ngrok":
            return ngrok_url()
        return ""

    def discover(self) -> tuple[str, str]:
        for provider in ("cloudflare", "ngrok"):
            if self.alive(provider):
                url = self.current_url(provider)
                if url:
                    return provider, url
        return "", ""

    def remember_url(self, url: str) -> None:
        self.url = url
        if url:
            try:
                atomic_write(self.link_file, url + "\n")
            except OSError:
                pass

    # -- choosing a provider ------------------------------------------
    def choose(self) -> str:
        if self.requested in PROVIDERS:
            return self.requested
        if os.environ.get("CF_TUNNEL_TOKEN") or os.environ.get("CF_TUNNEL_NAME"):
            return "cloudflare"
        if shutil.which("cloudflared"):
            return "cloudflare"
        if shutil.which("ngrok"):
            return "ngrok"
        raise TunnelError("neither ngrok nor cloudflared is installed")

    def ensure(self) -> str:
        provider, url = self.discover()
        if url:
            self.provider, self.url = provider, url
            self.remember_url(url)
            return url
        # A pid without a URL is usually still warming; give it a moment.
        for candidate in ("cloudflare", "ngrok"):
            if self.alive(candidate):
                for _ in range(60):
                    url = self.current_url(candidate)
                    if url:
                        self.provider, self.url = candidate, url
                        self.remember_url(url)
                        return url
                    time.sleep(0.25)
                stop_pidfile(self.pidfile(candidate))

        chosen = self.choose()
        order = [chosen]
        if self.requested == "auto":
            order += [p for p in PROVIDERS if p != chosen]
        errors = []
        for provider in order:
            try:
                url = self.start(provider)
                self.provider, self.url = provider, url
                self.remember_url(url)
                return url
            except TunnelError as exc:
                errors.append(f"{provider}: {exc}")
                self.events(f"{provider} failed: {exc}")
                stop_pidfile(self.pidfile(provider))
        raise TunnelError("; ".join(errors) or "could not start a tunnel")

    def start(self, provider: str) -> str:
        if provider == "cloudflare":
            return self._start_cloudflare()
        if provider == "ngrok":
            return self._start_ngrok()
        raise TunnelError(f"unknown provider {provider}")

    # -- cloudflared ---------------------------------------------------
    def _cloudflared_args(self, named: bool, extra=None) -> list[str]:
        if named:
            if os.environ.get("CF_TUNNEL_TOKEN"):
                return ["tunnel", "run", "--token",
                        os.environ["CF_TUNNEL_TOKEN"]]
            return ["tunnel", "run", os.environ["CF_TUNNEL_NAME"]]
        return (["tunnel", "--url", local_base(), "--no-autoupdate"]
                + list(extra or []))

    def _start_cloudflare(self) -> str:
        if not shutil.which("cloudflared"):
            raise TunnelError("cloudflared is not installed")
        named = bool(os.environ.get("CF_TUNNEL_TOKEN")
                     or os.environ.get("CF_TUNNEL_NAME"))
        extra = read_flags(self.state)
        self.flags = list(extra)
        args = self._cloudflared_args(named, extra)
        log = self.logfile("cloudflare")
        pidfile = self.pidfile("cloudflare")
        self.events("starting cloudflared -> " + local_base())
        spawn_detached(["cloudflared"] + args, log, pidfile)

        if named:
            # A named tunnel has a stable hostname instead of a quick-URL line.
            time.sleep(2)
            if not self.alive("cloudflare"):
                tail = "\n".join(read_text(log).splitlines()[-12:])
                raise TunnelError(f"cloudflared exited ({log})\n{tail}")
            host = os.environ.get("CF_HOSTNAME", "").strip()
            return f"https://{host.lstrip('https://')}" if host else ""

        url = self._wait_cf_url(log, pidfile, 30)
        if not url:
            tail = "\n".join(read_text(log).splitlines()[-12:])
            raise TunnelError(f"cloudflared published no URL ({log})\n{tail}")

        # The precheck block lands several seconds AFTER the URL is printed;
        # wait for it so the QUIC fallback does not race the log (the old
        # tunnel.sh bug).  If UDP is dropped, the quick tunnel answers
        # Cloudflare 1033 until it is restarted over http2.
        if not has_protocol(args):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if "precheck complete" in read_text(log):
                    break
                if not self.alive("cloudflare"):
                    break
                time.sleep(0.25)
        if cf_quic_trouble(log) and not has_protocol(args):
            self.events("quic is blocked here - retrying over http2")
            stop_pidfile(pidfile)
            extra = read_flags(self.state)
            extra = [f for f in extra if not f.startswith("--protocol")]
            extra += ["--protocol", "http2"]
            self.flags = list(extra)
            args = self._cloudflared_args(False, extra)
            spawn_detached(["cloudflared"] + args, log, pidfile)
            url = self._wait_cf_url(log, pidfile, 30)
            if not url:
                raise TunnelError(f"cloudflared published no URL over http2 ({log})")

        if not wait_public(url, 25, cf_edge_ips(log)):
            if not has_protocol(args):
                self.events("published link is not reachable - retrying over http2")
                stop_pidfile(pidfile)
                extra = read_flags(self.state)
                extra = [f for f in extra if not f.startswith("--protocol")]
                extra += ["--protocol", "http2"]
                self.flags = list(extra)
                args = self._cloudflared_args(False, extra)
                spawn_detached(["cloudflared"] + args, log, pidfile)
                url = self._wait_cf_url(log, pidfile, 30)
                if url and wait_public(url, 20, cf_edge_ips(log)):
                    return url
            raise TunnelError(f"published link {url or '(none)'} is not reachable")
        return url

    def _wait_cf_url(self, log: str, pidfile: str, seconds: float) -> str:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            url = cf_url_from_log(log)
            if url:
                return url
            if not pid_alive(read_pid(pidfile)):
                return ""
            time.sleep(0.25)
        return ""

    # -- ngrok ---------------------------------------------------------
    def _start_ngrok(self) -> str:
        if not shutil.which("ngrok"):
            raise TunnelError("ngrok is not installed")
        existing = ngrok_url()
        if existing:
            return existing
        args = ["http", local_base(), "--log", "stdout",
                "--log-format", "logfmt"]
        region = os.environ.get("NGROK_REGION", "").strip()
        if region:
            region_cfg = os.path.join(self.state, "ngrok-region.yml")
            atomic_write(region_cfg, f'version: "2"\nregion: "{region}"\n')
            user_cfg = os.path.expanduser("~/.config/ngrok/ngrok.yml")
            if os.path.isfile(user_cfg):
                args += ["--config", user_cfg, "--config", region_cfg]
            else:
                args += ["--config", region_cfg]
        domain = os.environ.get("NGROK_DOMAIN", "").strip()
        if domain:
            args += ["--url", f"https://{domain}"]
            if env_flag("NGROK_POOLING", False):
                args += ["--pooling-enabled"]
        log = self.logfile("ngrok")
        pidfile = self.pidfile("ngrok")
        self.events("starting ngrok -> " + local_base())
        spawn_detached(["ngrok"] + args, log, pidfile)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            url = ngrok_url()
            if url:
                if wait_public(url, 10):
                    return url
                break
            if not pid_alive(read_pid(pidfile)):
                break
            time.sleep(0.25)
        tail = "\n".join(read_text(log).splitlines()[-12:])
        raise TunnelError(f"ngrok did not publish a working URL ({log})\n{tail}")

    # -- restart / stop ------------------------------------------------
    def restart(self, reason: str = "") -> str:
        provider = self.provider or self.choose()
        old = self.url
        if reason:
            self.events(f"restarting {provider}: {reason}")
        stop_pidfile(self.pidfile(provider))
        self.provider = ""
        self.url = ""
        url = self.ensure()
        if url != old:
            self.events(f"new public URL: {url}")
        return url

    def stop(self) -> None:
        stop_supervisor(self.state)
        for provider in PROVIDERS:
            if stop_pidfile(self.pidfile(provider)):
                self.events(f"stopped {provider}", stdout=False)
        for stale in ("meter.pid", "tunnel_latency.pid"):
            stop_pidfile(os.path.join(self.state, stale),
                         needles=("tunnel_latency.py", "tunnel.py"))
        try:
            os.unlink(self.link_file)
        except OSError:
            pass


def stop_supervisor(state: str) -> bool:
    path = os.path.join(state, "supervisor.pid")
    pid = read_pid(path)
    args = process_args(pid)
    if pid and "tunnel.py" in args and "supervise" in args:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.time() + 5
        while time.time() < deadline and pid_alive(pid):
            time.sleep(0.1)
        if pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    try:
        os.unlink(path)
    except OSError:
        pass
    return pid > 0


# ---------------------------------------------------------------------------
# tuner: measure the live link and try candidate flags
# ---------------------------------------------------------------------------
def default_candidates(current, state: str) -> list[list[str]]:
    cands: list[list[str]] = [["--protocol", "http2"]]
    if not has_protocol(current):
        cands.append(["--edge-ip-version", "4"])
        cands.append(["--protocol", "http2", "--edge-ip-version", "4"])
    return cands


def spawn_probe(origin: str, extra, log_path: str):
    proc = subprocess.Popen(
        ["cloudflared", "tunnel", "--url", origin, "--no-autoupdate",
         "--logfile", log_path, *extra],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, start_new_session=True)
    url = ""
    for _ in range(120):
        time.sleep(0.25)
        url = cf_url_from_log(log_path)
        if url:
            break
        if proc.poll() is not None:
            break
    return proc, url


def stop_proc(proc) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass


def improve_core(state: str, url: str, origin: str, samples: int,
                 pause: float, candidates: str, log=print) -> dict | None:
    if not shutil.which("cloudflared"):
        raise TunnelError("cloudflared is not installed")
    log_path = os.path.join(state, "cloudflared.log")
    colo = cf_edge_colo(log_path)
    ips = cf_edge_ips(log_path) or ["198.41.192.7"]
    current = read_flags(state)
    log(f"tunnel  : {url}" + (f"   (edge {colo})" if colo else ""))
    log(f"origin  : {origin}")
    log(f"baseline: {samples} probes ...")
    base = measure(url, samples, pause, edge_ips=ips)
    bs = stats(base)
    if not bs:
        log("baseline: no successful probe - nothing to compare")
        return None
    label = "current settings" + (f" ({' '.join(current)})" if current else "")
    log(f"  {label:<22} p50 {bs['p50']:6.0f}ms  p95 {bs['p95']:6.0f}ms"
        f"  failures {sum(1 for v in base if v is None)}/{len(base)}")

    if candidates.strip():
        plans = [c.split() for c in candidates.split(";") if c.strip()]
    else:
        plans = default_candidates(current, state)

    winner, win_st = None, bs
    losses: list[str] = []
    for extra in plans:
        text = " ".join(extra)
        if current and extra == current:
            log(f"testing : {text} (already saved; skipping)")
            continue
        probe_log = os.path.join(state, "probe.log")
        try:
            os.unlink(probe_log)
        except OSError:
            pass
        log(f"testing : {text} (throwaway tunnel) ...")
        proc, probe_url = spawn_probe(origin, extra, probe_log)
        if not probe_url:
            stop_proc(proc)
            log("  skipped: the throwaway tunnel did not publish a URL")
            continue
        try:
            vals = measure(probe_url, samples, pause,
                           edge_ips=cf_edge_ips(probe_log) or ips)
        finally:
            stop_proc(proc)
        st = stats(vals)
        if not st:
            log("  skipped: no successful probe")
            continue
        log(f"  {text:<22} p50 {st['p50']:6.0f}ms  p95 {st['p95']:6.0f}ms"
            f"  failures {sum(1 for v in vals if v is None)}/{len(vals)}")
        ok, why = beats(st, bs)
        if ok:
            winner, win_st = extra, st
            bs = st
        else:
            losses.append(f"{text}: {why}")

    if winner:
        gain = (stats(base)["p50"] - win_st["p50"]) / stats(base)["p50"] * 100
        text = " ".join(winner)
        log(f"faster : {text}  ({gain:.0f}% lower p50, p95 "
            f"{win_st['p95']:.0f}ms vs {stats(base)['p95']:.0f}ms)")
        write_flags(state, winner)
        log(f"saved  : {os.path.join(state, 'cloudflared.flags')}")
        return {"winner": winner, "before": stats(base), "after": win_st}
    for line in losses:
        log(f"rejected: {line}")
    log("result : current settings win - flags left as they are")
    return None


# ---------------------------------------------------------------------------
# monitor: probe, heal, tune, draw
# ---------------------------------------------------------------------------
class Monitor:
    def __init__(self, tunnel: Tunnel, args, events: Events,
                 tui: bool = False):
        self.tunnel = tunnel
        self.args = args
        self.events = events
        self.tui = tui
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.samples = deque(maxlen=1800)   # (t, ms, ok, state, local_ms)
        self.interval = max(0.2, args.interval)
        self.ceiling = max(50.0, args.ceiling)
        self.window = max(15.0, args.window)
        self.url = tunnel.url
        self.prober = Prober(self.url, timeout=args.timeout,
                             edge_ips=cf_edge_ips(tunnel.logfile()))
        self.local = Prober(local_base(), timeout=2.0)
        self.fail_streak = 0
        self.local_down = False
        self.last_restart = 0.0
        self.last_heal_note = 0.0
        self.last_tune = self._read_tune_stamp()
        self.tuning = False
        self.activity = ""
        self.started = time.time()
        self.last = Probe(None, 0, False, error="warming")
        self.local_last = Probe(None, 0, False, error="warming")
        self.local_down_note = 0.0

    # -- shared state --------------------------------------------------
    def _read_tune_stamp(self) -> float:
        try:
            return float(read_text(os.path.join(self.tunnel.state,
                                                "last-tune")).strip())
        except (OSError, ValueError):
            return 0.0

    def _write_tune_stamp(self) -> None:
        try:
            atomic_write(os.path.join(self.tunnel.state, "last-tune"),
                         f"{time.time():.0f}\n")
        except OSError:
            pass

    def attach(self) -> None:
        self.prober.close()
        self.url = self.tunnel.url
        self.prober = Prober(self.url, timeout=self.args.timeout,
                             edge_ips=cf_edge_ips(self.tunnel.logfile()))
        self.fail_streak = 0

    def recent(self, seconds: float | None = None):
        now = time.monotonic()
        with self.lock:
            samples = list(self.samples)
        if seconds is None:
            return samples
        return [s for s in samples if now - s[0] <= seconds]

    # -- one probe -----------------------------------------------------
    def probe_once(self) -> None:
        p = self.prober.probe("/health")
        self.last = p
        lp = self.local.probe("/health")
        self.local_last = lp
        now = time.monotonic()
        with self.lock:
            self.samples.append((now, p.ms, p.ok, p.state, lp.ms))

        if p.ok:
            self.fail_streak = 0
        else:
            self.fail_streak += 1
        self.local_down = not lp.ok

        if not self.args.no_heal:
            self._maybe_heal(p, lp)
        if self.args.tune and not self.tuning:
            self._maybe_tune()

    def _maybe_heal(self, p: Probe, lp: Probe) -> None:
        now = time.monotonic()
        if now - self.last_restart < 20:
            return

        if not self.tunnel.alive():
            self.events("tunnel process is gone - restarting")
            self._restart("agent exited")
            return

        if self.fail_streak < 4:
            return
        if not lp.ok:
            if now - self.local_down_note > 60:
                self.events("local app is down - leaving the tunnel alone")
                self.local_down_note = now
            return

        reason = f"{self.fail_streak} failed probes ({p.state})"
        if (self.tunnel.provider == "cloudflare"
                and not has_protocol(self.tunnel.flags)
                and cf_quic_trouble(self.tunnel.logfile())):
            extra = [f for f in read_flags(self.tunnel.state)
                     if not f.startswith("--protocol")]
            extra += ["--protocol", "http2"]
            write_flags(self.tunnel.state, extra)
            self.tunnel.flags = list(extra)
            reason += "; quic unstable - switching to http2"
        self._restart(reason)

    def _restart(self, reason: str) -> None:
        self.last_restart = time.monotonic()
        self.fail_streak = 0
        try:
            self.tunnel.restart(reason)
            self.attach()
            self.events(f"tunnel back: {self.tunnel.url}")
        except TunnelError as exc:
            self.events(f"restart failed: {exc}")

    def _maybe_tune(self) -> None:
        now = time.monotonic()
        if len(self.recent()) < 12:
            return
        if now - self.last_tune < env_num("TUNNEL_TUNE_COOLDOWN", 1800, 60):
            return
        recent = self.recent(60)
        st = stats([s[1] for s in recent if s[2]])
        if not st:
            return
        slow = env_num("TUNNEL_SLOW_MS", 1000, 100)
        if st["p50"] < slow:
            self.slow_streak = 0
            return
        self.slow_streak = getattr(self, "slow_streak", 0) + 1
        if self.slow_streak < 3:
            return
        self.slow_streak = 0
        self.last_tune = now
        self._write_tune_stamp()
        self.tuning = True
        self.activity = "auto-tuning (throwaway probes)"
        self.events(f"latency high (p50 {st['p50']:.0f}ms) - auto-tuning")

        def logline(msg: str) -> None:
            self.events(msg, stdout=False)

        try:
            result = improve_core(
                self.tunnel.state, self.tunnel.url, local_base(),
                int(env_num("TUNNEL_TUNE_SAMPLES", 8, 3)),
                env_num("TUNNEL_TUNE_PAUSE", 0.35, 0.05),
                os.environ.get("TUNNEL_TUNE_CANDIDATES", ""), logline)
            if result and result["winner"]:
                self.events("faster flags found - applying and restarting")
                self._restart("applying faster cloudflared flags")
            else:
                self.events("auto-tune: current settings already fastest")
        except Exception as exc:  # never kill the watchdog for a tune
            self.events(f"auto-tune failed: {exc}")
        finally:
            self.tuning = False
            self.activity = ""

    # -- loops ---------------------------------------------------------
    def probe_loop(self) -> None:
        while not self.stop.is_set():
            tick = time.monotonic()
            try:
                self.probe_once()
            except Exception as exc:
                self.events(f"probe error: {exc}", stdout=False)
            spend = time.monotonic() - tick
            self.stop.wait(max(0.05, self.interval - spend))

    def run_headless(self) -> int:
        while not self.stop.is_set():
            tick = time.monotonic()
            self.probe_once()
            spend = time.monotonic() - tick
            time.sleep(max(0.1, self.interval - spend))
        return 0

    def close(self) -> None:
        self.prober.close()
        self.local.close()

    # -- TUI -----------------------------------------------------------
    def run_tui(self) -> int:
        if not sys.stdout.isatty():
            return self.run_headless()
        thread = threading.Thread(target=self.probe_loop, daemon=True)
        thread.start()
        delay = 1.0 / env_num("TUNNEL_FPS", 12, 2, 30)
        sys.stdout.write(ALT_SCREEN + HIDE_CURSOR)
        sys.stdout.flush()
        try:
            while not self.stop.is_set():
                sys.stdout.write("\033[H" + self.frame() + "\033[J")
                sys.stdout.flush()
                time.sleep(delay)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop.set()
            thread.join(timeout=2)
            sys.stdout.write(SHOW_CURSOR + EXIT_SCREEN)
            sys.stdout.flush()
        self.close()
        self.print_goodbye()
        return 0

    def print_goodbye(self) -> None:
        samples = [s for s in self.recent() if s[1] is not None]
        st = stats([s[1] for s in samples if s[2]])
        print()
        print(f"public URL : {self.tunnel.url}")
        link = quote_link(self.tunnel.url, self.tunnel.token)
        if link:
            print(f"open once  : {link}")
        print("the tunnel keeps running - ./tunnel.py stop ends it")
        if st:
            print(f"last meter : {st['n']} probes  p50 {st['p50']:.0f}ms  "
                  f"p95 {st['p95']:.0f}ms  max {st['max']:.0f}ms")

    # -- frame ---------------------------------------------------------
    def frame(self) -> str:
        width, height = shutil.get_terminal_size((100, 30))
        width = max(40, min(width, 240))
        height = max(12, height)
        now = time.time()
        recent = self.recent()
        good = [s[1] for s in recent if s[1] is not None and s[2]]
        st = stats(good)
        local_ms = self.local_last.ms
        tunnel_ms = self.last.ms
        online = self.last.ok
        failures = sum(1 for s in recent[-60:] if not s[2])

        if self.tuning:
            state_txt, state_col = "TUNING", YELLOW
        elif not recent:
            state_txt, state_col = "WARMING", YELLOW
        elif online:
            state_txt, state_col = "ONLINE", GREEN
        else:
            state_txt, state_col = "OFFLINE", RED

        edge = cf_edge_colo(self.tunnel.logfile()) if self.tunnel.provider == "cloudflare" else ""
        age = int(now - self.started)
        clock = time.strftime("%H:%M:%S")

        lines: list[str] = []
        prefix = " MT5 TUNNEL  \u25cf "
        plain = prefix + state_txt + f"  {self.tunnel.provider or '?'}"
        if edge:
            plain += f"  edge {edge}"
        room = max(1, width - len(clock) - 1)
        plain = fit(plain, room)
        if plain.startswith(prefix + state_txt):
            tail = plain[len(prefix + state_txt):]
            head = prefix + state_col + state_txt + RESET + tail
        else:
            head = plain
        pad = max(1, width - len(plain) - len(clock))
        lines.append(head + " " * pad + DIM + clock + RESET)
        lines.append(fit(f" link    {self.tunnel.url or '(waiting for provider)'}", width))
        link = quote_link(self.tunnel.url, self.tunnel.token)
        if link:
            if len(" open    " + link) <= width:
                lines.append(f" open    {link}")
            else:
                lines.append(fit(f" open    {self.tunnel.url}/?token={self.tunnel.token[:10]}\u2026"
                                 f"  (./tunnel.py status shows it)", width))
        else:
            lines.append(" open    (no token - anonymous access)")

        def ms(v):
            return "  down" if v is None else f"{v:6.0f}ms"

        line4 = (f" probe   tunnel {ms(tunnel_ms)}   local {ms(local_ms)}   "
                 f"p50 {(st['p50'] if st else 0):5.0f}ms   "
                 f"p95 {(st['p95'] if st else 0):5.0f}ms   "
                 f"fails {failures:2d}   up {age // 60:02d}:{age % 60:02d}")
        if self.activity:
            line4 = fit(line4 + "   " + self.activity, width)
        lines.append(fit(line4, width))
        lines.append("")

        graph_rows = height - len(lines) - 4
        if graph_rows < 4:
            graph_rows = 4
        inner = width - 2
        lines.append(DIM + "\u250c" + "\u2500" * inner + "\u2510" + RESET)
        for row in self._graph_rows(graph_rows, inner, now):
            lines.append(DIM + "\u2502" + RESET + row + DIM + "\u2502" + RESET)
        lines.append(DIM + "\u2514" + "\u2500" * inner + "\u2518" + RESET)
        axis = f" 0ms{' ' * max(1, inner - 12 - len(str(int(self.ceiling))))}" \
               f"{int(self.ceiling)}ms"
        lines.append(DIM + fit(axis, width) + RESET)
        hint = " Ctrl-C stops this view (tunnel keeps running)   ./tunnel.py stop ends it"
        if self.tuning:
            hint = " auto-tune is measuring throwaway tunnels - the live link is untouched"
        lines.append(DIM + fit(hint, width) + RESET)
        return "\n".join(lines[:height])

    def _graph_rows(self, rows: int, width: int, now: float) -> list[str]:
        data = [[0] * width for _ in range(rows)]
        grid = [[0] * width for _ in range(rows)]
        fail = [[0] * width for _ in range(rows)]
        dots_w = width * 2
        dots_h = rows * 4
        top = 1
        bottom = dots_h - 2

        def put(canvas, x, y):
            if 0 <= x < dots_w and 0 <= y < dots_h:
                canvas[y // 4][x // 2] |= BRAILLE_BITS[x % 2][y % 4]

        # dim dotted grid at 25/50/75%
        for frac in (0.25, 0.5, 0.75):
            y = int(top + (bottom - top) * frac)
            for x in range(0, dots_w, 3):
                put(grid, x, y)
        for x in range(0, dots_w, 24):
            put(grid, x, top)
            put(grid, x, bottom)

        samples = [s for s in self.recent(self.window)]
        pts = []
        for t, ms, ok, _state, _local in samples:
            if now - t > self.window:
                continue
            x = (1.0 - (now - t) / self.window) * (dots_w - 1)
            if ms is None or not ok:
                pts.append((x, None))
                continue
            val = max(0.0, min(ms, self.ceiling))
            y = bottom - (val / self.ceiling) * (bottom - top)
            pts.append((x, y))

        prev = None
        for x, y in pts:
            if y is None:
                # red tick for a failed probe, and break the waveform
                cx = max(0, min(dots_w - 1, int(x)))
                for dy in (0, 1, 2):
                    put(fail, cx, bottom - dy)
                prev = None
                continue
            if prev is not None:
                x0, y0 = prev
                if x > x0:
                    steps = max(1, int(x - x0))
                    # cosine easing makes the line a smooth oscillating wave
                    last = (x0, y0)
                    for i in range(1, steps + 1):
                        u = i / steps
                        xx = x0 + (x - x0) * u
                        ease = 0.5 - 0.5 * math.cos(math.pi * u)
                        yy = y0 + (y - y0) * ease
                        cx, cy = int(round(xx)), int(round(yy))
                        _line(put, data, last[0], last[1], cx, cy)
                        last = (cx, cy)
            else:
                put(data, int(round(x)), int(round(y)))
            prev = (x, y)

        if len(pts) < 2 and not any(f for f in fail):
            # warm-up: a decorative green sine wave so the panel is alive
            phase = now * 2.2
            mid = (top + bottom) / 2
            amp = (bottom - top) * 0.18
            last = None
            for x in range(0, dots_w, 2):
                y = int(mid + math.sin(x / max(8, dots_w / 7) + phase) * amp)
                if last:
                    _line(put, data, last[0], last[1], x, y)
                last = (x, y)

        out = []
        for cy in range(rows):
            parts = []
            for cx in range(width):
                d = data[cy][cx]
                f = fail[cy][cx]
                g = grid[cy][cx]
                if f:
                    parts.append(RED + chr(0x2800 + f) + RESET)
                elif d:
                    parts.append(BRIGHT + chr(0x2800 + d) + RESET)
                elif g:
                    parts.append(DIM + chr(0x2800 + g) + RESET)
                else:
                    parts.append(" ")
            out.append("".join(parts))
        return out


def _line(put, canvas, x0, y0, x1, y1):
    x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    while True:
        put(canvas, x0, y0)
        if x0 == x1 and y0 == y1:
            break
        err2 = 2 * err
        if err2 > -dy:
            err -= dy
            x0 += sx
        if err2 < dx:
            err += dx
            y0 += sy


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
def cmd_start(args, token: str) -> int:
    preflight(local_base(), token)
    events = Events(args.state, quiet=args.quiet)
    tunnel = Tunnel(args.state, args.provider, token, events)
    url = tunnel.ensure()
    print()
    print(f"provider   : {tunnel.provider}")
    print(f"public URL : {url}")
    link = quote_link(url, token)
    if link:
        print(f"open once  : {link}")
        print("             (the token is kept out of history after the redirect")
        print("              and stored as an HttpOnly cookie)")
    print()
    print("the tunnel runs in the background; ./tunnel.py shows the link and wave")
    print("./tunnel.py stop   ends it")
    return 0


def build_monitor(args, token: str, tui: bool) -> Monitor:
    events = Events(args.state, quiet=args.quiet, stdout=not tui)
    tunnel = Tunnel(args.state, args.provider, token, events)
    url = tunnel.ensure()
    if not tui:
        print(f"tunnel : {url}")
        if token:
            print(f"open   : {quote_link(url, token)}")
    monitor = Monitor(tunnel, args, events, tui=tui)
    monitor.attach()
    return monitor


def cmd_run(args, token: str) -> int:
    if not args.plain and sys.stdout.isatty():
        preflight(local_base(), token)
        monitor = build_monitor(args, token, tui=True)
        return monitor.run_tui()
    # No terminal: start, print the link once, return (run.sh uses supervise).
    return cmd_start(args, token)


def cmd_watch(args, token: str) -> int:
    if not args.plain and sys.stdout.isatty():
        monitor = build_monitor(args, token, tui=True)
        return monitor.run_tui()
    monitor = build_monitor(args, token, tui=False)
    try:
        return monitor.run_headless()
    finally:
        monitor.close()


def cmd_supervise(args, token: str) -> int:
    events = Events(args.state, quiet=args.quiet)
    atomic_write(os.path.join(args.state, "supervisor.pid"),
                 f"{os.getpid()}\n")
    stop = threading.Event()

    def _term(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)

    try:
        preflight(local_base(), token)
        tunnel = Tunnel(args.state, args.provider, token, events)
        while not stop.is_set():
            try:
                url = tunnel.ensure()
                break
            except TunnelError as exc:
                events(f"tunnel start failed: {exc}")
                events("retrying in 15 s")
                stop.wait(15)
        else:
            return 0
        events(f"tunnel up ({tunnel.provider}): {url}")
        link = quote_link(url, token)
        if link:
            events(f"open once: {link}")
        monitor = Monitor(tunnel, args, events, tui=False)
        monitor.attach()
        try:
            while not stop.is_set():
                tick = time.monotonic()
                monitor.probe_once()
                spend = time.monotonic() - tick
                stop.wait(max(0.1, monitor.interval - spend))
        finally:
            monitor.close()
    finally:
        try:
            os.unlink(os.path.join(args.state, "supervisor.pid"))
        except OSError:
            pass
    return 0


def cmd_improve(args, token: str) -> int:
    events = Events(args.state, quiet=args.quiet)
    tunnel = Tunnel(args.state, args.provider, token, events)
    provider, discovered = tunnel.discover()
    url = args.url or discovered
    if not url:
        raise SystemExit("no tunnel is running - ./tunnel.py first")
    origin = args.origin or local_base()
    result = improve_core(args.state, url, origin, args.samples, args.pause,
                          args.candidates)
    if result and result["winner"] and args.apply:
        tunnel.provider = tunnel.provider or provider or "cloudflare"
        tunnel.url = url
        new_url = tunnel.restart("applying faster flags")
        print()
        print(f"restarted: {new_url}")
        print(f"open once: {quote_link(new_url, token) or '(no token)'}")
    elif result:
        print("apply  : ./tunnel.py stop && ./tunnel.py start   (new URL, same app)")
    return 0


def cmd_status(args, token: str) -> int:
    tunnel = Tunnel(args.state, args.provider, token,
                    Events(args.state, stdout=False))
    provider, url = tunnel.discover()
    pid = tunnel.pid(provider) if provider else 0
    supervisor = read_pid(os.path.join(args.state, "supervisor.pid"))
    payload = {
        "provider": provider,
        "url": url,
        "open": quote_link(url, token) if url else "",
        "pid": pid,
        "alive": bool(provider and pid_alive(pid)),
        "supervisor": supervisor if pid_alive(supervisor) else 0,
        "token": bool(token),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    if provider:
        print(f"{provider:<10}: {url or '(no URL yet)'}  pid {pid}"
              f"  {'alive' if payload['alive'] else 'stale'}")
    else:
        print("tunnel    : not running")
    other = "ngrok" if provider == "cloudflare" else "cloudflare"
    other_url = tunnel.current_url(other) if tunnel.alive(other) else ""
    if other_url:
        print(f"{other:<10}: {other_url}  pid {tunnel.pid(other)}")
    print(f"supervisor: {'pid ' + str(payload['supervisor']) if payload['supervisor'] else 'not running'}")
    if payload["open"]:
        print(f"open once : {payload['open']}")
    return 0


def cmd_stop(args, token: str) -> int:
    tunnel = Tunnel(args.state, args.provider, token,
                    Events(args.state, quiet=args.quiet, stdout=not args.quiet))
    tunnel.stop()
    if not args.quiet:
        print("stopped the tunnel supervisor and tunnels launched by tunnel.py")
    return 0


# ---------------------------------------------------------------------------
# cli
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="tunnel.py", description=__doc__.splitlines()[0])
    ap.add_argument("--state-dir", dest="state", default=state_dir_default())
    sub = ap.add_subparsers(dest="cmd")

    def add_common(p, tune=True):
        p.add_argument("--provider", choices=("auto", "cloudflare", "ngrok"),
                       default=os.environ.get("MT5_TUNNEL_PROVIDER", "auto"))
        p.add_argument("--interval", type=float,
                       default=env_num("TUNNEL_PING_INTERVAL", 1.0, 0.2))
        p.add_argument("--ceiling", type=float,
                       default=env_num("TUNNEL_GRAPH_CEILING", 1200, 50))
        p.add_argument("--window", type=float,
                       default=env_num("TUNNEL_GRAPH_WINDOW", 50, 15))
        p.add_argument("--timeout", type=float, default=8.0)
        p.add_argument("--plain", action="store_true")
        p.add_argument("--quiet", action="store_true")
        p.add_argument("--no-heal", action="store_true")
        if tune:
            p.add_argument("--no-tune", dest="tune", action="store_false",
                           default=True)
        else:
            p.set_defaults(tune=False)

    add_common(sub.add_parser("run", help="start + live green wave"))
    add_common(sub.add_parser("start", help="start and print the link"))
    add_common(sub.add_parser("supervise", help="headless watchdog"))
    add_common(sub.add_parser("watch", help="live green wave"))

    imp = sub.add_parser("improve", help="measure and keep faster flags")
    imp.add_argument("--url", default="")
    imp.add_argument("--origin", default="")
    imp.add_argument("--samples", type=int,
                     default=int(env_num("TUNNEL_TUNE_SAMPLES", 8, 3)))
    imp.add_argument("--pause", type=float,
                     default=env_num("TUNNEL_TUNE_PAUSE", 0.4, 0.05))
    imp.add_argument("--candidates", default="")
    imp.add_argument("--apply", action="store_true")
    imp.add_argument("--provider", choices=("auto", "cloudflare", "ngrok"),
                     default=os.environ.get("MT5_TUNNEL_PROVIDER", "auto"))
    imp.add_argument("--quiet", action="store_true")

    st = sub.add_parser("status", help="what is running")
    st.add_argument("--json", action="store_true")
    st.add_argument("--provider", choices=("auto", "cloudflare", "ngrok"),
                    default=os.environ.get("MT5_TUNNEL_PROVIDER", "auto"))
    st.add_argument("--quiet", action="store_true")

    sp = sub.add_parser("stop", help="stop supervisor and tunnel")
    sp.add_argument("--provider", choices=("auto", "cloudflare", "ngrok"),
                    default=os.environ.get("MT5_TUNNEL_PROVIDER", "auto"))
    sp.add_argument("--quiet", action="store_true")
    return ap


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    aliases = {"latency": "watch", "monitor": "watch", "tune": "improve",
               "auto": "run", "cloudflare": "run", "ngrok": "run"}
    if not argv:
        argv = ["run"]
    elif argv[0] in aliases:
        cmd = aliases[argv[0]]
        argv = [cmd] + (["--provider", argv[0]] if argv[0] in
                        ("cloudflare", "ngrok") else []) + argv[1:]

    ap = build_parser()
    args = ap.parse_args(argv)
    cmd = args.cmd or "run"
    token = load_token()

    if cmd == "run":
        return cmd_run(args, token)
    if cmd == "start":
        return cmd_start(args, token)
    if cmd == "watch":
        return cmd_watch(args, token)
    if cmd == "supervise":
        return cmd_supervise(args, token)
    if cmd == "improve":
        return cmd_improve(args, token)
    if cmd == "status":
        return cmd_status(args, token)
    if cmd == "stop":
        return cmd_stop(args, token)
    ap.error(f"unknown command {cmd}")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
