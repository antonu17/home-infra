#!/usr/bin/env python3
"""Build the collector image and test it with synthetic IPFIX on an internal Docker network.

The script uses only the Python standard library and the docker CLI. It does not
contact a cluster, a router or a registry. It removes the container, the network
and the volume that it creates.
"""

import json
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = "internet-traffic:verify"
SUFFIX = secrets.token_hex(4)
NETWORK = f"inettraffic-net-{SUFFIX}"
VOLUME = f"inettraffic-map-{SUFFIX}"
FILL = f"inettraffic-fill-{SUFFIX}"
CONTAINER = f"inettraffic-run-{SUFFIX}"
TOKEN = secrets.token_hex(24)
INTERFACE_MAP = {"wan": 2, "vlans": {v: int(v) for v in ("1", "100", "200", "300", "400")}}

# Runs inside the container. It sends one template and one data set with two flows.
SENDER = r'''
import socket, struct, sys, time
now = time.time()
boot = now - 100000
ip = socket.inet_aton
F = [(160, 8), (21, 4), (22, 4), (1, 4), (2, 4), (10, 4), (14, 4), (8, 4), (12, 4), (4, 1),
     (7, 2), (11, 2), (225, 4), (226, 4), (152, 8), (153, 8)]
template = struct.pack("!HH", 258, len(F)) + b"".join(struct.pack("!HH", *f) for f in F)
# The interval covers the window for at least 30 s after the send time.
start_ms, end_ms = int((now - 120) * 1000), int((now - 30) * 1000)
def record(i, o, src, dst, nat_src, nat_dst):
    return (struct.pack("!QIIIIII", int(boot * 1000), int((now - 30 - boot) * 1000),
                        int((now - 120 - boot) * 1000), 11250000, 5000, i, o)
            + ip(src) + ip(dst) + struct.pack("!BHH", 6, 50000, 443)
            + ip(nat_src) + ip(nat_dst) + struct.pack("!QQ", start_ms, end_ms))
data = [record(100, 2, "192.168.100.60", "8.8.8.8", "192.168.178.2", "8.8.8.8"),
        record(2, 100, "8.8.8.8", "192.168.178.2", "8.8.8.8", "192.168.100.60")]
def message(sets):
    body = b"".join(struct.pack("!HH", i, len(x) + 4) + x for i, x in sets)
    return struct.pack("!HHIII", 10, len(body) + 16, int(now), 0, 0) + body
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.sendto(message([(2, template)]), ("127.0.0.1", 2055))
time.sleep(0.3)
sock.sendto(message([(258, b"".join(data))]), ("127.0.0.1", 2055))
'''

# Runs inside the container. It prints "<status> <body>" for one request.
FETCH = r'''
import sys, urllib.request, urllib.error
req = urllib.request.Request("http://127.0.0.1:8080" + sys.argv[1])
if len(sys.argv) > 2:
    req.add_header("Authorization", "Bearer " + sys.argv[2])
try:
    with urllib.request.urlopen(req, timeout=5) as r:
        print(r.status, r.read().decode())
except urllib.error.HTTPError as e:
    print(e.code, "")
'''


def docker(*args, check=True, stdin=None):
    return subprocess.run(["docker", *args], check=check, text=True, input=stdin,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def fetch(path, token=None):
    args = ["exec", "-i", CONTAINER, "python", "-c", FETCH, path]
    if token:
        args.append(token)
    out = docker(*args, check=False).stdout.strip()
    status, _, body = out.partition(" ")
    return (int(status) if status.isdigit() else 0), body


def expect(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"ok: {message}")


def cleanup():
    docker("rm", "-f", CONTAINER, FILL, check=False)
    docker("network", "rm", NETWORK, check=False)
    docker("volume", "rm", VOLUME, check=False)


def main():
    docker("build", "-t", IMAGE, str(HERE))
    try:
        docker("network", "create", "--internal", NETWORK)
        docker("volume", "create", VOLUME)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "interfaces.json"
            path.write_text(json.dumps(INTERFACE_MAP))
            path.chmod(0o644)
            docker("create", "--name", FILL, "-v", f"{VOLUME}:/etc/internet-traffic", "--entrypoint", "true", IMAGE)
            docker("cp", str(path), f"{FILL}:/etc/internet-traffic/interfaces.json")
        docker("rm", FILL)
        docker("run", "-d", "--name", CONTAINER, "--network", NETWORK,
               "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "-v", f"{VOLUME}:/etc/internet-traffic:ro",
               "-e", f"API_TOKEN={TOKEN}", "-e", "INTERFACE_MAP=/etc/internet-traffic/interfaces.json",
               "-e", "VALIDATED_EXPORT=true", IMAGE)
        deadline = time.time() + 30
        while time.time() < deadline and fetch("/healthz")[0] != 200:
            time.sleep(0.5)
        expect(fetch("/healthz")[0] == 200, "/healthz returns 200")
        expect(fetch("/v1/current")[0] == 401, "request without token returns 401")
        expect(fetch("/v1/current", "wrong" * 8)[0] == 401, "request with wrong token returns 401")

        docker("exec", "-i", CONTAINER, "python", "-", stdin=SENDER)
        result = None
        deadline = time.time() + 20
        while time.time() < deadline:
            status, body = fetch("/v1/current", TOKEN)
            if status == 200:
                result = json.loads(body)
                if result["vlans"]["100"]["download"] and result["vlans"]["100"]["upload"]:
                    break
            time.sleep(1)
        expect(result is not None, "/v1/current with token returns 200")
        vlan = result["vlans"]["100"]
        expect(vlan == {"download": 1.0, "upload": 1.0}, f"VLAN 100 download and upload are 1.0 Mbit/s ({vlan})")
        expect([r["ip"] for r in result["top_clients"]] == ["192.168.100.60"], "download client is 192.168.100.60")
        expect([r["ip"] for r in result["top_upload_clients"]] == ["192.168.100.60"], "upload client is 192.168.100.60")
        expect(result["coverage"] == "warming_up", f"coverage is warming_up ({result['coverage']})")
        expect(result["errors"] == 0, "no parse error")
        expect(result["unattributed"] == {"download": 0.0, "upload": 0.0}, "no unattributed traffic")

        began = time.time()
        docker("stop", "-t", "10", CONTAINER)
        elapsed = time.time() - began
        expect(elapsed < 5, f"docker stop ends in {elapsed:.1f} s")
        code = docker("inspect", "-f", "{{.State.ExitCode}}", CONTAINER).stdout.strip()
        expect(code == "0", f"exit code is 0 ({code})")
    finally:
        cleanup()
    print("PASS")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, subprocess.CalledProcessError) as error:
        output = getattr(error, "stdout", "") or ""
        print(f"FAIL: {error}\n{output}", file=sys.stderr)
        sys.exit(1)
