#!/usr/bin/env python3
"""Live tunnel latency meter and tuner, driven by tunnel.sh.

    python3 tunnel_latency.py watch   [--url URL] [--local URL] [--interval S]
    python3 tunnel_latency.py improve [--url URL] [--samples N] [--apply]

`watch` probes the public URL once per interval and prints one line per
probe: round-trip time through Cloudflare, the same request against the
local app, and a rolling p50/p95 so a slow phase is visible while it
happens.  `improve` measures the live tunnel, starts a throwaway second
tunnel with a candidate cloudflared setting, measures that too, and keeps
the winner in <state>/cloudflared.flags - tunnel.sh appends those flags
on the next start.

Only stdlib; no dependency on the app's virtualenv.
"""

from __future__ import annotations

import argparse
import http.client
import os
import re
import shutil
import socket
import ssl
import statistics
import subprocess
import sys
import time
from urllib.parse import urlparse

UA = "mt5-tunnel-latency/1.0"
TRY_CF = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
SSL_CTX = ssl.create_default_context()


# --------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------
def state_dir_default() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.environ.get("TUNNEL_STATE_DIR") or os.path.join(here, "data", "tunnel")


def url_from_text(text: str) -> str:
    hits = TRY_CF.findall(text or "")
    return hits[-1] if hits else ""


def discover_url(state: str) -> str:
    """The public URL of the running tunnel, from its log or ngrok's API."""
    for name in ("cloudflared.log", "probe.log"):
        path = os.path.join(state, name)
        try:
            with open(path, "r", errors="replace") as fh:
                url = url_from_text(fh.read())
        except OSError:
            continue
        if url:
            return url
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 4040, timeout=1)
        conn.request("GET", "/api/tunnels")
        body = conn.getresponse().read().decode("utf-8", "replace")
        conn.close()
        m = re.search(r'"public_url":"(https:[^"]+)"', body)
        if m:
            return m.group(1)
    except OSError:
        pass
    return ""


def edge_colo(state: str) -> str:
    try:
        with open(os.path.join(state, "cloudflared.log"), "r", errors="replace") as fh:
            cols = re.findall(r"location=([a-z]{3}\d{2})", fh.read())
    except OSError:
        return ""
    return cols[-1] if cols else ""


def edge_ips(state: str) -> list:
    """Edge anycast IPs the live cloudflared is connected to."""
    try:
        with open(os.path.join(state, "cloudflared.log"), "r", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return []
    ips = []
    for ip in re.findall(r'"ip":"([0-9a-fA-F:.]+)"', text):
        if ip not in ips:
            ips.append(ip)
    return ips


# --------------------------------------------------------------------------
# probing
# --------------------------------------------------------------------------
class Probe:
    __slots__ = ("ms", "status", "reused", "error", "bytes")

    def __init__(self, ms, status, reused, error="", size=0):
        self.ms = ms
        self.status = status
        self.reused = reused
        self.error = error
        self.bytes = size

    @property
    def ok(self) -> bool:
        return self.error == "" and 200 <= self.status < 400


class Prober:
    """One keep-alive connection, the way a phone keeps the panel open.

    With ``edge_ips`` the TCP connection goes straight to a Cloudflare edge
    IP and TLS still carries the tunnel hostname as SNI - the edge routes by
    Host header, so a just-created quick tunnel can be measured before the
    local resolver knows its name.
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
                (self.edge_ips[self._ip_idx], self.port), timeout=self.timeout)
            sock = SSL_CTX.wrap_socket(raw, server_hostname=self.host)
            conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=SSL_CTX)
            conn.sock = sock
            return conn
        if self.scheme == "https":
            return http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=SSL_CTX)
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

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
            body = resp.read()
            ms = (time.perf_counter() - t0) * 1000
            if resp.will_close:
                self.close()
            return Probe(ms, resp.status, reused, size=len(body))
        except (OSError, http.client.HTTPException) as exc:
            self.close()
            return Probe(None, 0, reused, error=type(exc).__name__)


def stats(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    p50 = statistics.median(vals)
    idx = min(len(vals) - 1, int(round(0.95 * (len(vals) - 1))))
    return {
        "n": len(vals), "min": vals[0], "p50": p50,
        "p95": vals[idx], "max": vals[-1],
        "avg": statistics.fmean(vals),
    }


def measure(url: str, samples: int, interval: float, fresh: bool = False,
            edge_ips=None):
    """Probe times after one warm-up request (the TLS handshake is not the
    steady-state number a click pays, and it swamps a short sample)."""
    prober = Prober(url, edge_ips=edge_ips)
    out = []
    try:
        # a brand-new quick-tunnel hostname takes a few seconds to resolve
        # and route; probe until it answers, then start timing
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            first = prober.probe(fresh=True)
            if first.ok:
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


# --------------------------------------------------------------------------
# watch
# --------------------------------------------------------------------------
def bar(ms: float, ceiling: float = 600.0, width: int = 18) -> str:
    filled = int(round(min(ms, ceiling) / ceiling * width))
    return "#" * max(filled, 1) + "-" * (width - max(filled, 1))


def fmt_ms(ms) -> str:
    return "   down" if ms is None else f"{ms:6.0f}ms"


def watch(args) -> int:
    url = args.url or discover_url(args.state_dir)
    if not url:
        print("no tunnel URL found - start ./tunnel.sh first", file=sys.stderr)
        return 2
    local = args.local or os.environ.get("MT5_LOCAL_BASE", "")
    if not local:
        host = os.environ.get("MT5_WEB_HOST", "127.0.0.1")
        port = os.environ.get("MT5_WEB_PORT", "8000")
        local = f"http://{host}:{port}"
    prober = Prober(url, timeout=args.timeout)
    local_prober = Prober(local, timeout=2.0)
    colo = edge_colo(args.state_dir)
    pidfile = os.path.join(args.state_dir, "cloudflared.pid")
    if not os.path.exists(pidfile):
        pidfile = os.path.join(args.state_dir, "ngrok.pid")

    def tunnel_pid():
        try:
            with open(pidfile) as fh:
                return int(fh.read().strip() or 0)
        except (OSError, ValueError):
            return 0

    print()
    print(f"tunnel : {url}" + (f"   (edge {colo})" if colo else ""))
    print(f"local  : {local}")
    print("latency of one request per second through the tunnel; Ctrl-C stops")
    print("the meter" + (", the tunnel keeps running" if args.keep else "") + ".")
    print()
    print(f"{'time':8} {'tunnel':>8}  {'local':>7}  {'p50':>6} {'p95':>6}  "
          f"{'state':>9}  graph (0-{args.ceiling:.0f}ms)")
    seen = []
    fails = 0
    streak = 0
    stop_at = time.time() + args.seconds if args.seconds else 0
    try:
        while True:
            tick = time.monotonic()
            p = prober.probe()
            lp = local_prober.probe() if p.ms is not None else Probe(None, 0, False)
            seen.append(p.ms)
            if p.ok:
                streak = 0
            else:
                streak += 1
                fails += 1
            recent = stats(seen[-30:])
            spend = time.monotonic() - tick
            state = "ok" if p.ok else (p.error or str(p.status))
            print(f"{time.strftime('%H:%M:%S')} {fmt_ms(p.ms):>8}  "
                  f"{fmt_ms(lp.ms):>7}  "
                  f"{(recent['p50'] if recent else 0):6.0f} "
                  f"{(recent['p95'] if recent else 0):6.0f}  "
                  f"{state:>9}  "
                  f"{bar(p.ms) if p.ms is not None else '-' * 18}",
                  flush=True)
            if tunnel_pid() and not _alive(tunnel_pid()):
                print("\ntunnel process is gone - stopping the meter "
                      "(./tunnel.sh to start a new one)")
                break
            if args.count and len(seen) >= args.count:
                break
            if args.seconds and time.time() >= stop_at:
                break
            if streak >= 30:
                print("\n30 failed probes in a row - stopping the meter")
                break
            time.sleep(max(0.05, args.interval - spend))
    except KeyboardInterrupt:
        pass
    finally:
        prober.close()
        local_prober.close()
    st = stats(seen)
    print()
    if st:
        print(f"summary: {st['n']} probes  min {st['min']:.0f}ms  "
              f"p50 {st['p50']:.0f}ms  p95 {st['p95']:.0f}ms  "
              f"max {st['max']:.0f}ms  failures {fails}")
    else:
        print("summary: no successful probe")
    return 0


def _alive(pid: int) -> bool:
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# --------------------------------------------------------------------------
# improve
# --------------------------------------------------------------------------
def _read_log(path: str) -> str:
    try:
        with open(path, "r", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def spawn_probe(origin: str, extra, log_path: str):
    proc = subprocess.Popen(
        ["cloudflared", "tunnel", "--url", origin, "--no-autoupdate",
         "--logfile", log_path, *extra],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL)
    url = ""
    for _ in range(120):
        time.sleep(0.25)
        url = url_from_text(_read_log(log_path))
        if url:
            break
        if proc.poll() is not None:
            break
    return proc, url


def stop(proc):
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


def improve(args) -> int:
    state = args.state_dir
    url = args.url or discover_url(state)
    if not url:
        print("no tunnel URL found - start ./tunnel.sh first", file=sys.stderr)
        return 2
    if not shutil.which("cloudflared"):
        print("cloudflared is not installed", file=sys.stderr)
        return 2
    origin = args.origin or default_origin()
    colo = edge_colo(state)

    print(f"tunnel  : {url}" + (f"   (edge {colo})" if colo else ""))
    print(f"origin  : {origin}")
    current = read_flags(state)
    label_now = "current settings" + (f" ({' '.join(current)})" if current else "")
    ips = edge_ips(state) or ["198.41.192.7"]
    print(f"baseline: {args.samples} probes ...")
    base = measure(url, args.samples, args.pause, edge_ips=ips)
    bs = stats(base)
    print(f"  {label_now:<22} p50 {bs['p50']:6.0f}ms  p95 {bs['p95']:6.0f}ms"
          f"  failures {sum(1 for v in base if v is None)}/{len(base)}")

    candidates = []
    if args.candidates:
        candidates = [c.split() for c in args.candidates.split(";") if c.strip()]
    else:
        candidates = [["--edge-ip-version", "4"]]
        v6 = _has_ipv6("region1.v2.argotunnel.com")
        if v6:
            candidates.append(["--edge-ip-version", "6"])

    winner, win_st = None, bs
    losses = []
    for extra in candidates:
        label = " ".join(extra)
        if current and extra == current:
            print(f"testing : {label} (already saved; skipping)")
            continue
        log_path = os.path.join(state, "probe.log")
        try:
            os.unlink(log_path)
        except OSError:
            pass
        print(f"testing : {label} (throwaway tunnel) ...")
        proc, probe_url = spawn_probe(origin, extra, log_path)
        if not probe_url:
            stop(proc)
            print("  skipped: the throwaway tunnel did not publish a URL")
            continue
        try:
            vals = measure(probe_url, args.samples, args.pause, edge_ips=ips)
        finally:
            stop(proc)
        st = stats(vals)
        if not st:
            print("  skipped: no successful probe")
            continue
        print(f"  {label:<22} p50 {st['p50']:6.0f}ms  p95 {st['p95']:6.0f}ms"
              f"  failures {sum(1 for v in vals if v is None)}/{len(vals)}")
        ok, why = beats(st, bs)
        if ok:
            winner, win_st = extra, st
            bs = st          # the next candidate must beat this one
        else:
            losses.append(f"{label}: {why}")

    print()
    if winner:
        gain = (stats(base)["p50"] - win_st["p50"]) / stats(base)["p50"] * 100
        flags = " ".join(winner)
        print(f"faster : {flags}  ({gain:.0f}% lower p50, p95 "
              f"{win_st['p95']:.0f}ms vs {stats(base)['p95']:.0f}ms)")
        write_flags(state, winner)
        print(f"saved  : {os.path.join(state, 'cloudflared.flags')}")
        print("apply  : ./tunnel.sh stop && ./tunnel.sh   (new URL, same app)")
        if args.apply:
            subprocess.call([os.path.join(os.path.dirname(__file__), "tunnel.sh"),
                             "stop"])
            print("tunnel stopped - run ./tunnel.sh to start it with the new flags")
        return 0
    for line in losses:
        print(f"rejected: {line}")
    print("result : current settings win - flags left as they are")
    print(f"note   : p50 needs 10% and p95 must not regress; app time is separate")
    print("         (`./tunnel.sh latency` shows tunnel and local side by side)")
    return 0


def beats(cand, base):
    """A candidate has to be clearly faster, not just lucky on one probe."""
    if not base or not cand:
        return False, "no data"
    if cand["p50"] > base["p50"] * 0.90:
        return False, f"p50 {cand['p50']:.0f}ms not 10% under {base['p50']:.0f}ms"
    if cand["p95"] > max(base["p95"] * 1.5, base["p95"] + 250):
        return False, f"p95 {cand['p95']:.0f}ms worse than {base['p95']:.0f}ms"
    return True, ""


def default_origin() -> str:
    host = os.environ.get("MT5_WEB_HOST", "127.0.0.1")
    port = os.environ.get("MT5_WEB_PORT", "8000")
    return f"http://{host}:{port}"


def read_flags(state: str):
    path = os.path.join(state, "cloudflared.flags")
    try:
        with open(path) as fh:
            lines = [ln.strip() for ln in fh if ln.strip()
                     and not ln.lstrip().startswith("#")]
    except OSError:
        return []
    return lines[0].split() if lines else []


def write_flags(state: str, extra) -> None:
    path = os.path.join(state, "cloudflared.flags")
    try:
        os.makedirs(state, exist_ok=True)
        with open(path, "w") as fh:
            fh.write("# appended to cloudflared quick-tunnel args by tunnel.sh\n")
            if extra:
                fh.write(" ".join(extra) + "\n")
    except OSError as exc:
        print(f"could not write {path}: {exc}", file=sys.stderr)


def _has_ipv6(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_INET6)
    except OSError:
        return False
    return bool(infos)


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state-dir", default=state_dir_default())
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("watch", help="live latency of the tunnel")
    w.add_argument("--url", default="")
    w.add_argument("--local", default="")
    w.add_argument("--interval", type=float, default=1.0)
    w.add_argument("--count", type=int, default=0)
    w.add_argument("--seconds", type=float, default=0)
    w.add_argument("--timeout", type=float, default=8.0)
    w.add_argument("--ceiling", type=float, default=600.0)
    w.add_argument("--keep", action="store_true",
                   help="the tunnel outlives the meter (Ctrl-C note)")

    i = sub.add_parser("improve", help="measure and pick faster cloudflared flags")
    i.add_argument("--url", default="")
    i.add_argument("--origin", default="")
    i.add_argument("--samples", type=int, default=8)
    i.add_argument("--pause", type=float, default=0.4)
    i.add_argument("--candidates", default="",
                   help="semicolon separated flag sets to test")
    i.add_argument("--apply", action="store_true",
                   help="stop the running tunnel after saving the flags")

    args = ap.parse_args(argv)
    if args.cmd == "watch":
        return watch(args)
    return improve(args)


if __name__ == "__main__":
    sys.exit(main())
