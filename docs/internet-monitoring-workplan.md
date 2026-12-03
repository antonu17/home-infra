# Internet monitoring — implementation workplan

## Source status (2026-12-03)

The repository contains the three workload packages, native HA package and
dashboard fragments, scoped Vault/ESO identities, the IPFIX collector and the
RouterOS Traffic Flow source. None of the new resources or router changes is
deployed. The Tracker multi-architecture digest is pinned from upstream GHCR.

Offline evidence on 2026-12-03, with synthetic data and no live system:

- Collector: unit tests, and an image test that builds the image and runs it on an
  internal Docker network with synthetic IPFIX (`collector/verify_image.py`).
  GoFlow2 v2.2.7 decodes NAT, time and interface fields through
  `collector/mapping.yaml`.
- Tracker: the pinned image starts with the declared security context and
  starts no test with an empty schedule. The API contract matches section 7.
- Home Assistant 2026.9.4: configuration check and sensor fixtures in
  `kubernetes/apps/home-assistant/internet/test_templates.py`.
- Structural render: `kubernetes/apps/home-assistant/internet/verify.py`.

Open before activation: the collector image build and digest, FRITZ entity
mapping and capacity semantics, RouterOS interface IDs and IPFIX field and NAT
coverage on the live firmware, benchmark node suitability, Vault credentials, and
the FastTrack throughput/CPU gate. The HA home card still requires a private UI
edit. File09 keeps `WAN FastTrack` enabled until the gate is accepted.

Planning baseline: **2026-11-10**. Deliverables are a compact Internet widget on
the existing Home Assistant home view and a separate Internet detail dashboard.
This document specifies future implementation; it does not establish deployed
collectors, working API access or measured connection performance.

## 1. Decision

Implement the following architecture:

1. **Home Assistant FRITZ!Box Tools integration** reads physical cable-link
   down/up rates, connection state and current total WAN traffic from
   `192.168.178.1`. Provider profile/tariff values remain separate metadata.
2. **MikroTik telemetry** supplies current traffic by client IP where accurate
   accounting is feasible; otherwise by VLAN, always Internet-only. A controlled
   FastTrack change with a performance gate is the selected plan (section 5a).
3. **Speedtest Tracker in Kubernetes** runs the official Ookla CLI four times
   daily and persists results in SQLite. Home Assistant reads its authenticated
   results API; polling the API must never initiate a test.
4. **Native Home Assistant cards and Recorder** provide the home widget, recent
   history and a detail dashboard. No HACS dependency, custom frontend component,
   iframe, MQTT broker, Prometheus or Grafana is required.

The FRITZ!Box is a **Vodafone FRITZ!Box 6591 Cable in routing mode**, with the
MikroTik as its only client. These facts and its address are operator-confirmed.
Home Assistant runs in Kubernetes. No Prometheus or Grafana instance exists.

The FRITZ!Box measurement point therefore covers household WAN traffic, subject
to acceptance against its Online Monitor. It can also include FRITZ!Box-originated
traffic. MikroTik provides the downstream breakdown that FRITZ!Box cannot see
behind its single routed client. Do not attempt per-household-client attribution
from FRITZ!Box's client list. Scheduled speed tests remain a separate active
measurement; neither router needs to run the test process.

```mermaid
flowchart LR
    ISP[Vodafone cable] <--> FB[FRITZ!Box 6591\n192.168.178.1]
    FB <--> MT[MikroTik\nsfp-sfpplus1]
    MT <--> K8S[Kubernetes / VLAN400]
    FB -->|physical link rates + total current traffic| HA[Home Assistant]
    MT -->|WAN IPFIX| FC[GoFlow2 + aggregate API]
    K8S --- FC
    FC -->|client IP or VLAN current traffic| HA
    K8S --- ST[Speedtest Tracker\nscheduled Ookla tests + SQLite]
    ST -->|read-only results API| HA
    HA --> HOME[Home-view Internet widget]
    HA --> DETAIL[Internet detail dashboard]
```

### Measurement ownership

| Display | Meaning | Source | Cadence |
|---|---|---|---|
| Physical cable link ↓ / ↑ | FRITZ!Box-reported physical down/up link rates, after validation | FRITZ!Box API | Native integration polling |
| Provider capacity ↓ / ↑ | Provisioned connection profile; separate utilization denominator | FRITZ!Box API, explicitly labeled tariff fallback only if necessary | Native integration polling |
| Traffic now ↓ / ↑ | Current receive/send rate at the WAN measurement point | FRITZ!Box API | Approximately 30 seconds |
| Client IP / VLAN traffic | Current bidirectional traffic at the MikroTik measurement point; scope explicitly labeled | MikroTik WAN accounting, according to section 5a | 10-second HA refresh; 60 s average, 60 s delay |
| Utilization ↓ / ↑ | Current traffic divided by the validated connection capacity, per direction | HA templates | On source update |
| Last speed test ↓ / ↑ | End-to-end throughput from one Kubernetes node to an external test server | Ookla through Tracker | Every 6 hours |
| Test ping / jitter | Latency during that particular test | Same test result | Every 6 hours |
| Ethernet uplink | Negotiated MikroTik–FRITZ!Box Ethernet rate, a separate diagnostic | Initial link inventory; optional later telemetry | Discovery / on demand |

A speed test measures achievable throughput while generating load. It does not
measure ordinary utilization. Cable profile, Ethernet link speed, tariff and
speed-test throughput must not share one ambiguous “Internet speed” value.

### Alternatives and rationale

| Option | Decision |
|---|---|
| FRITZ!Box + MikroTik telemetry + Tracker + HA | Selected sources. FRITZ uses the native integration; MikroTik exports IPFIX to a small Kubernetes collector/aggregate API, with a controlled FastTrack change. |
| Linked `speedtest-exporter` + Prometheus | Suitable when Prometheus already exists. Here it adds a database/query bridge for one feature or requires custom result caching. |
| Native HA Speedtest.net | Smallest footprint, but uses Python `speedtest-cli`, not the official Ookla CLI. Keep as an explicitly accepted fallback if avoiding the Tracker workload is more valuable than measurement consistency. |
| Speed test inside MikroTik | Defer. Shares CPU/memory with routing, DNS and other router containers; adds router lifecycle work and can measure container/CPU limits. |
| Full kube-prometheus-stack + Grafana | Separate future platform task; unnecessary for this widget. |

The linked exporter runs tests on `/metrics`; its source adds optional cache and
timeout settings, but those are not an independent scheduler. Frequent consumers
and cache expiry require care. Never use that endpoint as a health probe.
See [exporter documentation](https://docs.miguelndecarvalho.pt/projects/speedtest-exporter/)
and [exporter source](https://github.com/MiguelNdeCarvalho/speedtest-exporter/blob/main/src/exporter.py).
The [HA Speedtest.net documentation](https://www.home-assistant.io/integrations/speedtestdotnet/)
identifies its Python client and warns about measurement inconsistencies.

## 2. Repository baseline and boundaries

Read `AGENTS.md`, `README.md`, this workplan and the listed subsystem documents
before implementation. Start with `git status --short`; preserve unrelated work.
Implement declarative files and offline verification only. All live configuration,
credential provisioning, Argo syncs and actual speed tests are operator-run.

| Evidence | Implementation consequence |
|---|---|
| `kubernetes/apps/home-assistant/statefulset.yaml`: image `2026.9.4`, one replica, normal pod network | Target this HA version; do not upgrade it as part of this task. |
| `home-assistant/local-pvc.yaml`: 5 GiB local retained PV on `talos-worker-02`, mounted at `/config` | Preserve volume, affinity and all existing application configuration. This is not the older CSI-backed HA design. |
| `kubernetes/argocd/gitops.yaml` and `kubernetes/gitops/home-assistant.yaml` | Root Application is `gitops`; the flat catalog contains paired AppProject/Application manifests. |
| `docs/gitops.md`: manual sync, no automatic pruning | Preserve ownership and retention; no separate direct apply of Argo-managed workloads. |
| `01-interfaces.rsc`, `06-interface-lists.rsc` | FRITZ!Box-facing WAN is `sfp-sfpplus1`; do not assume `ether1`. |
| `docs/addressing.md` | Nodes are on VLAN400, `.40.40/.40.41/.40.42`; router `.40.1`; NAS `.40.5`; service space `10.40.0.0/24` is separate. |
| `kubernetes/synology-csi/storageclass.yaml` | `synology-block`, iSCSI/ext4, `Retain`, `WaitForFirstConsumer` is available in source for a new Tracker claim. |
| `terraform/vault/variables.tf` | An HA ESO role is already declared. Preserve it; add only the Tracker and Internet-traffic workload roles. Verify live availability separately. |

The HA README still contains older image/storage details and obsolete
`home-cloud` / `home-cloud-gateway` sync instructions. Do not copy those commands.
`kubernetes/verify-gitops.sh`, referenced in repository instructions, is absent
from the inspected tree. Use scoped local validation and report that gap; do not
claim that script passed or rebuild an unrelated whole-repository verifier.

Relevant references:
[HA deployment](../kubernetes/apps/home-assistant/README.md),
[addressing](addressing.md), [GitOps](gitops.md),
[secret management](secret-management.md),
[CSI](../kubernetes/synology-csi/README.md),
[router](../network/mikrotik-rb5009upr/README.md).

## 3. Discovery gate

Record the following in `kubernetes/apps/speedtest-tracker/README.md` and the HA
integration runbook. Unknown values remain explicit prerequisites; they must not
be replaced with plausible-looking defaults or fabricated entity IDs.

| Input | Required evidence / decision |
|---|---|
| FRITZ!OS and Vodafone tariff | Firmware version and contracted down/up rate; no firmware upgrade in this task. |
| FRITZ!Box capacity fields | Compare API connection and physical-link fields with Internet → Cable Information / Online Monitor. Identify which pair represents the provisioned connection. |
| MikroTik attribution | Actual RouterOS version, FastTrack state, IPv4/IPv6 scope, available counters and sample coverage. Select per-IP or VLAN mode using section 5a. |
| MikroTik traffic scope | Internet-only is confirmed. Resolve FastTrack coverage before selecting the client/VLAN accounting path; interface totals are not a fallback. |
| HA entities | Actual FRITZ entity IDs, native units, availability and timestamp behavior. Mapping must be explicit. |
| API reachability | HA pod → `192.168.178.1`, actual TR-064/status endpoints and ports, certificate behavior, observed NAT source. |
| Home-view type | Editable Lovelace/Sections view or built-in Home dashboard; exact URL/path and supported customization in HA `2026.9.4`. |
| HA configuration includes | Sanitized existing `homeassistant.packages`, `lovelace`, `rest`, `template` and Recorder configuration. Never dump `/config`, `.storage` or `secrets.yaml`. |
| Test node | Wired link, architecture, available CPU, no VPN/exit-node egress; eligible for the selected storage. |
| Tracker pin | `ghcr.io/linuxserver/speedtest-tracker:v1.15.1-ls180@sha256:3851956ddff5b230a096c5414bfdf005e91aff3af48da9bcb4327dc41eff49e4` is the upstream multi-architecture package manifest; verify selected node architecture and runtime before sync. |
| API contract | Confirm the pinned release's response wrapper, numeric units, statuses, timestamp timezone and filtered latest-result behavior against fixtures. |

The [image release](https://github.com/linuxserver/docker-speedtest-tracker/releases/tag/v1.15.1-ls180)
was published on 2026-11-08. Its [upstream GHCR package](https://github.com/linuxserver/docker-speedtest-tracker/pkgs/container/speedtest-tracker)
lists the pinned multi-architecture digest; runtime suitability remains unverified.
If the pin is unsuitable, document a
specific replacement and its API differences rather than using `latest`.

Treat the 6591–MikroTik Ethernet segment as a potential bottleneck: verify 1 Gbit/s
full duplex and the FRITZ port's Power Mode. Do not infer usable WAN throughput
from the RB5009 SFP+ port name. A 1 Gbit/s Ethernet path cannot deliver 1 Gbit/s of
application payload after overhead, even if Vodafone overprovisions the cable
profile. See [FRITZ!Box 6591 LAN guidance](https://fritz.com/apps/knowledge-base/FRITZ-Box-6591-Cable/241_langsame-lan-verbindung-zur-fritz-box).

Default test placement: prefer `talos-worker-03` to avoid placing a benchmark
beside HA on worker-02, but verify competing workload load and NIC capacity.
Once selected, use required node affinity for that exact benchmark node, plus
the existing iSCSI eligibility label if using CSI. A node change changes the
measurement baseline and requires re-acceptance. Do not silently fail over a
benchmark between dissimilar nodes. If worker-03 lacks headroom, select a measured
alternative in this gate; do not buy hardware or migrate workloads.

## 4. Work packages and deliverables

Complete in order. Each package has a reviewable output and an exit condition.

| Package | Files / output | Exit condition |
|---|---|---|
| A — Inventory | HA integration README; sanitized entity mapping; selected node and image pin | All discovery decisions recorded or named as deployment blockers. |
| B — Passive telemetry | HA package templates and native FRITZ setup procedure | Capacity, traffic and utilization semantics proven with fixtures; no active test dependency. |
| B2 — MikroTik breakdown | WAN/interface mapping, collector package, HA traffic sensors and scoped router telemetry source/runbook | Internet-only IP attribution or WAN-only VLAN fallback; FastTrack coverage, direction and counter resets verified. |
| C — Scheduled tests | Tracker Kustomize package, AppProject/Application, Vault role and ESO resources | Renders locally; schedule, persistence, network scope and security context documented. |
| D — HA result ingestion | REST sensors, normalization, stale/status templates, secret header mount | Success, running, failure, missing and stale fixture cases pass. |
| E — Widget/dashboard | Native home-card fragment and Internet dashboard YAML | All target entities map to the contract; mobile/desktop and failure-state acceptance steps supplied. |
| F — Handoff | Verification script, fixture tests, deployment/rollback runbooks, README links | No unresolved fabricated values, secret payloads or automatic deployment; checks and remaining live gates recorded. |

Suggested file layout:

```text
kubernetes/apps/speedtest-tracker/
  README.md
  kustomization.yaml
  namespace.yaml
  deployment.yaml
  service.yaml
  pvc.yaml
  vault-store.yaml
  external-secret.yaml
  network-policy.yaml
kubernetes/gitops/speedtest-tracker.yaml
kubernetes/apps/internet-traffic/  # IPFIX receiver + bounded aggregate API
  README.md
  kustomization.yaml
  namespace.yaml
  deployment.yaml
  services.yaml                 # router-only UDP receiver; internal HTTP API
  network-policy.yaml
  vault-store.yaml
  external-secret.yaml
  collector/                    # Dockerfile, adapter, pinned dependencies, fixtures/tests
kubernetes/gitops/internet-traffic.yaml
kubernetes/apps/home-assistant/internet/
  README.md
  package.yaml
  mikrotik.yaml                   # included by package.yaml; selected telemetry mode
  dashboard.yaml
  home-card.yaml
  fixtures/                       # synthetic, sanitized API/entity cases
  test_templates.py               # or an equivalent focused local test runner
  verify.py                       # local rendered-resource assertions
kubernetes/apps/home-assistant/vault-store.yaml       # if absent
kubernetes/apps/home-assistant/internet-secret.yaml
terraform/vault/variables.tf                         # add two roles; retain existing map
terraform/vault/tests/access.tftest.hcl               # extend scoped policy checks
docs/secret-management.md
README.md
```

Also update HA `kustomization.yaml` and `statefulset.yaml` for narrowly scoped
configuration and credential mounts. Do not edit unrelated networking, HA storage,
Matter, Cilium, Gateway or platform versions. For the selected MikroTik
accounting/export path, prepare an idempotent telemetry source
file under `network/mikrotik-rb5009upr/` using the next unused sequence number,
integrating its ordering/ownership with files07/09 and the router README. Keep
credentials outside that file. Prepare the selected FastTrack change separately
under section 5a's performance gate, not as a hidden side effect of telemetry setup.

## 5. Passive FRITZ!Box telemetry

### Integration and access

Use **FRITZ!Box Tools**, not FRITZ!SmartHome or an obsolete `fritzbox_netmonitor`
example. Configure the explicit IP; cross-VLAN discovery is unnecessary. Native
polling is approximately 30 seconds. Use a dedicated FRITZ user with the required
Settings permission; this is a configuration-capable credential, not a claimed
read-only account. Enable TR-064 app access and UPnP status information as required
by the integration. Do not enable independent port sharing, WAN management or
port-mapping controls for this task. Disable device tracking and unnecessary
control entities. Keep credentials in HA's private integration storage and its
encrypted backup. [Integration reference](https://www.home-assistant.io/integrations/fritz/).

Expected HA `2026.9.4` sensor-description keys:

| Key | Meaning in source | Native unit | Normalize to Mbit/s |
|---|---|---|---|
| `kb_s_received` / `kb_s_sent` | Current down/up traffic | kB/s | multiply by `0.008` |
| `max_kb_s_received` / `max_kb_s_sent` | Maximum connection down/up | kbit/s | divide by `1000` |
| `link_kb_s_received` / `link_kb_s_sent` | Physical link down/up | kbit/s | divide by `1000` |

Keys are not final entity IDs. Map the actual entities and verify their units;
do not guess an entity name from the device model. Source:
[pinned HA sensors](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/components/fritz/sensor.py).

The underlying library uses `GetCommonLinkProperties` fields
`NewLayer1DownstreamMaxBitRate` / `NewLayer1UpstreamMaxBitRate`; traffic uses
`GetAddonInfos` fields `NewByteReceiveRate` / `NewByteSendRate` in bytes/s.
Service variants can expose different maximum-rate values. Match the actual
Vodafone firmware's values to its UI before selecting the capacity pair.
[Library source](https://github.com/kbr/fritzconnection/blob/master/fritzconnection/lib/fritzstatus.py).

**Link/capacity acceptance gate:** expose physical-link down/up sensors separately
from provider-capacity sensors, even if this firmware reports equal values.
Validate the `link_kb_s_*` pair against the cable-link UI rather than choosing
the `max_kb_s_*` pair merely because its values resemble the tariff.
DOCSIS channel aggregate capacity, provisioned
customer rate and Ethernet rate are not interchangeable. Do not sum channel PHY
rates or label a generic 1000/1000 Ethernet response as cable capacity. If the
correct physical-link API values are unavailable, show “Physical link rate
unavailable”; do not populate those sensors from the tariff. An explicitly
configured tariff may supply utilization's denominator only with the visible
label “of tariff” and `capacity_source=tariff`. Never silently substitute a speed
test result. If native support is insufficient, document the specific missing
action before considering a small TR-064 adapter; do not start by scraping login
pages or writing a custom integration.

### Sensor contract

Use stable `unique_id` values prefixed `home_internet_`. Verify resulting entity
IDs at activation; pre-existing collisions require mapping, not deletion.

| Canonical entity ID | Unit / type | Semantics |
|---|---|---|
| `sensor.internet_physical_link_download` | Mbit/s | Validated FRITZ-reported physical cable downlink rate; no tariff substitution |
| `sensor.internet_physical_link_upload` | Mbit/s | Validated FRITZ-reported physical cable uplink rate; no tariff substitution |
| `sensor.internet_capacity_download` | Mbit/s | Validated cable profile, or explicitly labeled tariff fallback |
| `sensor.internet_capacity_upload` | Mbit/s | Same, upstream |
| `sensor.internet_download_now` | Mbit/s | Current traffic received from WAN |
| `sensor.internet_upload_now` | Mbit/s | Current traffic sent to WAN |
| `sensor.internet_download_utilization` | % | `100 × download_now / capacity_download` |
| `sensor.internet_upload_utilization` | % | `100 × upload_now / capacity_upload` |
| `binary_sensor.internet_wan_connected` | connectivity | FRITZ-reported WAN session state; not proof that all Internet destinations work |
| `sensor.internet_telemetry_status` | enum/text | `ok`, `unavailable`, or `capacity_unverified` |
| `sensor.internet_test_download` | Mbit/s | Last completed test's download; age shown alongside |
| `sensor.internet_test_upload` | Mbit/s | Last completed test's upload |
| `sensor.internet_test_ping` | ms | Last completed test's latency |
| `sensor.internet_test_jitter` | ms | Last completed test's ping jitter when present |
| `sensor.internet_test_last_success` | timestamp | Actual test timestamp, never HA poll time |
| `sensor.internet_test_latest_status` | enum/text | Most recent attempt's status, separate from last success |
| `sensor.internet_test_server` | text | Last successful server name/ID |
| `binary_sensor.internet_test_stale` | problem | No success, or success older than 13 hours |

Set numeric data-rate entities to `device_class: data_rate`, use `Mbit/s`, and
set `state_class: measurement` for changing measurements where supported.
Use duration device class for ms latency. Keep textual states and timestamps
out of numeric statistics. Capacity provenance belongs in a stable attribute
and visible explanatory text.

Rules for templates:

- Validate numeric, finite inputs and positive capacity before division.
- Missing/unknown/unavailable input produces unavailable output, not `0`.
- True zero traffic is a valid idle reading.
- Keep direction definitions consistent: WAN RX = household download,
  WAN TX = household upload.
- Preserve values above 100% for diagnosis; clipping a visual gauge must not
  clip the underlying measurement. Use text values by default.
- Do not infer staleness from `last_changed`: constant traffic and capacity can
  be legitimate. Use integration availability and successful-report freshness
  if reliably exposed by the pinned HA version. Do not fabricate a heartbeat.
- Do not mark WAN disconnected merely because the telemetry API or a test server
  is unavailable. Surface these as different states.

## 5a. MikroTik Internet traffic by client IP or VLAN

### Selection and accuracy gate

**Confirmed scope: Internet traffic only.** Prefer per-client IP attribution;
fall back to per-VLAN attribution if client identity cannot be resolved reliably.
Both modes must count WAN traffic only. Local NAS, inter-VLAN, router-management
and same-VLAN transfers must not inflate either view. Record
`traffic_scope=internet` and `granularity=client_ip` or `vlan` in the runbook and
returned data. A VLAN interface graph is not an acceptable substitute.

Source file09 enables `WAN FastTrack`. MikroTik documents that FastTracked traffic
bypasses Traffic Flow and normal firewall/queue accounting. A NetFlow/IPFIX
collector alone therefore cannot promise full traffic attribution. Do not deploy
one and call its partial samples “actual consumption”. Do not run continuous
Torch/sniffer sessions or add simple queues merely to obtain counters; those can
change the forwarding path. [RouterOS packet flow](https://help.mikrotik.com/docs/spaces/ROS/pages/328227/Packet%2BFlow%2Bin%2BRouterOS).

| Method | Plan decision |
|---|---|
| Traffic Flow/IPFIX → Kubernetes collector | Selected per-IP approach, conditional on the FastTrack/performance gate below. Aggregate the same WAN-filtered records by VLAN for fallback. |
| Poll connection table / per-connection rates | Optional bounded feasibility check with FastTrack preserved, not the default authoritative meter. Short connections can disappear between polls; coverage needs proof. |
| SNMP VLAN interface counters | Diagnostic only. Includes local routed traffic and cannot establish each VLAN's Internet usage. |

RouterOS exposes `orig-bytes`, `repl-bytes` and FastTrack-specific counters. Their
existence does not establish how totals overlap on the installed release. Do not
blindly add them together. A polling experiment must cover long and short TCP/UDP
flows, NAT, IPv6, resets and connection churn; if coverage fails, reject it as
an authoritative meter rather than compensating with guessed multipliers.
[Connection counters](https://help.mikrotik.com/docs/spaces/ROS/pages/130220087/Connection%2Btracking).

### FastTrack and performance decision

The selected design permits preparing a controlled FastTrack change; live
activation remains operator-run and conditional on performance acceptance.
Complete software flow accounting requires the measured traffic to traverse the
accounting path. Prepare a reviewable file09 change scoped to the measured WAN
traffic, with throughput/CPU/latency acceptance and rollback. A subset exclusion
measures only that subset; whole-house attribution needs complete coverage.
Changing granularity to VLAN does **not** remove this constraint.

For whole-house coverage the owned `WAN FastTrack` rule must be disabled. File09
keeps the rule enabled until the performance gate passes. The cutover disables the
rule by its comment, outside file09. Rollback enables it the same way. The
commands are in section 11, phase B. An import of file09 enables the rule again.
After acceptance, change file09 to the disabled state, keeping the rule
identity and order and the following established/related accept rule. Inventory
any other acceleration affecting the measured IPv4/IPv6 path before activation;
do not alter unrelated rules or use the previously rejected `hw-offload` parameter.

Existing FastTracked sessions can persist until expiry. Test fresh connections
and allow old sessions to expire; do not flush conntrack. Reject activation if
representative full-speed traffic, concurrent household use and CPU/latency
measurements show insufficient headroom. If the change fails acceptance,
restore FastTrack and show “Client/VLAN Internet attribution
unavailable”; FRITZ totals, physical-link readings and scheduled tests still work.
No partial counters or local-traffic totals may be presented as that feature.

Capture an acceleration-enabled baseline before the change, without Torch or
sniffers. Initial acceptance targets: no more than 10% sustained throughput loss
under comparable tests, no sustained router CPU above 80%, no packet loss or
material latency regression under representative concurrent use. These are
deployment gates, not promises about RB5009 capacity. Record measured results;
if the baseline already exceeds a limit, resolve the test conditions first.

### Collector implementation contract

Use **GoFlow2 v2.2.7** as the IPFIX decoder and a small Python adapter for bounded
in-memory aggregation and a read-only JSON API. GoFlow2 emits normalized JSON;
it does not supply the HA aggregate API. Run its binary as a supervised child,
consume stdout through a pipe, and never send raw flow records to container logs.
Restrict its listener to NetFlow/IPFIX UDP2055, disable unused sFlow listeners,
and use its field mapping configuration for any required NAT/interface fields.
Do not write an IPFIX decoder or introduce Kafka, ClickHouse, Prometheus or Grafana.
[Pinned decoder](https://github.com/netsampler/goflow2/tree/v2.2.7).

Package as one Deployment replica in namespace/Application `internet-traffic`,
Recreate strategy, with a locally reproducible image build. Pin the decoder
release artifact/checksum, Python base and final image digest before deployment;
building/publishing the final image remains operator-run. Start with requests
`100m` CPU / `128Mi` memory, memory limit `512Mi`, no CPU limit; measure under load.
Run non-root, drop all capabilities, use RuntimeDefault seccomp, read-only root
filesystem and no service-account token. A bounded `emptyDir` is sufficient;
restart clears the recent window and reports warming-up. HA keeps VLAN history.
Bound queue sizes, input-line lengths and retained aggregation state as well as
client count; oversized/malformed records produce a coverage error, not unbounded
memory use. Keep raw stdout internal to the adapter and sanitize decoder errors.

Expose only UDP2055 through a Cilium LoadBalancer with a reserved unused
`10.40.0.0/24` address, recorded in `docs/addressing.md` before deployment. The
router exports from `.40.1`; accept only that source, verifying source preservation
and NetworkPolicy behavior with Cilium. No public port-forward or Gateway route.
The aggregate HTTP API uses ClusterIP TCP8080, HA-only ingress and a dedicated
read credential from Vault/ESO. Add role `eso-internet-traffic`, prefix
`home-cloud/internet-traffic/*`; keep HA's API token in its existing workload
prefix. Do not give the receiver administrative router credentials.

Implement authenticated `GET /v1/current` returning schema version, sample/window
times, coverage status, IPv4/IPv6 coverage, fixed VLAN rows, top clients and other/
unattributed totals. `GET /healthz` checks process health only; decoder exit or
adapter failure fails the probe, but no WAN traffic does not restart the pod.
Use a bounded 5-minute aggregation buffer and at most 4096 tracked client IPs;
overflow must mark coverage incomplete rather than silently evicting bytes.
Test decoder/NAT mappings with synthetic IPFIX and sanitized firmware fixtures
before finalizing the schema; fail closed on unsupported templates.

Export both address families, interface IDs, pre/post-NAT identity and flow byte/time
fields, with sampling disabled. Target an active export timeout of 30 seconds
and inactive timeout of 15 seconds; validate firmware support and load. Poll
aggregated data from HA every 10 seconds. Display “Recent Internet traffic ·
60 s average, 60 s delay”, not instantaneous packet rates. Compute rates from flow intervals,
not simply bytes received in one export burst. Show a 60-second average; interval
allocation within a flow record is an estimate, not packet-level timing. Verify
whether exported counters are per-record deltas or cumulative before summing.
Missing templates, dropped exports, clock/reset discontinuities and stale data
invalidate coverage; they are not zero.
[Traffic Flow/IPFIX](https://help.mikrotik.com/docs/spaces/ROS/pages/21102653/Traffic%2BFlow).

Prove exporter liveness separately from data volume, using supported periodic
template/export signaling. If idle export behavior cannot distinguish an empty
window from a failed exporter, mark coverage unknown instead of reporting zero;
record the required liveness mechanism before activation. Repeated HA polling
must not freshen an old source timestamp.

Classify WAN traversal using the verified input/output interface IDs for
`sfp-sfpplus1`, and recover the internal client address before aggregation. For
upload, bytes travel **from the client to WAN**; for download, **from WAN to the
client**. NAT alone or “destination is public” is not a WAN classifier. Never
count both pre/post-NAT or ingress/egress observations as separate traffic.
Keep router-originated/unattributed traffic in a separate bucket.

| VLAN | Exact routed interface | IPv4 client subnet |
|---|---|---|
| 1 — Management | `vlan1-mgmt` | `192.168.88.0/24` |
| 100 — Home | `vlan100-trusted` | `192.168.100.0/24` |
| 200 — Guest | `vlan200-guest` | `192.168.200.0/24` |
| 300 — IoT | `vlan300-iot` | `192.168.30.0/24` |
| 400 — Home Cloud | `vlan400-home-cloud` | `192.168.40.0/24` |

Resolve interface IDs by name; do not hardcode guessed IDs. For IPv6, use the
observed LAN-facing interface/prefix inventory, including delegated global
prefixes; RFC1918 matching cannot classify IPv6 clients. Unknown interfaces or
identities go into an explicit unattributed bucket. DHCP names are display
metadata, not stable identity; IPv6 privacy addresses remain separate unless
there is evidence to group them. Kubernetes pod SNAT and VPN tunnels may expose
a node/router identity instead of the original client; do not invent per-pod or
tunneled-client attribution.

Return bounded top-10 current-client rows plus “other clients” and fixed VLAN
totals. Do not create unbounded HA entities or metric labels per connection/IP.
For each row return client IP or VLAN ID, upload/download Mbit/s, window start/end,
sample time and coverage status. Expose fixed HA entities
`sensor.internet_vlan_<id>_download` / `sensor.internet_vlan_<id>_upload` and
`sensor.internet_mikrotik_telemetry_status`; keep dynamic top clients in bounded
attributes rendered by native Markdown. Record VLAN history; exclude the dynamic
client list from Recorder by default. Keep raw destinations and flow histories
out of HA, logs and Git.

VLAN fallback aggregates the **same validated WAN-only data** using the LAN-side
interface. If the WAN accounting path fails, VLAN mode also fails; it cannot
repair missing FastTracked packets. Compare equal-window attributed + other +
unattributed totals against FRITZ WAN traffic, allowing documented overhead and
router-originated differences. Do not force agreement by scaling.

## 6. Speedtest Tracker workload

### Kubernetes configuration

Use namespace, Application, Deployment and Service name `speedtest-tracker`.
One replica with `strategy: Recreate`; no HPA. Use the selected pinned image and
benchmark-node affinity. Service is ClusterIP, named port `http`, TCP80 to the
container's HTTP port. No new LoadBalancer, NodePort, DNS name or Gateway route
is needed. Administrative access uses a temporary localhost port-forward.

Start with CPU request `250m`, memory request `256Mi`, memory limit `1Gi` and no
CPU limit: CPU throttling can bias the benchmark. Measure usage during acceptance
and adjust requests if necessary. Do not treat these budgets as measured needs.

Use `/api/healthcheck` for startup/readiness (3-second timeout; up to 5 minutes
startup). Use a conservative TCP liveness check on `http`; Internet or ISP failure
must not restart an otherwise healthy application. These checks establish process
availability, not scheduler operation. [Health endpoint](https://docs.speedtest-tracker.dev/other/health-check).

Use `automountServiceAccountToken: false`, `seccompProfile: RuntimeDefault`,
`allowPrivilegeEscalation: false`, no host networking, host ports, devices or
privileged mode. LinuxServer's s6 startup is not equivalent to a fully non-root
application. Start from the existing Grocy security-context pattern, test the
exact image, then retain only required capabilities. Do not set
`runAsNonRoot: true` or read-only root filesystem without proving startup works.
Document any root-at-startup exception; never relax the existing HA security
context to accommodate this separate workload.

Use a new 1 GiB RWO `synology-block` claim named `speedtest-tracker-data`, mounted
at `/config`. Retain Namespace/PVC with `Prune=false,Delete=false` and retain the
StorageClass reclaim behavior. Restrict scheduling to CSI-capable nodes using
`storage.home.antonu.org/synology-iscsi=true`. Do not reuse or resize HA's local
PV. SQLite history depends on the NAS; this is acceptable for monitoring and is
not independent HA. Back up the database consistently, the app configuration and
its encryption key to an independent encrypted backup. Retention is not backup.

### Application settings

Configuration targets:

```text
PUID=1000
PGID=1000
TZ=Etc/UTC
APP_TIMEZONE=UTC
DISPLAY_TIMEZONE=Europe/Berlin
DB_CONNECTION=sqlite
APP_URL=http://localhost:8088
PUBLIC_DASHBOARD=false
SPEEDTEST_SCHEDULE=17 */6 * * *
SPEEDTEST_SERVERS=<unset: automatic selection initially>
PRUNE_RESULTS_OLDER_THAN=0
```

`APP_URL` matches administrative port-forward access; internal HA requests use
the Service DNS name. Confirm the app does not redirect API requests to localhost.
The image provides x86-64/arm64 variants and stores SQLite under `/config`.
[Image configuration](https://docs.linuxserver.io/images/docker-speedtest-tracker/).
The cron schedule, display timezone and public-dashboard setting are described
in [Tracker settings](https://docs.speedtest-tracker.dev/getting-started/environment-variables).

Activate the schedule **only after** one supervised benchmark and acceptance.
For staging, leave `SPEEDTEST_SCHEDULE` empty. Verify the exact pinned release
does not schedule tests with an empty value. The cron schedule uses `DISPLAY_TIMEZONE`
(`Europe/Berlin`), so the slots are 00:17, 06:17, 12:17 and 18:17 Berlin time.
These slots do not fall on the DST change. The dashboard displays local time. Four daily tests are the initial policy, not
an ISP SLA check. Retain results without automatic deletion initially; monitor
database size before selecting an explicit retention period.

Tracker is the sole scheduler. Do not add a CronJob, HA polling-triggered test,
second instance or Prometheus-triggered test. Verify queue retries and overlap
behavior in the pinned release: one active test, bounded runtime, no tight retry
loop. If that cannot be established, keep scheduled activation blocked and
document the minimal upstream-supported correction.

Use automatic server selection initially and preserve actual server ID in each
result. Server changes affect comparability. A later fixed server needs measured
capacity and a documented outage/fallback policy. Do not configure a guessed
local server ID. Tag the benchmark path as the chosen Kubernetes node, not as a
measurement performed inside the cable modem.

Estimate transfer volume from measured per-test bytes. For illustration only,
1 Gbit/s download for 15 seconds is about 1.875 GB; four such downloads daily
would be about 225 GB in 30 days, before uploads and other test traffic. Actual
Ookla duration and volume vary. A speed test may congest the uplink and affect
calls/games; choose acceptable windows after the supervised test. Busy-hour
throughput includes household competition and must not automatically trigger an
“ISP fault” alert. Busy-aware scheduling is deferred, not falsely claimed.

### Secrets and authentication

- Add Vault role `eso-speedtest-tracker`, bound only to
  `speedtest-tracker/vault-eso`, reading `home-cloud/speedtest-tracker/*`.
- Store `APP_KEY` and initial admin credentials under
  `home-cloud/speedtest-tracker/app`. Use namespaced ESO resources and
  `secretKeyRef`; no Secret payloads in Git, fixtures, output or Terraform state.
- Set non-default admin credentials before exposing even the private UI.
- Generate an API token with **`results:read` only**. HA has no run-test ability.
  Token abilities are documented in [API authorization](https://docs.speedtest-tracker.dev/api/authorization).
- Store the HA token under `home-cloud/home-assistant/internet-monitoring`.
  Reuse the already declared HA Vault role; add namespaced ESO manifests if they
  are absent. Do not grant HA access to the Tracker admin/app-key prefix.
- Render a Secret file containing HTTP headers, mounted read-only in HA at
  `/config/internet-private/headers.yaml`; include it using HA `!include` in the
  REST configuration. It contains `Authorization: Bearer …` and
  `Accept: application/json`. YAML-quote generated strings correctly.
- Preserve HA's existing `secrets.yaml` and `.storage`. Do not replace either.
  Secret-file rotation requires a controlled HA configuration reload/restart
  appropriate to the pinned integrations; file projection alone does not prove
  the REST client re-read the credential.

The initial token is created only after Tracker starts. Stage HA's new Secret
mount after the token exists; do not make production HA depend on a missing Secret
and leave it Pending. Keep ESO resources and credentials on rollback; deleting
an ExternalSecret can garbage-collect its target Secret.

### Network requirements

| Source | Destination | Protocol / port | Direction and scope |
|---|---|---|---|
| HA pod | FRITZ!Box `192.168.178.1` | TR-064/status API; discover actual endpoints, commonly TCP49000/49443 | VLAN400 → routed WAN-side private LAN through MikroTik; established replies only |
| HA pod | `speedtest-tracker.speedtest-tracker.svc.cluster.local` | TCP80 | In-cluster authenticated result reads |
| MikroTik `.40.1` | Reserved Internet-traffic receiver VIP | UDP2055 | Router-originated IPFIX to one private Cilium Service; source-restricted |
| HA pod | `internet-traffic.internet-traffic.svc.cluster.local` | TCP8080 | Authenticated read-only current client/VLAN aggregates |
| Tracker pod | Cluster DNS | UDP/TCP53 | Existing DNS path; use actual CoreDNS selectors |
| Tracker pod | Ookla control/selected server and documented external-IP check | Outbound Internet traffic; verify exact protocols/ports for pinned CLI | Normal home WAN route; no inbound port-forward |
| ESO | Existing Vault | HTTPS443 | Existing platform secret-delivery path |
| Optional future Prometheus | Tracker Service | TCP80 `/prometheus` | Dedicated namespace/pod selector; no public exposure |

Apply ingress isolation to Tracker allowing only the HA pod selector in namespace
`home-assistant`, and any explicitly activated monitoring consumer. Do not add a
new default-deny policy to the entire HA namespace; it has unrelated integrations.
Administrative port-forward and kubelet probes need validation with Cilium.

Reuse existing Internet egress policy initially. Do not claim an invented static
server CIDR or port443-only policy supports Ookla. The scheduled test requires
changing external endpoints; a restrictive egress policy needs observed control
and data flows, including DNS and the external-IP check, before activation.
Do not create broad router accepts or weaken Guest/IoT policy. If FRITZ API
access fails, identify the exact route/NAT/source/port failure before preparing
a narrowly scoped rule. Prefer TLS with verified certificate trust; document any
firmware limitation rather than globally disabling certificate validation.

## 7. Home Assistant ingestion and configuration ownership

### Read-only API contract

Poll every **60 seconds**, timeout **10 seconds**, with the mounted headers.
Use two grouped REST resources; each request fans out into the needed sensors:

```text
http://speedtest-tracker.speedtest-tracker.svc.cluster.local/api/v1/results/latest
http://speedtest-tracker.speedtest-tracker.svc.cluster.local/api/v1/results/latest?filter%5Bstatus%5D=completed
```

The first describes the latest attempt, including failure/running. The second
retains the last completed test. The v1.15.1 controller supports that filter and
wraps a successful single result under `data`.
[Pinned controller](https://github.com/alexjustesen/speedtest-tracker/blob/v1.15.1/app/Http/Controllers/Api/V1/ResultsController.php).

For a response `r = value_json.data`, use:

| Value | Extraction |
|---|---|
| Download Mbit/s | `r.download_bits / 1_000_000` |
| Upload Mbit/s | `r.upload_bits / 1_000_000` |
| Ping ms | `r.ping` |
| Jitter ms | `r.data.ping.jitter`, if present |
| Actual test time | `r.data.timestamp`, ISO8601 timestamp from the result |
| Status | `r.status` |
| Server | `r.data.server.id` and `r.data.server.name` |
| Transfer volume | `r.download_bytes` and `r.upload_bytes`, when present |

Do not parse human-readable bandwidth strings or confuse bytes transferred with
bytes/second. The resource exposes both. `created_at`/`updated_at` in this release
are timezone-less strings; if used for attempt metadata, parse under the explicitly
configured UTC app timezone. They are not a substitute for the test timestamp.
[Pinned resource](https://github.com/alexjustesen/speedtest-tracker/blob/v1.15.1/app/Http/Resources/V1/ResultResource.php).

Handle `waiting`, `started`, `checking`, `running`, `benchmarking`, `completed`,
`failed` and `skipped`; unknown future values remain visibly unknown.
[Pinned status enum](https://github.com/alexjustesen/speedtest-tracker/blob/v1.15.1/app/Enums/ResultStatus.php).

Keep only allowlisted attributes in HA. Do not store the full response, which
can include public/private IPs, MAC addresses, ISP metadata and result links.
Read results in HA's backend, never with a browser-exposed token.

### Freshness and failure behavior

- Never tested / HTTP404 / no completed result: throughput unavailable and
  “No completed test yet”. No zero-valued speed.
- Test in progress: retain the previous completed result and timestamp, label
  “Test running”; live traffic may show the test itself.
- Latest attempt failed/skipped: show that status separately; a retained previous
  result remains explicitly “Last successful test”, not a new success.
- Latest success older than 13 hours: mark stale. After two missed six-hour slots
  there is one hour of margin. This threshold is a chosen policy, not upstream behavior.
- API timeout/401/403/malformed JSON: report collector/auth/data failure; do not
  relabel it as a disconnected ISP. Last historical values, if retained, are
  visibly unavailable/stale and never acquire a new test timestamp.
- Polling the same result repeatedly, including after HA restart, must not reset
  its age or manufacture new test events. Use result ID and test timestamp.
- Future/invalid timestamps are a data error, not “just now”.

Use the [REST integration](https://www.home-assistant.io/integrations/rest/) for
shared polling and [template entities](https://www.home-assistant.io/integrations/template/)
for validation, availability and derived values. No Python sidecar, custom HA
integration or Prometheus-to-HA bridge is required.

### Configuration delivery

Generate a ConfigMap from reviewed `internet/package.yaml`, `dashboard.yaml` and
`home-card.yaml`. Mount it as a new directory `/config/repo-internet` read-only.
Do not mount over `/config`, `configuration.yaml` or an existing configuration
directory. Check for an existing path collision before activation. Avoid
`subPath` for whole-directory projections; preserve current volume names and PV.

Document a small manual merge into the existing private `configuration.yaml`:

```yaml
homeassistant:
  packages:
    internet_monitoring: !include repo-internet/package.yaml

lovelace:
  dashboards:
    internet-dashboard:
      mode: yaml
      title: Internet
      icon: mdi:wan
      show_in_sidebar: true
      filename: repo-internet/dashboard.yaml
```

This is a **merge example**, not a replacement file. If the existing packages
key uses `!include_dir_named`, preserve that structure and add one reviewed
include file to its existing directory. Do not create duplicate top-level keys.
Record exactly which private file/include is changed and how to restore it.
ConfigMap projection does not reload HA configuration; use a planned reload or
restart after configuration validation. Check generated ConfigMap-name hashing:
if it changes the StatefulSet template, the Argo sync itself may restart HA.

The home-card fragment is pasted into the existing editable home view through
its supported editor; it is not automatically installed by mounting the file.
The separate dashboard is Git-owned, while the existing home view keeps its
current UI/YAML owner. Never edit `.storage` directly or replace the whole home
dashboard. If it is the built-in Home dashboard, use only customization supported
by HA `2026.9.4`; if arbitrary cards are unsupported there, record that blocker and
prepare an editable home dashboard without switching the user's default or
claiming the requested home-view widget is complete.

Recorder: preserve the current database and retention configuration. Record the
normalized traffic, utilization, fixed VLAN and test sensors; exclude dynamic
client-list entities and raw ingestion entities
and frequently changing age-text helpers where practical without changing global
filters unintentionally. Do not purge data or migrate the database. The existing
5 GiB HA volume makes retention and disk-growth checks material. History and
long-term statistics have different resolution; do not imply 30-second historical
precision after aggregation. [Recorder reference](https://www.home-assistant.io/integrations/recorder/).

## 8. Dashboard and home widget specification

Audience: household user checking current traffic and connection quality at a
glance, with detailed diagnostics one tap away. Use HA's existing theme,
typography, light/dark modes and native interaction patterns. This is a compact
operational addition, not a redesign of the existing home view.

### Home widget

Build a single native `vertical-stack` fragment using a heading/Markdown summary,
two Tile cards in a grid for current rates, a compact Entities card for secondary
values, and a navigation Button to `/internet-dashboard/overview`.
Use conditional text for unavailable, failed and stale states. Do not use a
custom card solely to make a progress bar. The following values are **synthetic
layout examples**, not measurements:

```text
Internet                                      WAN connected

↓ Download now                 ↑ Upload now
42.6 Mbit/s                    3.2 Mbit/s

Utilization                    ↓ 4.3%    ↑ 6.4% of provider capacity
Physical cable link            ↓ 1100    ↑ 55 Mbit/s
Provider capacity              ↓ 1000    ↑ 50 Mbit/s
Top Internet client            192.168.100.60 · ↓ 30.1 ↑ 1.4 Mbit/s
Last successful test           ↓ 925     ↑ 47 Mbit/s
Test age                       2 h ago · latest attempt completed

[ Internet details → ]
```

The client row uses MikroTik's recent average and displays its source age; it
does not imply synchronization with the FRITZ current-rate sample. In VLAN mode,
replace it with the top VLAN. If accounting is unavailable, display that status.

Priority: current download/upload first; physical link, provider capacity and
last test secondary. Direction arrows always accompany words. Never encode meaning only
in color. Do not label high utilization as a fault. No action on the widget
starts a test; navigation and more-info are the only interactions.

On a narrow phone, preserve both rate values without truncating units; secondary
labels may wrap. If two Tiles become cramped, stack them rather than reducing
font size. Maintain comfortable touch targets and keyboard access. Show
“Telemetry unavailable” separately from “WAN disconnected”. An old benchmark
can remain visible only with its age and stale/failure indicator.

### Internet detail dashboard

Native Sections view, path `overview`, maximum two columns on desktop and one on
phones. Do not require newer card features than HA `2026.9.4` supports.

1. **Connection:** WAN session status, separate FRITZ physical-link and provider
   capacity rates, capacity source, tariff if known, benchmark node and known
   Ethernet-path constraint.
2. **Traffic now:** down/up rates and utilization; native history graphs for the
   last hour and 24 hours. Split upload/download charts where the asymmetry makes
   the smaller series unreadable; use the same direction colors throughout.
3. **Internet consumers:** MikroTik top-10 client IPs, separate down/up Mbit/s,
   VLAN and measurement age; sort by download by default and provide an upload
   ranking. Use bounded native Markdown tables, no custom card dependency. Show
   fixed VLAN WAN totals below, plus other/unattributed traffic and coverage state.
   In fallback mode, omit client rankings and label “Internet traffic by VLAN”.
   Local traffic must not appear here. Include fixed-VLAN history without creating
   a long-term per-IP activity database.
4. **Last successful test:** down/up, ping, jitter, exact timestamp, age, server,
   latest attempt state and optional bytes transferred.
5. **History:** seven-day HA history of last-reported test results, clearly labeled
   as a held value between tests. Do not present repeated polling samples or
   hourly averages as separate benchmarks. Tracker retains the actual run history;
   a richer per-run chart is a later optional enhancement.
6. **Diagnostics:** source availability, polling cadence, schedule/timezone and
   brief explanation of capacity vs traffic vs test. Do not show credentials,
   public IPs, MACs, raw API responses or deployment commands here.

Use built-in cards only for v1. Keep the existing home view layout intact and
save a sanitized copy of the changed fragment for rollback. Validate actual
renders on approximately 390 px mobile and 1440 px desktop, light/dark themes,
with long server names, zero traffic, rates over 1000 Mbit/s, failed/stale data
and missing capacity. YAML parsing alone does not validate Lovelace rendering.

## 9. Optional monitoring expansion

Do not install Prometheus/Grafana in this implementation. If added later:

- Scrape Tracker's cached `/prometheus` endpoint every 60 seconds with a
  10-second timeout; keep Tracker as the sole six-hour test scheduler. Validate
  metric names/labels against the pinned version before recording rules.
  [Tracker Prometheus endpoint](https://docs.speedtest-tracker.dev/settings/data-platforms/prometheus).
- Export only this feature's HA entities through authenticated `/api/prometheus`.
  The [HA Prometheus integration](https://www.home-assistant.io/integrations/prometheus/)
  exports HA state; it does not import PromQL into HA. Preserve authentication
  and existing metric allowlists. Keep the widget's direct data path.
- Export actual test time/freshness independently if Tracker does not provide it.
  `timestamp(metric)` after repeated cached scrapes is scrape time, not test time.
  Scrape success likewise does not prove a new benchmark succeeded.
- Grafana panels: traffic and utilization per direction, cable-profile changes,
  test throughput with test/server metadata, latency, and stale/failed collection.
  Provision JSON with stable UIDs and a datasource input; do not embed Grafana
  anonymously into HA.
- If raw WAN counters are needed, use a scoped SNMPv3 authPriv account and
  64-bit interface counters on `sfp-sfpplus1`, resolved by `ifName`, not a guessed
  `ifIndex`. Use `rate(ifHCInOctets[2m]) * 8` for down and
  `rate(ifHCOutOctets[2m]) * 8` for up after validating exporter labels and reset
  behavior. Interface counters avoid relying on FastTrack-bypassed firewall
  accounting; validate actual hardware/software counting. Scope UDP161 to the
  collector source and do not alter FastTrack. See [RouterOS SNMP](https://help.mikrotik.com/docs/spaces/ROS/pages/8978519/SNMP).

If choosing the originally linked exporter instead, use exactly one authorized
scraper, a low test cadence and appropriate process/scrape timeouts. With multi-hour
scrapes, ordinary instant queries lose the samples after Prometheus's lookback
window; use deliberate range selection and actual test-time/failure metadata,
not the default instant gauge. Repeated cache scrapes also need true test age.
Do not add global lookback changes to solve one job.
[Prometheus query semantics](https://prometheus.io/docs/prometheus/latest/querying/basics/).

RouterOS speed-test container deployment remains a separate alternative. It requires
an ARM64 image/runtime check, isolated VETH/addressing, storage/lifecycle ownership,
CPU headroom and comparison against an external wired host. The existing
Kubernetes cluster removes the need to add that work to the routing appliance.

## 10. Validation

### Offline checks

Provide a focused local verifier. It must not contact a cluster, execute a speed
test, enable integrations or load live credentials. Render each changed local
Kustomization with standalone `kustomize build`; validate the flat Argo YAML
separately. Do not point `kubectl apply --dry-run=server` at production.

Assertions:

- Exactly one Tracker Deployment replica, Recreate strategy and benchmark-node
  affinity; pinned image including digest, no `latest` tag.
- Tracker and aggregate HTTP API are ClusterIP-only; the IPFIX LoadBalancer
  exposes only UDP2055 to the router source. Verify namespace/labels/ports/probes;
  no hostNetwork, privileged container or mounted Kubernetes service-account token.
- New RWO PVC uses `synology-block`; retention annotations present; HA local PV,
  affinity and current version unchanged.
- Argo AppProject permits only the required source repository, destination and
  rendered kinds. No automatic sync/prune or cascading finalizer.
- ESO resources reference the intended namespace/role/path/key names and preserve
  existing roles. No Secret `data`/`stringData` payloads appear in source fixtures
  or output. Test secret templates only with disposable synthetic values.
- HA includes have no duplicate YAML keys or entity unique IDs; header file is
  referenced, not embedded; all dashboard entities belong to the declared contract.
- Requests, health probes and template evaluation never call a run-test endpoint.
- MikroTik collector fixtures verify NAT identity/direction, IPv4/IPv6, interface
  remapping, exported counter semantics, duplicate/lost records, decoder/template
  failures, timestamps, memory bounds and restart warm-up. No raw flow logging.

Minimum semantic fixture suite:

| Input | Required result |
|---|---|
| FRITZ 125000 kB/s; capacity 1000000 kbit/s | 1000 Mbit/s traffic, 1000 Mbit/s capacity, 100% utilization |
| FRITZ 400 kB/s; upstream capacity 50000 kbit/s | 3.2 Mbit/s, 50 Mbit/s, 6.4% |
| Unknown, null, nonnumeric or zero capacity | Utilization unavailable, no divide-by-zero or synthetic zero |
| Valid zero current traffic | 0 Mbit/s and 0% |
| Traffic above reported capacity | Raw utilization above 100% remains visible |
| Physical rate differs from provisioned rate | Both remain visible; tariff never fills a missing physical-link sensor |
| Client upload/download through WAN with NAT | Correct internal client and VLAN attribution, counted once per direction |
| Home↔NAS transfer or same-VLAN transfer | No increase in client/VLAN Internet totals |
| IPv6 client with global address | Correct LAN-interface/VLAN attribution without RFC1918 assumptions |
| Missing IP identity but valid WAN and LAN interface | VLAN-only attribution; no invented client IP |
| Missing templates, stale export or counter discontinuity | Unknown/incomplete coverage, not zero consumption |
| Tracker `download_bits=925000000` | 925 Mbit/s; no extra factor of eight |
| Completed result with optional jitter absent | Throughput valid; jitter unavailable |
| Latest failed, previous completed | Failure visible; previous success retains its original timestamp |
| Running/no-history/404/401/timeout/invalid JSON | Distinct unavailable/running states, no manufactured result |
| Same result ID polled repeatedly | Success age advances; result timestamp stays fixed |
| Last success older than 13 h; invalid/future timestamp | Stale or data error, never fresh |

Test the actual generated HA templates with HA-compatible rendering or the pinned
HA template engine, not just a reimplementation of the formulas. For configuration
validation, use a disposable sanitized HA config with the same version and mocked
sources; do not copy private production configuration into test fixtures.

### Live acceptance — operator-run

1. Compare each capacity value against the FRITZ!Box UI and the tariff. Record
   whether it is provider profile or physical capacity. Check down/up orientation.
2. Compare HA traffic against the FRITZ Online Monitor during idle, ordinary
   download and ordinary upload. Allow for different averaging windows; require
   clear directional agreement, not exact sample equality.
3. Confirm no hidden test is triggered by opening dashboards, polling results,
   restarting HA or querying the health endpoint.
4. Run one supervised Tracker test from its authenticated admin UI. Capture
   sanitized result ID/time/server/rates and measured node load. Check that no
   VPN, CPU throttling, node NIC or NAS/VM path limits interpretation.
5. Compare once with a known wired client using the same test service/server under
   similar quiet conditions. Explain material differences before enabling cadence.
6. Confirm HA result values/units/timestamp match the completed Tracker run. Verify
   reading results again does not produce another run.
7. Validate unavailable/failure/stale presentation using a disposable fixture setup,
   not by disrupting the router or production connection.
8. Confirm Tracker history survives a controlled workload restart during an agreed
   window, without duplicate immediate tests. Confirm independent backup procedure.
9. Enable the six-hour schedule through Git/manual sync. Observe at least two
   scheduled slots: one run each, no overlapping jobs/retry storm, accurate age.
10. Render the actual home-view widget and detail dashboard on mobile/desktop;
    verify navigation, dark/light theme, unknown/stale states and no token exposure.

MikroTik acceptance is an additional controlled sequence: baseline with FastTrack,
then the reviewed accounting-path change, fresh-session tests, and performance
comparison. Verify two clients downloading/uploading separately and simultaneously,
short TCP/UDP sessions, IPv6 if available, and local NAS transfers. WAN-only totals
must exclude local transfers; IP/VLAN directions must remain correct. Compare
matched 60-second windows against FRITZ totals. Record acceptable differences and
unattributed traffic rather than forcing the figures to match. Observe at least
24 hours of collector/router resource use before treating the breakdown as accepted.

Do not disconnect WAN, reboot FRITZ/MikroTik, stop HA or delete PVCs to manufacture
test cases. The selected controlled FastTrack change is limited to the MikroTik
accounting/performance sequence; do not alter it for unrelated tests.
Local tests and deployment readiness are not
evidence of successful measurement or dashboard acceptance.

## 11. Deployment and rollback sequence

All commands below are **operator-run**. The implementation handoff must supply
the final paths and exact resource names; no unresolved placeholder may be passed
to a live command. Load repository direnv first. If `KUBECONFIG` or `TALOSCONFIG`
is missing, stop and load it; never switch to a different target implicitly.

### Preflight — read-only

Confirm the discovery gate, private HA configuration/dashboard backup and
independent backup destinations. Review current CSI/Vault/ESO health without
printing credentials. After implementation these commands inspect the target:

```sh
kubectl config current-context
argocd app get gitops
argocd app get home-assistant
kubectl -n home-assistant get statefulset home-assistant
kubectl -n home-assistant get pvc home-assistant-local-data
kubectl get storageclass synology-block
kubectl get nodes -L storage.home.antonu.org/synology-iscsi
```

### Diff and review

Review scoped local renders and tests. Review the new Vault role plan using the
existing secret-management procedure; stop on modifications to other identities,
permissions or mounts. Review image pin, security exception, benchmark placement,
API token scope and storage retention. Review the actual Git revision Argo will
consume; local edits alone do not change its source.

### Change — live, operator-run

This is the only activation order. Phase A gives the FRITZ!Box and Speedtest data.
Phase B adds the MikroTik client data and can run later. Until phase B, the traffic
sensors in HA are unavailable. No step uses `--prune`, force/replace or a direct
workload apply. If an Application diff shows unrelated changes, stop before the sync.

#### Phase A — Tracker, FRITZ!Box and Home Assistant

1. Apply the reviewed Vault plan. It must add only the roles `eso-speedtest-tracker`
   and `eso-internet-traffic` with their policies. See
   [secret management](secret-management.md).
2. Store these values in Vault. Generate the collector token one time only, with at
   least 32 random characters, and use the same value in both places.

   | Vault path in `home-cloud` | Properties |
   |---|---|
   | `speedtest-tracker/app` | `APP_KEY`, `ADMIN_NAME`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` |
   | `internet-traffic/api` | `api_token` (collector token) |
   | `home-assistant/internet-monitoring` | `traffic_token` (same collector token); `tracker_token` follows in step 6 |

   `APP_KEY` has the form `base64:` plus the output of `openssl rand -base64 32`.
   For the method to write Vault values, see [secret management](secret-management.md).
3. Commit and push the reviewed revision. Argo CD reads `main`; local edits have no effect.
4. Sync the root Application, then the Tracker:

   ```sh
   argocd app diff gitops
   argocd app sync gitops
   argocd app diff speedtest-tracker
   argocd app sync speedtest-tracker
   ```

   The `gitops` sync also registers `internet-traffic`. Do not sync that Application
   before phase B, because its image does not exist.
5. Make sure that the Tracker is ready:

   ```sh
   kubectl -n speedtest-tracker wait --for=condition=Ready --timeout=180s secretstore/home-cloud-vault
   kubectl -n speedtest-tracker wait --for=condition=Ready --timeout=180s externalsecret/speedtest-tracker-app
   kubectl -n speedtest-tracker get pvc speedtest-tracker-data
   kubectl -n speedtest-tracker rollout status deployment/speedtest-tracker --timeout=300s
   ```

6. Start the port-forward:

   ```sh
   kubectl -n speedtest-tracker port-forward --address 127.0.0.1 service/speedtest-tracker 8088:80
   ```

   Open the Tracker at `http://localhost:8088`, sign in and create an API token with
   `results:read` only. Store it in Vault as `tracker_token` (path in step 2).

7. Run one supervised test in the Tracker UI. Examine the result, the transfer volume
   and the node load.
8. In a planned HA maintenance window, sync `home-assistant`. This restarts HA one
   time. The ExternalSecret needs both tokens from step 2.

   ```sh
   argocd app diff home-assistant
   argocd app sync home-assistant
   kubectl -n home-assistant wait --for=condition=Ready --timeout=180s externalsecret/home-assistant-internet
   kubectl -n home-assistant rollout status statefulset/home-assistant --timeout=600s
   kubectl -n home-assistant exec home-assistant-0 -c home-assistant -- ls /config/internet-private /config/repo-internet
   ```

   Stop if `headers.yaml` or `traffic-headers.yaml` is missing. HA does not start
   normally if the configuration includes a missing file.
9. Add the FRITZ!Box Tools integration. Merge the includes into the private
   `configuration.yaml`, validate the configuration and restart HA. Then set the FRITZ
   entity helpers. Add the Recorder exclusion from the "Recorder" section of the
   [HA runbook](../kubernetes/apps/home-assistant/internet/README.md) to the same
   private merge.
10. Add `home-card.yaml` to the home view in the dashboard editor. Do the live
    acceptance in section 10.
11. Set `SPEEDTEST_SCHEDULE` to `17 */6 * * *`, commit, push and sync
    `speedtest-tracker`. Observe two slots.

#### Phase B — MikroTik client traffic

1. Build and push the collector image. Set the digest in
   `kubernetes/apps/internet-traffic/deployment.yaml`. The command is in the
   [collector runbook](../kubernetes/apps/internet-traffic/README.md).
2. On the router, run `/interface print oid`. The last number of each OID is the
   interface ID. Put the IDs of `sfp-sfpplus1` and the five VLAN interfaces in
   `interfaces.json`. Keep `VALIDATED_EXPORT` at `"false"`. Commit and push.
3. Sync the collector and make sure that it is ready:

   ```sh
   argocd app diff internet-traffic
   argocd app sync internet-traffic
   ```

   If `interfaces.json` changed after the first sync, restart the collector,
   because it reads the file only at start:

   ```sh
   kubectl -n internet-traffic rollout restart deployment/internet-traffic
   ```

   Then wait for the rollout and check the Service:

   ```sh
   kubectl -n internet-traffic rollout status deployment/internet-traffic --timeout=300s
   kubectl -n internet-traffic get service internet-traffic-ipfix
   ```

   The Service must have the address `10.40.0.21`.
4. Record the baseline with FastTrack enabled: router CPU and wired throughput.
   Do not use Torch or a sniffer.
5. Do the router preflight, then import `27-internet-traffic-flow.rsc`. See the
   [router runbook](../network/mikrotik-rb5009upr/README.md).
6. Read the collector data. Start the port-forward in the first terminal:

   ```sh
   kubectl -n internet-traffic port-forward --address 127.0.0.1 service/internet-traffic 8089:8080
   ```

   Run the `curl` command in a second terminal. It does not print the token.

   ```sh
   curl -sS -K - http://127.0.0.1:8089/v1/current <<EOT | jq .
   header = "Authorization: Bearer $(kubectl -n internet-traffic get secret internet-traffic-api -o jsonpath='{.data.api_token}' | base64 -d)"
   EOT
   ```

   Download a file from one known client for at least three minutes. Examine these values:

   | Value | Correct result | If it is different |
   |---|---|---|
   | `errors` | Does not increase | The time or interface fields are different. Correct `mapping.yaml` or `adapter.py` |
   | `top_clients` | Shows the known client | Field 226 is missing, or the VLAN ID is incorrect |
   | `unmapped_interfaces` | Only interfaces of router containers | An ID in `interfaces.json` is incorrect. Correct `interfaces.json`, then do steps 2 and 3 again |
   | `max_export_lag_seconds` | Less than 60 | The flow start does not reset, or the export is late |

   `coverage` is `unverified` until step 9. FastTrack is still enabled, so the rates are too low.
   Stop the port-forward after the check.
7. In the performance window, disable the rule. Do not flush connection tracking.

   ```routeros
   /ip firewall filter disable [find where comment="WAN FastTrack"]
   ```

8. Use new connections. Compare throughput, CPU and latency with the baseline and the
   limits in section 5a. Download a file of known size: the rate and the FRITZ rate must
   agree in the same 60 s window. A result that increases again and again for one
   transfer shows that `bytes` is cumulative; stop in that case.
9. If the gate passes, set `VALIDATED_EXPORT` to `"true"` and change the FastTrack rule in
   file09 to `disabled=yes`. Commit, push and sync `internet-traffic`. The HA client tables
   show data after about 120 s, without more changes.
10. If the gate fails, enable the rule again and disable only the new IPFIX target:

    ```routeros
    /ip firewall filter enable [find where comment="WAN FastTrack"]
    /ip traffic-flow target disable [find where dst-address=10.40.0.21]
    ```

Record the image digest, the router interface IDs and the results in the collector runbook.

### Rollback / stop conditions

- If tests disrupt normal use, set the Tracker schedule empty in source and sync
  only that change. This prevents future slots but does not cancel an already
  running test. For immediate stop, prepare a reviewed `replicas: 0` source change
  and sync the Tracker Application; preserve its PVC and credentials.
- If HA configuration fails, restore the saved include/home-card changes and the
  previously accepted HA mount revision, validate and perform the required
  controlled reload. Keep HA's existing data and integration registry intact.
- Restore older Tracker application code only after checking database migration
  compatibility; a Git image rollback is not automatically a database downgrade.
- On a MikroTik performance regression, enable the owned `WAN FastTrack` rule by
  its comment and disable only the new exporter/target as documented in the
  telemetry runbook. Preserve firewall ordering and other collectors; do not
  flush connections or reset counters. Mark IP/VLAN attribution unavailable once
  accelerated traffic is no longer fully measured. FRITZ telemetry remains usable.
- Stop on unexpected PVC/PV operations, ESO ownership conflicts, new public
  exposure, incorrect capacity semantics, repeat tests, or unexplained host
  bottlenecks. Fix the identified dependency before continuing.
- Do not delete Namespace, PVC/PV/LUN, ExternalSecret/Secret, Vault key or HA
  configuration to roll back. No destructive cleanup is required for this feature.

## 12. Completion checklist and implementation prompt

- [ ] FRITZ physical-link rates, provider capacity and total actual traffic are separately verified.
- [ ] MikroTik reports Internet-only client IP traffic or validated WAN-only VLAN
      totals, with source age/coverage and an accepted FastTrack performance result.
- [ ] Stable sensor contract and units are implemented; unknown is never zero.
- [ ] Tracker is pinned, singleton, retained, privately reachable and separately scheduled.
- [ ] Tests run only at accepted slots; no API read or health probe triggers one.
- [ ] Latest attempt and last successful result remain separate, with real age.
- [ ] Existing home view contains the widget; detail navigation works on phone and desktop.
- [ ] HA data/config ownership, security, manual GitOps and backups are preserved.
- [ ] Fixture tests and scoped renders pass; live acceptance remains explicitly
      incomplete until its results are supplied.

Copyable handoff prompt:

> Implement `docs/internet-monitoring-workplan.md` in
> `/Users/anton/projects/home-infra`, following `AGENTS.md`. Work packages A–F are
> the scope, including B2. Use native FRITZ!Box physical-link/total-traffic telemetry,
> MikroTik IPFIX with the selected controlled FastTrack change and performance
> gate, and Kubernetes Speedtest Tracker. Client IP accounting is Internet-only;
> VLAN fallback must aggregate WAN-only data, not VLAN interface traffic.
> Implement the bounded GoFlow2-based aggregate API from section 5a;
> Prometheus/Grafana and a MikroTik container are deferred. Preserve HA `2026.9.4`,
> its local storage and existing configuration. Prepare declarative files, native
> dashboard YAML, focused offline tests, and exact operator deployment/rollback
> instructions. Do not execute live changes, API-triggered speed tests, credential
> provisioning or Git pushes. Resolve available facts from safe repository evidence
> and the pinned upstream sources. Ask only for discovery inputs that remain
> necessary; continue independent work while waiting. Do not invent entity IDs,
> tariff values, image digests, API responses or successful acceptance. Finish with
> changed files, test results, unresolved deployment gates and the next operator step.
