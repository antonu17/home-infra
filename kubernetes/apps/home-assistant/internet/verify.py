"""Offline structural check for Internet monitoring source; no cluster access."""

from pathlib import Path
import json
import re
import subprocess

ROOT = Path(__file__).resolve().parents[4]
APPS = ROOT / "kubernetes/apps"


def documents(path, render=False):
    if render:
        source = subprocess.run(["kustomize", "build", str(path)], check=True, capture_output=True, text=True).stdout
    else:
        source = Path(path).read_text()
    result = subprocess.run(
        ["yq", "eval-all", "-o=json", "-I=0", ". as $item ireduce ([]; . + [$item])", "-"],
        input=source, check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def one(items, kind, name):
    matches = [x for x in items if x.get("kind") == kind and x.get("metadata", {}).get("name") == name]
    assert len(matches) == 1, (kind, name, len(matches))
    return matches[0]


def check():
    tracker = documents(APPS / "speedtest-tracker", True)
    collector = documents(APPS / "internet-traffic", True)
    ha = documents(APPS / "home-assistant", True)
    for resources in (tracker, collector, ha):
        assert not [r for r in resources if r.get("kind") == "Secret" and ("data" in r or "stringData" in r)]
    t = one(tracker, "Deployment", "speedtest-tracker")["spec"]
    assert t["replicas"] == 1 and t["strategy"]["type"] == "Recreate"
    pod = t["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    container = pod["containers"][0]
    assert container["image"].startswith("ghcr.io/linuxserver/speedtest-tracker:v1.15.1-ls180@sha256:")
    assert len(container["image"].rsplit("@sha256:", 1)[1]) == 64
    assert next(e for e in container["env"] if e["name"] == "SPEEDTEST_SCHEDULE")["value"] in ("", "17 */6 * * *")
    assert one(tracker, "Service", "speedtest-tracker")["spec"]["type"] == "ClusterIP"
    pvc = one(tracker, "PersistentVolumeClaim", "speedtest-tracker-local-data")
    assert pvc["spec"]["storageClassName"] == ""
    assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert "Prune=false" in pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
    c = one(collector, "Deployment", "internet-traffic")["spec"]
    assert c["replicas"] == 1 and c["strategy"]["type"] == "Recreate"
    assert c["template"]["spec"]["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    udp = one(collector, "Service", "internet-traffic-ipfix")
    assert udp["spec"]["type"] == "LoadBalancer"
    assert udp["metadata"]["annotations"]["lbipam.cilium.io/ips"] == "10.40.0.21"
    assert udp["spec"]["ports"] == [{"name": "ipfix", "port": 2055, "targetPort": "ipfix", "protocol": "UDP"}]
    assert udp["spec"]["loadBalancerSourceRanges"] == ["192.168.40.1/32"]
    assert one(collector, "Service", "internet-traffic")["spec"]["type"] == "ClusterIP"
    assert re.fullmatch(r"registry\.home\.antonu\.org/apps/internet-traffic:v0\.1\.\d+(@sha256:[0-9a-f]{64})?", c["template"]["spec"]["containers"][0]["image"])
    for resources, name in ((tracker, "speedtest-tracker"), (collector, "internet-traffic")):
        namespace = one(resources, "Namespace", name)
        assert namespace["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == "Prune=false,Delete=false"
    home = one(ha, "StatefulSet", "home-assistant")["spec"]["template"]["spec"]
    assert home["containers"][0]["image"] == "ghcr.io/home-assistant/home-assistant:2026.12.4"
    assert next(v for v in home["volumes"] if v["name"] == "config")["persistentVolumeClaim"]["claimName"] == "home-assistant-local-data"
    for name in ("speedtest-tracker", "internet-traffic"):
        items = documents(ROOT / "kubernetes/gitops" / f"{name}.yaml")
        project = one(items, "AppProject", name)["spec"]
        app = one(items, "Application", name)["spec"]
        assert project["sourceRepos"] == ["https://github.com/antonu17/home-infra.git"]
        assert project["destinations"][0]["namespace"] == name
        assert "syncPolicy" not in app and app["source"]["path"] == f"kubernetes/apps/{name}"
    package = documents(Path(__file__).parent / "package.yaml")[0]
    ids = re.findall(r"unique_id: ([a-z0-9_]+)", (Path(__file__).parent / "package.yaml").read_text())
    assert len(ids) == len(set(ids))
    assert not any("run" in resource["resource"] for resource in package["rest"])
    for resource in package["rest"]:
        for sensor in resource["sensor"]:
            assert sensor.get("availability"), sensor.get("unique_id")
    for file in ("dashboard.yaml", "home-card.yaml"):
        documents(Path(__file__).parent / file)
    readme = (Path(__file__).parent / "README.md").read_text()
    assert "## Recorder" in readme and "- sensor.internet_mikrotik_clients" in readme
    print("Offline source checks passed; collector image, HA rendering and live acceptance remain gated.")


if __name__ == "__main__":
    check()
