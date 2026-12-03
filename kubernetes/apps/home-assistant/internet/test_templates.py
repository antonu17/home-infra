"""Render test for the Internet monitoring package with the pinned Home Assistant image.

The script starts a disposable Home Assistant container and a mock container in
an internal Docker network. The mock replaces the Tracker API and the collector
API. FRITZ values come from synthetic helpers. The script contacts no cluster,
router, Vault or real Home Assistant. It removes its own Docker objects at the end.
"""

import datetime
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
STATEFULSET = HERE.parent / "statefulset.yaml"
PREFIX = "inethatest-"
RUN = uuid.uuid4().hex[:8]
NETWORK = f"{PREFIX}{RUN}-net"
MOCK = f"{PREFIX}{RUN}-mock"
HA = f"{PREFIX}{RUN}-ha"
CHECK = f"{PREFIX}{RUN}-check"
CONTAINERS = [MOCK, HA, CHECK]
NETWORK_CREATED = []
UNAVAILABLE = "unavailable"
POLL_LIMIT = 40
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
FAILURES = []
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# Exact patterns of log lines that are expected in the isolated network.
# Only the deliberate timeout case with the paused mock logs these errors.
KNOWN_LOG_PATTERNS = [
    r"\[homeassistant\.components\.rest\.data\] Timeout while fetching data: "
    r"http://internet-traffic\.internet-traffic\.svc\.cluster\.local:8080/v1/current$",
    r"\[homeassistant\.components\.rest\.data\] Timeout while fetching data: "
    r"http://speedtest-tracker\.speedtest-tracker\.svc\.cluster\.local/api/v1/results/latest$",
    r"\[homeassistant\.components\.rest\.data\] Timeout while fetching data: "
    r"http://speedtest-tracker\.speedtest-tracker\.svc\.cluster\.local/api/v1/results/latest\?filter%5Bstatus%5D=completed$",
]


def docker(*args, input=None, check=True):
    result = subprocess.run(["docker", *args], input=input, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result


def ha_image():
    match = re.search(r"image:\s*(ghcr\.io/home-assistant/home-assistant:\S+)", STATEFULSET.read_text())
    assert match, "Home Assistant image not found in statefulset.yaml"
    return match.group(1)


def stage_config(stage):
    config = stage / "config"
    shutil.copytree(FIXTURES / "custom_components", config / "custom_components")
    shutil.copy(FIXTURES / "configuration.yaml", config / "configuration.yaml")
    package = config / "repo-internet"
    package.mkdir()
    for name in ("package.yaml", "dashboard.yaml", "home-card.yaml"):
        shutil.copy(HERE / name, package / name)
    private = config / "internet-private"
    private.mkdir()
    (private / "headers.yaml").write_text("Authorization: Bearer synthetic-tracker\n")
    (private / "traffic-headers.yaml").write_text("Authorization: Bearer synthetic-collector\n")
    return config


def run_check_config(image, config):
    docker("create", "--name", CHECK, "--entrypoint", "python3", image,
           "-m", "homeassistant", "--script", "check_config", "-c", "/config")
    docker("cp", f"{config}/.", f"{CHECK}:/config")
    output = docker("start", "-a", CHECK, check=False)
    text = output.stdout + output.stderr
    print("check_config: " + " | ".join(line.strip() for line in text.splitlines() if line.strip())[-300:])
    assert output.returncode == 0, "check_config failed:\n" + text
    assert not re.search(r"(?im)^\s*(error|invalid config)", text), "check_config reported an error:\n" + text


# Mock data

def result(status="completed", age=2.0, jitter=True, stamp=None):
    when = stamp or (NOW - datetime.timedelta(hours=age)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = {"timestamp": when, "ping": {"latency": 12.3}, "server": {"id": 1, "name": "Synthetic server"}}
    if jitter:
        data["ping"]["jitter"] = 1.5
    return {"data": {"id": 7, "status": status, "download_bits": 925000000, "upload_bits": 47000000,
                     "ping": 12.3, "data": data}, "message": "ok"}


def epoch(stamp):
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()


def traffic(coverage="ok", unmapped=()):
    vlans = {"1": (1.5, 0.0), "100": (30.1, 1.4), "200": (0.0, 0.0), "300": (2.2, 0.3), "400": (3.0, 1.0)}
    clients = [
        {"ip": "192.168.100.60", "vlan": "100", "download": 30.1, "upload": 1.4},
        {"ip": "192.168.40.5", "vlan": "400", "download": 3.0, "upload": 1.0},
        {"ip": "192.168.30.9", "vlan": "300", "download": 2.2, "upload": 0.3},
    ]
    by_upload = sorted(clients, key=lambda row: -row["upload"])
    listed = coverage == "ok"
    return {
        "schema_version": 1, "traffic_scope": "internet", "coverage": coverage,
        "granularity": "client_ip" if coverage != "vlan_only" else "vlan",
        "source_age_seconds": 4, "unmapped_interfaces": list(unmapped), "max_export_lag_seconds": 20, "sample_time": NOW.isoformat(), "window_end": NOW.isoformat(),
        "ipv4_coverage": coverage, "ipv6_coverage": "unverified",
        "unattributed": {"download": 0.5, "upload": 0.1},
        "other_clients": {"download": 0.7, "upload": 0.2},
        "vlans": {v: {"download": d, "upload": u} for v, (d, u) in vlans.items()},
        "top_clients": clients if listed else [],
        "top_upload_clients": by_upload if listed else [],
    }


class Mock:
    def __init__(self, stage):
        self.dir = stage / "mock"
        self.dir.mkdir()
        self.live = False

    def set(self, name, code, body, type=None):
        spec = {"code": code, "body": body}
        if type:
            spec["type"] = type
        path = self.dir / f"{name}.json"
        path.write_text(json.dumps(spec))
        if self.live:
            docker("cp", str(path), f"{MOCK}:/mock/{name}.json")

    def ok(self, latest=None, completed=None, traffic_body=None):
        self.set("latest", 200, latest or result())
        self.set("completed", 200, completed or result())
        self.set("traffic", 200, traffic_body or traffic())

    def requests(self, name):
        log = docker("exec", MOCK, "cat", "/mock/requests.log", check=False).stdout
        lines = [line for line in log.splitlines() if line.startswith(name + " ")]
        return lines


# Home Assistant access

def probe(calls=(), templates=None):
    body = json.dumps({"calls": list(calls), "templates": templates or {}})
    out = docker("exec", "-i", HA, "curl", "-s", "-m", "60", "-X", "POST", "-H", "Content-Type: application/json",
                 "--data-binary", "@-", "http://127.0.0.1:8123/probe", input=body)
    return json.loads(out.stdout)


def service(domain, name, **data):
    return {"domain": domain, "service": name, "data": data}


def number(entity, value):
    return service("input_number", "set_value", entity_id=f"input_number.{entity}", value=value)


def text(entity, value):
    return service("input_text", "set_value", entity_id=f"input_text.{entity}", value=value)


UPDATE = service("homeassistant", "update_entity", entity_id=[
    "sensor.internet_test_latest_status", "sensor.internet_test_download", "sensor.internet_mikrotik_telemetry_status"])

DEFAULT_MAP = [
    text("internet_fritz_rx", "sensor.f_rx"), text("internet_fritz_tx", "sensor.f_tx"),
    text("internet_fritz_link_rx", "sensor.f_link_rx"), text("internet_fritz_link_tx", "sensor.f_link_tx"),
    text("internet_fritz_capacity_rx", "sensor.f_cap_rx"), text("internet_fritz_capacity_tx", "sensor.f_cap_tx"),
    text("internet_fritz_wan", "input_boolean.f_wan"),
]


def matches(states, expect):
    problems = []
    for entity, want in expect.items():
        have = states.get(entity, {}).get("state", "missing")
        if isinstance(want, float):
            try:
                good = abs(float(have) - want) < 0.011
            except ValueError:
                good = False
        else:
            good = have == want
        if not good:
            problems.append(f"{entity}: have {have!r}, want {want!r}")
    return problems


def scenario(name, expect, calls=(), update=True, limit=POLL_LIMIT):
    """Apply calls, ask for an update and poll until all expected states agree."""
    started = time.time()
    pending = list(calls)
    problems = ["not polled"]
    while time.time() - started < limit:
        data = probe(pending + ([UPDATE] if update else []))
        pending = []
        problems = matches(data["states"], expect)
        if not problems:
            print(f"PASS {name} ({time.time() - started:.0f} s)")
            return data
        time.sleep(3)
    print(f"FAIL {name}: " + "; ".join(problems))
    FAILURES.append(name)
    return None


def render(template):
    return probe(templates={"x": template})["templates"]["x"]


def expect_text(name, rendered, present=(), absent=()):
    bad = [f"missing {t!r}" for t in present if t not in rendered] + [f"unexpected {t!r}" for t in absent if t in rendered]
    if bad:
        print(f"FAIL {name}: {'; '.join(bad)}\n--- rendered ---\n{rendered}\n---")
        FAILURES.append(name)
    else:
        print(f"PASS {name}")


def wait_text(name, template, present, limit=POLL_LIMIT):
    """Update the sensors and poll until the rendered card holds the text."""
    started = time.time()
    rendered = ""
    while time.time() - started < limit:
        rendered = probe([UPDATE], {"x": template})["templates"]["x"]
        if all(item in rendered for item in present):
            print(f"PASS {name}")
            return
        time.sleep(3)
    print(f"FAIL {name}: missing {present!r}\n--- rendered ---\n{rendered}\n---")
    FAILURES.append(name)


def table(rendered, heading):
    """Return the table lines after a heading. Fail if the lines are not consecutive."""
    lines = rendered.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == heading)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("**")), len(lines))
    indexes = [i for i in range(start, end) if lines[i].startswith("|")]
    consecutive = indexes == list(range(indexes[0], indexes[0] + len(indexes))) if indexes else False
    return [lines[i] for i in indexes], consecutive


# Expected values

VLANS = ["1", "100", "200", "300", "400"]
TEST_SENSORS = ["download", "upload", "ping", "jitter", "last_success", "server"]


def vlan_expect(value):
    return {f"sensor.internet_vlan_{v}_{d}": value for v in VLANS for d in ("download", "upload")}


def all_unavailable():
    expect = {f"sensor.internet_test_{n}": UNAVAILABLE for n in TEST_SENSORS}
    expect.update(vlan_expect(UNAVAILABLE))
    expect["sensor.internet_mikrotik_telemetry_status"] = UNAVAILABLE
    expect["binary_sensor.internet_test_stale"] = "on"
    return expect


def base_expect(stamp):
    expect = {
        "sensor.internet_download_now": 1000.0, "sensor.internet_upload_now": 3.2,
        "sensor.internet_capacity_download": 1000.0, "sensor.internet_capacity_upload": 50.0,
        "sensor.internet_download_utilization": 100.0, "sensor.internet_upload_utilization": 6.4,
        "sensor.internet_physical_link_download": 1100.0, "sensor.internet_physical_link_upload": 55.0,
        "binary_sensor.internet_wan_connected": "on", "sensor.internet_telemetry_status": "ok",
        "sensor.internet_test_download": 925.0, "sensor.internet_test_upload": 47.0,
        "sensor.internet_test_ping": 12.3, "sensor.internet_test_jitter": 1.5,
        "sensor.internet_test_server": "Synthetic server", "sensor.internet_test_latest_status": "completed",
        "binary_sensor.internet_test_stale": "off", "sensor.internet_mikrotik_telemetry_status": "ok",
    }
    for v, (d, u) in {"1": (1.5, 0.0), "100": (30.1, 1.4), "200": (0.0, 0.0), "300": (2.2, 0.3), "400": (3.0, 1.0)}.items():
        expect[f"sensor.internet_vlan_{v}_download"] = d
        expect[f"sensor.internet_vlan_{v}_upload"] = u
    return expect


NO_TEST_LINE = ["No completed test yet", "Test running", "Test API access failed", "Test data unavailable",
                "Latest test", "Test time is not valid", "older than 13 hours"]
HOME_TEXT = {"404": "No completed test yet", "401": "Test API access failed", "403": "Test API access failed",
             "invalid JSON": "Test data unavailable", "timeout": "Test data unavailable"}


def load_cards():
    """Read the Markdown cards from the repository files with the YAML parser of the image."""
    script = (
        "import json,yaml;"
        "d=yaml.safe_load(open('/config/repo-internet/dashboard.yaml'));"
        "h=yaml.safe_load(open('/config/repo-internet/home-card.yaml'));"
        "cards=[c for s in d['views'][0]['sections'] for c in s['cards']];"
        "md=[c['content'] for c in cards if c['type']=='markdown'];"
        "print(json.dumps({'dash':[m for m in md if 'Download ranking' in m][0],"
        "'diag':[m for m in md if 'Capacity source' in m][0],"
        "'home':[c['content'] for c in h['cards'] if c['type']=='markdown'][0],"
        "'home_first':h['cards'][2]['entities'][0]['entity'],"
        "'schedule':'Europe/Berlin' in [m for m in md if 'Capacity source' in m][0]}))"
    )
    out = docker("exec", HA, "python3", "-c", script)
    return json.loads(out.stdout)


def main():
    image = ha_image()
    stage = pathlib.Path(tempfile.mkdtemp(prefix=PREFIX))
    try:
        config = stage_config(stage)
        docker("network", "create", "--internal", NETWORK)
        NETWORK_CREATED.append(NETWORK)
        run_check_config(image, config)
        mock = Mock(stage)
        docker("create", "--name", MOCK, "--network", NETWORK,
               "--network-alias", "speedtest-tracker.speedtest-tracker.svc.cluster.local",
               "--network-alias", "internet-traffic.internet-traffic.svc.cluster.local",
               "--entrypoint", "python3", image, "-u", "/mock/mock.py")
        shutil.copy(FIXTURES / "mock.py", mock.dir / "mock.py")
        mock.ok()
        docker("cp", f"{mock.dir}/.", f"{MOCK}:/mock")
        docker("start", MOCK)
        mock.live = True
        docker("create", "--name", HA, "--network", NETWORK, image)
        docker("cp", f"{config}/.", f"{HA}:/config")
        docker("start", HA)
        deadline = time.time() + 240
        while True:
            try:
                probe()
                break
            except (ValueError, RuntimeError):
                assert time.time() < deadline, "Home Assistant did not start"
                time.sleep(4)
        print("Home Assistant is up")
        cards = load_cards()
        assert cards["home_first"] == "binary_sensor.internet_wan_connected", cards["home_first"]
        assert cards["schedule"], "schedule text with Europe/Berlin not found"

        stamp = result()["data"]["data"]["timestamp"]
        good = base_expect(stamp)
        data = scenario("base values, unit conversion, result OK, jitter present", good, calls=DEFAULT_MAP)
        assert data, "base scenario failed; later results are not valid"
        states = data["states"]
        attrs = states["sensor.internet_mikrotik_clients"]["attributes"]
        if states["sensor.internet_mikrotik_clients"]["state"] != "3":
            print("FAIL client count is not 3")
            FAILURES.append("client count")
        if "top_clients" in states["sensor.internet_mikrotik_telemetry_status"]["attributes"]:
            print("FAIL the status sensor holds attributes")
            FAILURES.append("status attributes")
        for key in ("top_upload_clients", "other_clients", "granularity", "window_end", "unmapped_interfaces", "max_export_lag_seconds"):
            if key not in attrs:
                print(f"FAIL telemetry attribute {key} missing")
                FAILURES.append("attribute " + key)
        have = probe(templates={"t": "{{ as_timestamp(states('sensor.internet_test_last_success')) }}"})["templates"]["t"]
        if abs(float(have) - epoch(stamp)) > 1:
            print("FAIL result timestamp differs from the result")
            FAILURES.append("timestamp")
        requests = mock.requests("latest") + mock.requests("completed") + mock.requests("traffic")
        if not requests or any("Bearer synthetic-" not in line for line in requests):
            print("FAIL header file was not used")
            FAILURES.append("headers")
        if any("run" in line for line in requests):
            print("FAIL unexpected request")
            FAILURES.append("requests")

        # Dashboard and home card, coverage ok
        rendered = render(cards["dash"])
        down, down_ok = table(rendered, "**Download ranking**")
        up, up_ok = table(rendered, "**Upload ranking**")
        if not (down_ok and up_ok and len(down) == 5 and len(up) == 5):
            print("FAIL table rows are not consecutive\n" + rendered)
            FAILURES.append("tables")
        else:
            print("PASS dashboard tables are consecutive")
        expect_text("dashboard ok", rendered, present=[
            "60 s average, 60 s delay", "| 192.168.100.60 | 100 | 30.1 | 1.4 |", "Other clients: download 0.7, upload 0.2 Mbit/s",
            "Unattributed: download 0.5, upload 0.1 Mbit/s"])
        if up[2].split("|")[1].strip() != "192.168.100.60" or up[3].split("|")[1].strip() != "192.168.40.5":
            print("FAIL upload ranking order")
            FAILURES.append("upload order")
        expect_text("home card ok", render(cards["home"]), present=["Top Internet client: 192.168.100.60 · download 30.1, upload 1.4 Mbit/s"],
                    absent=NO_TEST_LINE)

        # FRITZ inputs
        scenario("zero traffic", {"sensor.internet_download_now": 0.0, "sensor.internet_upload_now": 0.0,
                                  "sensor.internet_download_utilization": 0.0, "sensor.internet_upload_utilization": 0.0},
                 calls=[number("f_rx", 0), number("f_tx", 0)], update=False)
        scenario("utilization above 100 percent", {"sensor.internet_download_now": 1200.0,
                                                   "sensor.internet_download_utilization": 120.0},
                 calls=[number("f_rx", 150000)], update=False)
        scenario("zero capacity", {"sensor.internet_download_utilization": UNAVAILABLE},
                 calls=[number("f_cap_rx", 0)], update=False)
        scenario("missing capacity", {"sensor.internet_capacity_download": UNAVAILABLE,
                                      "sensor.internet_download_utilization": UNAVAILABLE},
                 calls=[number("f_cap_rx", 1000000), text("internet_fritz_capacity_rx", "sensor.does_not_exist")],
                 update=False)
        scenario("non-numeric capacity", {"sensor.internet_capacity_download": UNAVAILABLE,
                                          "sensor.internet_download_utilization": UNAVAILABLE},
                 calls=[text("internet_fritz_capacity_rx", "sensor.internet_test_server")], update=False)
        scenario("capacity restored", {"sensor.internet_capacity_download": 1000.0,
                                       "sensor.internet_download_utilization": 120.0},
                 calls=[text("internet_fritz_capacity_rx", "sensor.f_cap_rx")], update=False)
        scenario("WAN session off", {"binary_sensor.internet_wan_connected": "off"},
                 calls=[service("input_boolean", "turn_off", entity_id="input_boolean.f_wan")], update=False)
        scenario("WAN session on and inputs restored", {"binary_sensor.internet_wan_connected": "on",
                                                        "sensor.internet_download_utilization": 100.0},
                 calls=[service("input_boolean", "turn_on", entity_id="input_boolean.f_wan"), number("f_rx", 125000),
                        number("f_tx", 400)], update=False)

        # Tracker states
        mock.ok(latest=result(jitter=False), completed=result(jitter=False))
        scenario("jitter absent", {"sensor.internet_test_jitter": UNAVAILABLE, "sensor.internet_test_download": 925.0})

        stamp3 = result(age=3)["data"]["data"]["timestamp"]
        failed = {"data": {"id": 8, "status": "failed", "download_bits": None, "upload_bits": None,
                           "ping": None, "data": {"type": "log"}}, "message": "ok"}
        mock.ok(latest=failed, completed=result(age=3))
        scenario("failed after success", {"sensor.internet_test_latest_status": "failed",
                                          "sensor.internet_test_download": 925.0, "sensor.internet_test_jitter": 1.5,
                                          "binary_sensor.internet_test_stale": "off"})
        have = probe(templates={"t": "{{ as_timestamp(states('sensor.internet_test_last_success')) }}"})["templates"]["t"]
        if abs(float(have) - epoch(stamp3)) > 1:
            print("FAIL the success timestamp changed after a failed attempt")
            FAILURES.append("timestamp after failure")
        expect_text("home card failed", render(cards["home"]), present=[
            "Latest test failed; the values are from the last successful test"])

        mock.ok(latest=failed)
        mock.set("completed", 404, {"message": "No query results for model [App\\Models\\Result]."})
        scenario("failed without success", {"sensor.internet_test_latest_status": "failed",
                                            "sensor.internet_test_last_success": UNAVAILABLE})
        expect_text("home card failed without success", render(cards["home"]), present=[
            "Latest test failed; no completed test yet"], absent=["last successful test"])

        running = {"data": {"id": 9, "status": "running", "download_bits": None, "upload_bits": None,
                            "ping": None, "data": {"type": "log"}}, "message": "ok"}
        mock.ok(latest=running, completed=result(age=3))
        scenario("running", {"sensor.internet_test_latest_status": "running", "sensor.internet_test_download": 925.0})
        expect_text("home card running", render(cards["home"]), present=["Test running"])

        mock.ok(latest=result(age=14), completed=result(age=14))
        scenario("older than 13 hours", {"binary_sensor.internet_test_stale": "on",
                                         "sensor.internet_test_latest_status": "completed",
                                         "sensor.internet_test_download": 925.0})
        expect_text("home card stale", render(cards["home"]), present=["Last successful test is older than 13 hours"])

        mock.ok(latest=result(age=-2), completed=result(age=-2))
        scenario("future timestamp", {"binary_sensor.internet_test_stale": "on"})
        wait_text("home card future timestamp", cards["home"], ["Test time is not valid"])

        bad_stamp = result(stamp="not-a-time")
        mock.ok(latest=bad_stamp, completed=bad_stamp)
        scenario("invalid timestamp", {"sensor.internet_test_last_success": UNAVAILABLE,
                                       "binary_sensor.internet_test_stale": "on", "sensor.internet_test_download": 925.0})
        expect_text("home card invalid timestamp", render(cards["home"]), present=["Test time is not valid"])

        mock.ok()
        scenario("recovery to a fresh result", {"binary_sensor.internet_test_stale": "off",
                                                "sensor.internet_test_download": 925.0})
        expect_text("home card normal result", render(cards["home"]), absent=NO_TEST_LINE)
        before = probe(templates={"s": "{{ states('sensor.internet_test_last_success') }}",
                                  "a": "{{ as_timestamp(now()) - as_timestamp(states('sensor.internet_test_last_success')) }}"})
        count = len(mock.requests("completed"))
        started = time.time()
        while len(mock.requests("completed")) < count + 2 and time.time() - started < POLL_LIMIT:
            probe([UPDATE])
            time.sleep(3)
        after = probe(templates={"s": "{{ states('sensor.internet_test_last_success') }}",
                                 "a": "{{ as_timestamp(now()) - as_timestamp(states('sensor.internet_test_last_success')) }}"})
        polls = len(mock.requests("completed")) - count
        if polls >= 2 and before["templates"]["s"] == after["templates"]["s"] and \
                float(after["templates"]["a"]) > float(before["templates"]["a"]):
            print(f"PASS same result polled {polls} times: timestamp fixed, age advanced")
        else:
            print(f"FAIL same result polled {polls} times: {before['templates']} {after['templates']}")
            FAILURES.append("same result")

        # Failures after a success
        failures = {
            "404": (404, {"message": "No query results for model [App\\Models\\Result]."}, "no_results"),
            "401": (401, {"message": "Unauthenticated."}, "auth_error"),
            "403": (403, {"message": "You do not have permission to view this resource."}, "auth_error"),
            "invalid JSON": (200, "{not json", UNAVAILABLE),
        }
        for label, (code, body, status) in failures.items():
            kind = {"type": "text/html"} if label == "401" else {}
            mock.set("latest", code, body, **kind)
            mock.set("completed", code, body, **kind)
            mock.set("traffic", code, body if label != "401" else "<html>401</html>", **kind)
            expect = all_unavailable()
            expect["sensor.internet_test_latest_status"] = status
            data = scenario(f"{label} after success", expect)
            expect_text(f"home card {label}", render(cards["home"]), present=[HOME_TEXT[label]])
            expect_text(f"dashboard {label}", render(cards["dash"]), present=["Client accounting unavailable"],
                        absent=["| 192."])
            mock.ok()
            scenario(f"recovery after {label}", {"sensor.internet_test_download": 925.0,
                                                 "sensor.internet_vlan_100_download": 30.1})

        # Real timeout: the paused mock accepts the connection and sends no answer
        docker("pause", MOCK)
        try:
            expect = all_unavailable()
            expect["sensor.internet_test_latest_status"] = UNAVAILABLE
            scenario("timeout after success", expect)
            expect_text("home card timeout", render(cards["home"]), present=[HOME_TEXT["timeout"]])
        finally:
            docker("unpause", MOCK, check=False)
        mock.ok()
        scenario("recovery after timeout", {"sensor.internet_test_download": 925.0,
                                            "sensor.internet_vlan_100_download": 30.1})

        # Coverage states
        mock.ok(traffic_body=traffic("vlan_only"))
        scenario("coverage vlan_only", {"sensor.internet_mikrotik_telemetry_status": "vlan_only",
                                        "sensor.internet_vlan_100_download": 30.1, "sensor.internet_vlan_200_download": 0.0})
        rendered = render(cards["dash"])
        expect_text("dashboard vlan_only", rendered, present=[
            "Internet traffic by VLAN. Client identity is not available.", "Other clients: download 0.7, upload 0.2 Mbit/s",
            "Unattributed: download 0.5, upload 0.1 Mbit/s"], absent=["| 192.", "Download ranking"])
        expect_text("home card vlan_only", render(cards["home"]), present=["Top Internet VLAN: Home · download 30.1 Mbit/s"])
        for coverage in ("warming_up", "no_export", "incomplete", "unverified"):
            mock.ok(traffic_body=traffic(coverage, unmapped=[777] if coverage == "incomplete" else ()))
            expect = vlan_expect(UNAVAILABLE)
            expect["sensor.internet_mikrotik_telemetry_status"] = coverage
            scenario(f"coverage {coverage}", expect)
            expect_text(f"dashboard {coverage}", render(cards["dash"]), present=[f"Client accounting {coverage}."],
                        absent=["Other clients", "| 192."])
            if coverage == "incomplete":
                expect_text("diagnostics incomplete", render(cards["diag"]), present=[
                    "Maximum export lag: 20 s.", "Unmapped interfaces: 777.", "talos-worker-03",
                    "00:17, 06:17, 12:17 and 18:17 Europe/Berlin", "tests each 60 s, clients each 10 s"])
        expect_text("diagnostics not incomplete", render(cards["diag"]), absent=["Maximum export lag"])

        # Missing keys in the collector answer
        body = traffic()
        del body["vlans"]
        mock.ok(traffic_body=body)
        expect = vlan_expect(UNAVAILABLE)
        expect["sensor.internet_mikrotik_telemetry_status"] = "ok"
        scenario("vlans absent", expect)
        body = traffic()
        del body["top_clients"]
        del body["top_upload_clients"]
        mock.ok(traffic_body=body)
        scenario("top_clients absent", {"sensor.internet_mikrotik_clients": "0",
                                        "sensor.internet_mikrotik_telemetry_status": "ok"})
        expect_text("dashboard no clients", render(cards["dash"]), present=["No client flow in the current window"],
                    absent=["Download ranking", "| Client IP"])
        expect_text("home card no clients", render(cards["home"]), present=["no client flow in the current window"])
        mock.ok()
        scenario("final recovery", {"sensor.internet_mikrotik_telemetry_status": "ok"})

        log = docker("logs", HA, check=False)
        lines = [ANSI.sub("", line) for line in (log.stdout + log.stderr).splitlines()]
        unexpected = [line for line in lines if (" ERROR " in line or "Template variable" in line or
                                                 "Unexpected error updating listener" in line)
                      and not any(re.search(pattern, line) for pattern in KNOWN_LOG_PATTERNS)]
        print(f"log: {len(lines)} lines, {len(unexpected)} unexpected")
        for line in unexpected[:20]:
            print("  " + line[:300])
        if unexpected:
            FAILURES.append("log")
    finally:
        for name in CONTAINERS:
            docker("rm", "-f", "-v", name, check=False)
        for name in NETWORK_CREATED:
            docker("network", "rm", name, check=False)
        shutil.rmtree(stage, ignore_errors=True)
    if FAILURES:
        print("FAILED: " + ", ".join(FAILURES))
        return 1
    print("All Home Assistant template checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
