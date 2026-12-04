"""Bounded, private IPFIX aggregate API. No raw destination or flow logging."""

from collections import Counter, deque
from datetime import datetime, timezone
from hashlib import blake2b
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
from pathlib import Path
from threading import Lock, Thread
import hmac
import json
import os
import signal
import subprocess
import time
import urllib.request

WINDOW = 60
SETTLE = 60
HORIZON = WINDOW + SETTLE
RETENTION = 300
MAX_RECORDS = 100000
MAX_CLIENTS = 4096
MAX_LINE = 16384
EXPORT_TIMEOUT = 90
IDENTITY_GAP = 0.1
LATE_GAP = 0.05
GAP_FLOOR = 0.1  # Mbit/s. A gap rule applies only above this rate.
ROUTER_INTERFACE = 0
METRICS_URL = "http://127.0.0.1:8081/metrics"
METRICS_PERIOD = 10
METRICS_FAILURES = 3
UPTIME_WRAP_MS = 2**32
PACKET_METRICS = ("goflow2_flow_traffic_packets_total",)
FAULT_METRICS = (
    "goflow2_flow_process_nf_errors_total",
    "goflow2_flow_decoder_error_total",
    "goflow2_flow_dropped_packets_total",
)
VLAN_SUBNETS = {
    "1": ip_network("192.168.88.0/24"),
    "100": ip_network("192.168.100.0/24"),
    "200": ip_network("192.168.200.0/24"),
    "300": ip_network("192.168.30.0/24"),
    "400": ip_network("192.168.40.0/24"),
}


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def metric_sums(text):
    """Return the sum of all label sets for each metric name in Prometheus text."""
    sums = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.rsplit(None, 1)
        if len(parts) != 2:
            continue
        name = parts[0].split("{", 1)[0].strip()
        try:
            value = float(parts[1])
        except ValueError:
            continue
        if value != value:
            continue
        sums[name] = sums.get(name, 0.0) + value
    return sums


def _number(flow, key):
    """Return an integer field, or None if the decoder omits it, or sets null or an empty string."""
    value = flow.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("invalid number")
    return int(value)


def _client_address(value, subnet):
    """Return a usable client address as text, or None."""
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = ip_address(value)
    except ValueError:
        return None
    if parsed.version == 4:
        return str(parsed) if parsed in subnet else None
    if parsed.is_unspecified or parsed.is_link_local or parsed.is_multicast:
        return None
    return str(parsed)


def flow_times(flow, now):
    """Return (start, end) in seconds. Raise ValueError if the record has no usable time."""
    start_ms = _number(flow, "flow_start_ms")
    end_ms = _number(flow, "flow_end_ms")
    if start_ms and end_ms:
        start, end = start_ms / 1000, end_ms / 1000
        duration = end - start
    else:
        init = _number(flow, "system_init_ms")
        start_up = _number(flow, "flow_start_uptime_ms")
        end_up = _number(flow, "flow_end_uptime_ms")
        if not init or start_up is None or end_up is None:
            raise ValueError("no flow time")
        end_ms = init + end_up
        # The uptime counter is 32 bit. Pick the wrap that puts the end nearest to now.
        end_ms += round((now * 1000 - end_ms) / UPTIME_WRAP_MS) * UPTIME_WRAP_MS
        end = end_ms / 1000
        duration = ((end_up - start_up) % UPTIME_WRAP_MS) / 1000
    if not 0 <= duration <= RETENTION or end > now + 30 or end < now - RETENTION:
        raise ValueError("invalid time interval")
    duration = max(duration, 1.0)
    return end - duration, end


class Aggregator:
    def __init__(self, mapping, validated=False, started=None):
        self.wan = mapping.get("wan")
        self.vlans = mapping.get("vlans", {})
        self.containers = set(mapping.get("containers", []))
        self.validated = validated
        self.started = time.time() if started is None else started
        self.rows = deque()  # (received, start, end, count, direction, vlan, client, key, unmapped_interface)
        self.keys = set()
        self.clients = Counter()
        self.last_export = None
        self.last_sample = None
        self.last_fault = None
        self.errors = 0
        self.lock = Lock()
        self.decoder = None

    def note_export(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self.last_export = now

    def note_fault(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self.last_fault = now

    def ingest(self, raw, now=None):
        now = time.time() if now is None else now
        if len(raw) > MAX_LINE:
            self._error(now)
            return
        try:
            flow = json.loads(raw)
            if flow.get("type") != "IPFIX":
                raise ValueError("unsupported protocol")
            if int(flow.get("sampling_rate", 1)) not in (0, 1):
                raise ValueError("sampled export")
            count = int(flow["bytes"])
            if count < 0:
                raise ValueError("invalid byte count")
            start, end = flow_times(flow, now)
            ingress = int(flow["in_if"])
            egress = int(flow["out_if"])
            if not isinstance(self.wan, int):
                raise ValueError("WAN interface mapping absent")
            if ingress == self.wan and egress != self.wan:
                direction, lan_if = "download", egress
                candidates = (flow.get("post_nat_dst_addr"), flow.get("dst_addr"))
            elif egress == self.wan and ingress != self.wan:
                direction, lan_if = "upload", ingress
                candidates = (flow.get("src_addr"), flow.get("post_nat_src_addr"))
            else:
                # Local routed traffic, or IPv6 link traffic that stays on the WAN interface.
                direction = None
            vlan = next((name for name, index in self.vlans.items() if index == lan_if and isinstance(index, int)), None) if direction else None
            # A repeated decoder row must not inflate the aggregate.
            flow.pop("time_received_ns", None)
            key = blake2b(json.dumps(flow, sort_keys=True).encode(), digest_size=16).digest()
        except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, json.JSONDecodeError):
            self._error(now)
            return
        with self.lock:
            self.last_export = now
            if direction is None:
                return  # this traffic is outside the measurement
            client = None
            if vlan:
                for candidate in candidates:
                    client = _client_address(candidate, VLAN_SUBNETS[vlan])
                    if client:
                        break
            self._prune(now)
            self.last_sample = end if self.last_sample is None else max(self.last_sample, end)
            if key in self.keys:
                return
            if len(self.rows) >= MAX_RECORDS:
                self.last_fault = now
                return
            if client and client not in self.clients and len(self.clients) >= MAX_CLIENTS:
                client = None
                self.last_fault = now
            if client:
                self.clients[client] += 1
            self.keys.add(key)
            unmapped = lan_if if vlan is None and lan_if != ROUTER_INTERFACE and lan_if not in self.containers else None
            self.rows.append((now, start, end, count, direction, vlan, client, key, unmapped))

    def _error(self, now):
        with self.lock:
            self.errors += 1
            self.last_fault = now

    def _prune(self, now):
        while self.rows and self.rows[0][0] < now - RETENTION:
            _, _, _, _, _, _, client, key, _ = self.rows.popleft()
            self.keys.discard(key)
            if client:
                self.clients[client] -= 1
                if self.clients[client] <= 0:
                    del self.clients[client]

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self._prune(now)
            window_start, window_end = now - HORIZON, now - SETTLE
            totals = {v: {"download": 0.0, "upload": 0.0} for v in VLAN_SUBNETS}
            clients = {}
            unattributed = {"download": 0.0, "upload": 0.0}
            vlan_bits = 0.0
            anonymous_bits = 0.0
            total_bits = late_bits = unmapped_bits = 0.0
            max_lag = None
            unmapped_ids = set()
            for received, start, end, count, direction, vlan, client, _key, unmapped in self.rows:
                overlap = max(0.0, min(end, window_end) - max(start, window_start))
                if overlap <= 0:
                    continue
                bits_per_second = count * 8 * overlap / (end - start) / WINDOW / 1e6
                lag = received - start
                max_lag = lag if max_lag is None else max(max_lag, lag)
                total_bits += bits_per_second
                if lag > SETTLE:
                    late_bits += bits_per_second
                if unmapped is not None:
                    unmapped_bits += bits_per_second
                    unmapped_ids.add(unmapped)
                if vlan:
                    totals[vlan][direction] += bits_per_second
                    vlan_bits += bits_per_second
                    if not client:
                        anonymous_bits += bits_per_second
                else:
                    unattributed[direction] += bits_per_second
                if client:
                    entry = clients.setdefault(client, {"ip": client, "vlan": vlan, "download": 0.0, "upload": 0.0})
                    entry[direction] += bits_per_second
            if not self.validated or not isinstance(self.wan, int) or set(self.vlans) != set(VLAN_SUBNETS) or not all(isinstance(v, int) for v in self.vlans.values()):
                status = "unverified"
            elif now - self.started < HORIZON:
                status = "warming_up"
            elif self.last_export is None or now - self.last_export > EXPORT_TIMEOUT:
                status = "no_export"
            elif self.last_fault is not None and now - self.last_fault < HORIZON:
                status = "incomplete"
            elif (late_bits > GAP_FLOOR and late_bits > LATE_GAP * total_bits) or (unmapped_bits > GAP_FLOOR and unmapped_bits > IDENTITY_GAP * total_bits):
                # Late exports and a renumbered VLAN interface must not look complete.
                status = "incomplete"
            elif anonymous_bits > GAP_FLOOR and anonymous_bits > IDENTITY_GAP * vlan_bits:
                status = "vlan_only"
            else:
                status = "ok"
            rows = list(clients.values())
            if status == "vlan_only":
                top, top_upload = [], []
            else:
                top = sorted(rows, key=lambda row: row["download"], reverse=True)[:10]
                top_upload = sorted(rows, key=lambda row: row["upload"], reverse=True)[:10]
            other = {
                d: round(max(0.0, sum(r[d] for r in rows) - sum(r[d] for r in top)), 3)
                for d in ("download", "upload")
            }
            for group in (top, top_upload):
                group[:] = [{**r, "download": round(r["download"], 3), "upload": round(r["upload"], 3)} for r in group]
            return {
                "schema_version": 1,
                "traffic_scope": "internet",
                "granularity": "vlan" if status == "vlan_only" else "client_ip",
                "window_start": iso(window_start),
                "window_end": iso(window_end),
                "sample_time": iso(self.last_sample) if self.last_sample else None,
                "source_age_seconds": round(now - self.last_export, 1) if self.last_export else None,
                "max_export_lag_seconds": round(max_lag, 1) if max_lag is not None else None,
                "unmapped_interfaces": sorted(unmapped_ids)[:10],
                "coverage": status,
                "ipv4_coverage": status,
                "ipv6_coverage": "unverified",
                "vlans": {k: {d: round(v, 3) for d, v in row.items()} for k, row in totals.items()},
                "top_clients": top,
                "top_upload_clients": top_upload,
                "other_clients": other,
                "unattributed": {d: round(v, 3) for d, v in unattributed.items()},
                "errors": self.errors,
            }


def apply_metrics(aggregate, previous, sums, now):
    """Compare decoder counters with the previous read. Return the new previous value."""
    packets = sum(sums.get(name, 0.0) for name in PACKET_METRICS)
    faults = sum(sums.get(name, 0.0) for name in FAULT_METRICS)
    if packets > previous[0]:
        aggregate.note_export(now)
    if faults > previous[1]:
        aggregate.note_fault(now)
    return (packets, faults)


def poll_metrics(aggregate, state, now, fetch=None):
    """Read the decoder metrics once. State is (previous, failures). Return the new state."""
    previous, failures = state
    try:
        if fetch is None:
            with urllib.request.urlopen(METRICS_URL, timeout=3) as response:
                text = response.read(4 * 1024 * 1024).decode("utf-8", "replace")
        else:
            text = fetch()
        previous = apply_metrics(aggregate, previous, metric_sums(text), now)
        failures = 0
    except Exception:
        failures += 1
        if failures >= METRICS_FAILURES:
            aggregate.note_fault(now)
    return previous, failures


def watch_metrics(aggregate):
    state = ((0.0, 0.0), 0)
    while True:
        time.sleep(METRICS_PERIOD)
        state = poll_metrics(aggregate, state, time.time())


def make_server(aggregate, token, host="0.0.0.0", port=8080):
    expected = f"Bearer {token}".encode()

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path == "/healthz":
                healthy = aggregate.decoder is not None and aggregate.decoder.poll() is None
                self.send_response(200 if healthy else 503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path != "/v1/current":
                self.send_error(404)
                return
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected):
                self.send_error(401)
                return
            body = json.dumps(aggregate.snapshot(), separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def serve(aggregate, token):
    make_server(aggregate, token).serve_forever()


def stop_decoder(decoder):
    if decoder is None or decoder.poll() is not None:
        return
    decoder.terminate()
    try:
        decoder.wait(timeout=3)
    except subprocess.TimeoutExpired:
        decoder.kill()
        decoder.wait()


def main():
    token = os.environ["API_TOKEN"]
    if len(token) < 32:
        raise SystemExit("API token too short")
    mapping = json.loads(Path(os.environ["INTERFACE_MAP"]).read_text())
    aggregate = Aggregator(mapping, os.getenv("VALIDATED_EXPORT") == "true")

    def terminate(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    try:
        # GoFlow2 emits one normalized JSON flow per line. Raw output stays in pipe.
        aggregate.decoder = subprocess.Popen(
            [
                "/usr/local/bin/goflow2",
                "-listen", "netflow://:2055?count=1&workers=1&queue_size=10000",
                "-addr", "127.0.0.1:8081",
                "-mapping", "/opt/internet-traffic/mapping.yaml",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        Thread(target=serve, args=(aggregate, token), daemon=True).start()
        Thread(target=watch_metrics, args=(aggregate,), daemon=True).start()
        while aggregate.decoder.poll() is None:
            line = aggregate.decoder.stdout.readline(MAX_LINE + 1)
            if not line:
                break
            aggregate.ingest(line)
        raise SystemExit("IPFIX decoder stopped")
    finally:
        stop_decoder(aggregate.decoder)


if __name__ == "__main__":
    main()
