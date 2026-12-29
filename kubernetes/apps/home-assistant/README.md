# Home Assistant on Kubernetes

This is the Argo CD source for a fresh Home Assistant Container installation.
It does not contain or migrate configuration from the existing HAOS Raspberry Pi,
and it does not deploy Supervisor add-ons.

## Architecture and ownership

```text
Git -> Argo CD gitops root -> home-assistant Application
    -> HTTPRoute -> gateway/home-cloud (TLS) -> ClusterIP:8123
    -> StatefulSet (one replica) -> /config -> worker-02 local PV
    -> Home Assistant -> Matter Service:5580 -> Matter Server StatefulSet
       -> host network for IPv6/mDNS -> /data -> worker-02 local PV
    -> Wyoming Service:10300 -> Parakeet Deployment
       -> /data model cache -> worker-03 local NVMe PV
    -> Wyoming Service:10300 -> GigaAM Deployment
       -> /data model cache -> worker-03 local NVMe PV
    -> Wyoming Service:10200 -> Piper Deployment
       -> /data voice cache -> worker-03 local NVMe PV
```

Argo CD owns the namespace and every resource in this directory. The application
uses official image `ghcr.io/home-assistant/home-assistant:2026.12.4`, normal Cilium
pod networking, and no host devices, additional capabilities, or service account
token. Requests are `250m` CPU and `512Mi` memory, with no limits so startup,
database work, and integrations may burst. TCP probes avoid relying on a private
HTTP health endpoint and allow up to ten minutes for startup.

The `home-assistant-local-data` claim mounts at `/config` and binds to a static
5 GiB `ReadWriteOnce` local PV on `talos-worker-02`. The PV has no StorageClass and
uses `Retain`. The Namespace has `Prune=false`; local PVs and PVCs have
`Prune=false,Delete=false`. Removing them from Git does not delete their data.
Retirement requires a separate data and resource review plus an independent backup.

The ClusterIP Service exposes TCP/8123. The backend HTTPRoute serves exactly
`ha.home.antonu.org`, attaches to the `https` listener on
`gateway/home-cloud`, and relies on `gateway/home-antonu-org-tls` for TLS
termination. A second route on the `http` listener permanently redirects the
same hostname to HTTPS. The shared Gateway must be synced with its accompanying
namespace allow-list change. DNS must resolve the hostname to `10.40.0.10`;
ExternalDNS is managed separately.

## First start and reverse proxy

The expected data volume is empty, so first start presents normal onboarding.
Home Assistant 2026.9 manages HTTP server settings in **Settings -> System ->
Network**. Enable **Trust X-Forwarded-For** and add only the measured source
address or network used by the Cilium Gateway. Do not guess a pod CIDR or trust
all RFC1918 networks. Upstream requires both settings behind a traditional reverse
proxy. If Gateway requests are rejected before this is set, temporarily
port-forward the Service for onboarding, measure the proxy source in Home Assistant
logs, configure and confirm the setting, then stop the tunnel.

Older Home Assistant releases expressed the same minimum in
`/config/configuration.yaml` as:

```yaml
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - <measured Cilium Gateway source address or network>
```

This is documentation only and is intentionally not written into the new PVC.
From Home Assistant 2026.8 it is imported into the UI and should then be removed
from YAML.

`hostNetwork` remains disabled for Home Assistant itself. mDNS, SSDP, multicast,
Bluetooth, USB, Zigbee, hardware placement, and general cross-VLAN discovery are
still deferred. Matter Server is the narrow exception: upstream requires host
networking for IPv6 and mDNS, so it runs as a separate singleton instead of
broadening the Home Assistant pod. Existing HAOS state is not embedded in these
manifests; other apps must still be assessed as separate workloads.

## Matter Server

The separate `matter-server` StatefulSet uses the current Matter.js implementation,
pinned to `ghcr.io/matter-js/matterjs-server:1.4.0`. It exposes only an internal
ClusterIP Service on TCP/5580, persists `/data` on a retained 2 GiB
`matter-server-local-data` RWO claim on `talos-worker-02`, and uses `hostNetwork: true` with
`ClusterFirstWithHostNet`. The namespace permits this host-network exception at
the Pod Security admission layer while retaining Baseline audit and warning
labels; both containers keep their explicit security contexts. Home Assistant
should connect to:

```text
ws://matter-server:5580/ws
```

The server binds port 5580 on whichever node runs it because its host network is
needed for Matter IPv6/mDNS. Do not expose that port through Gateway, NodePort, or
LoadBalancer. Network reachability from VLAN400 to Matter devices and Thread border
routers still has to be verified; host networking does not relay multicast across
VLANs or create missing IPv6 routes.

An empty Matter PVC creates a new fabric. To keep already commissioned devices,
restore the Matter Server app data from the HAOS backup into this PVC before using
the server. The configured vendor ID `4939` (`0x134b`) and fabric ID `2` match
this restored HAOS fabric; changing either creates or selects a different controller fabric.
Matter.js can migrate Python Matter Server data on first start. Keep
the HAOS backup and do not delete/recommission devices until that migration has
been verified. If the existing fabric data cannot be recovered, devices must be
shared from another controller or recommissioned onto the new fabric.

## Wyoming Parakeet STT

The `wyoming-parakeet` Deployment runs one `rhasspy/wyoming-whisper:3.9.1` CPU
replica with the Sherpa backend and
`sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8` model. Its ClusterIP Service provides
TCP/10300 to Home Assistant within the cluster. Add the Wyoming Protocol
integration in Home Assistant with host
`wyoming-parakeet.home-assistant.svc.cluster.local` and port `10300`. There is no
Gateway route, LoadBalancer or external DNS record. The current namespace has no
NetworkPolicy restricting other in-cluster callers.

The `/data` model cache uses static local PV/PVC `wyoming-parakeet-local-data`:
5 GiB, `ReadWriteOnce`, no StorageClass, `Retain`, and Argo
`Prune=false,Delete=false`. The PV maps to `/var/mnt/wyoming-parakeet` on
`talos-worker-03`. The Deployment uses `Recreate` and the same hostname selector;
the data cannot follow a rescheduled pod to another node. Keep
`talos/patches/worker-03-local-storage.yaml` applied so kubelet can access
`/var/mnt`. Kubernetes does not create `/var/mnt/wyoming-parakeet`. It must
exist on worker-03 with owner 1000:1000 before the first start. Confirm that the
volume has room for the image and model alongside the other NVMe workloads. The
declared 5 GiB is not a filesystem quota. The model cache can be downloaded again
after loss; an independent backup is optional for the cache, but does not replace
backups of Home Assistant and Matter data.

The image exposes both ARM64 and AMD64 variants. CPU and memory requests start at
`500m` and `1280Mi`, without limits; measure first transcription latency and actual
working set before adjusting them. The 20-minute TCP startup window allows the
initial model download. TCP readiness proves that the listener is open, not that
transcription quality or latency meets the voice pipeline's needs. No
`--vad-endpointing` option is enabled; Home Assistant retains its normal audio
endpointing behavior.

**Live change** (before the first sync). Create the directory
and set its owner:

```sh
kubectl -n kube-system debug node/talos-worker-03 -it --profile=sysadmin --image=busybox:1.37 -- sh -c 'mkdir -p /host/var/mnt/wyoming-parakeet && chown 1000:1000 /host/var/mnt/wyoming-parakeet && ls -ldn /host/var/mnt/wyoming-parakeet'
```

The output must show owner and group `1000 1000`. The debug pod stays after the
command ends. Find its name with `kubectl -n kube-system get pods`, then delete
it by its exact name:

```sh
kubectl -n kube-system delete pod <node-debugger-pod-name>
```

See [Offline voice control](../../../docs/voice-control.md) for the pipeline,
network flows and failure domains of this service.

**Read-only verification after sync:**

```sh
kubectl -n home-assistant get deployment,service,pvc | rg 'wyoming-parakeet|NAME'
kubectl get pv wyoming-parakeet-local-data
kubectl -n home-assistant get pods -l app.kubernetes.io/name=wyoming-parakeet -o wide
kubectl -n home-assistant logs deployment/wyoming-parakeet --tail=100
```

Require the PVC to be Bound, the pod Ready on `talos-worker-03`, and the model
download/load to complete without errors. Then select Wyoming STT in an Assist
pipeline and test representative utterances. Check worker-03 memory and NVMe free
space during the first load and under repeated transcription. If startup or
latency is unacceptable, remove the STT provider from the Assist pipeline. Then set
`replicas: 0` in `wyoming-parakeet.yaml`, commit, push and sync. A revert of the
commit does not stop the pod, because the sync does not prune. Keep the retained
PV/PVC and cache until deletion is separately reviewed.

## Wyoming GigaAM STT (Russian)

The `wyoming-gigaam` Deployment runs one `rhasspy/wyoming-whisper:3.10.0` CPU
replica with the `onnx-asr` backend and the `gigaam-v3-e2e-rnnt` model. The
arguments `--onnx-quantization int8` and `--language ru` select the int8 model
(about 230 MB, MIT license) and the Russian language. The model writes numbers as
digits. GigaAM uses version 3.10.0, because `--onnx-quantization` exists from that
version. Parakeet stays on version 3.9.1. Version 3.10.0 is not evaluated for
Parakeet. The GigaAM ClusterIP Service provides TCP/10300 within the cluster. Add
the Wyoming Protocol integration in Home Assistant with host
`wyoming-gigaam.home-assistant.svc.cluster.local` and port `10300`.

Both Wyoming STT servers report the program name "faster-whisper". Rename the
existing speech-to-text entity to "Parakeet" and the new one to "GigaAM". The
Assist pipeline shows the entity name, not the name of the integration entry.

The `/data` model cache uses static local PV/PVC `wyoming-gigaam-local-data`:
2 GiB, `ReadWriteOnce`, no StorageClass, `Retain`, and Argo
`Prune=false,Delete=false`. The PV maps to `/var/mnt/wyoming-gigaam` on
`talos-worker-03`. The placement, `Recreate` and directory constraints are the
same as for [Parakeet](#wyoming-parakeet-stt). Kubernetes does not create the
directory. The model cache can be downloaded again after loss.

The requests are `250m` CPU and `512Mi` memory, without limits. The environment
variable `HF_HUB_DISABLE_XET=1` is set because the default Xet download from
Hugging Face can stall. The startup probe allows the same 20 minutes as Parakeet
for the first download. TCP readiness proves only that the listener is open. A
local test on 2026-12-04 used synthetic speech and did not use worker-03. Quality
and latency on worker-03 with a real voice are not confirmed.

**Live change** (before the first sync). Create the directory
and set its owner:

```sh
kubectl -n kube-system debug node/talos-worker-03 -it --profile=sysadmin --image=busybox:1.37 -- sh -c 'mkdir -p /host/var/mnt/wyoming-gigaam && chown 1000:1000 /host/var/mnt/wyoming-gigaam && ls -ldn /host/var/mnt/wyoming-gigaam'
```

The output must show owner and group `1000 1000`. Delete the debug pod by its exact
name, as described in the Parakeet section.

**Read-only verification after sync:**

```sh
kubectl -n home-assistant get deployment,service,pvc | rg 'wyoming-gigaam|NAME'
kubectl get pv wyoming-gigaam-local-data
kubectl -n home-assistant get pods -l app.kubernetes.io/name=wyoming-gigaam -o wide
kubectl -n home-assistant logs deployment/wyoming-gigaam --tail=100
```

Require the PVC to be Bound, the pod Ready on `talos-worker-03`, and the model
download and load to complete without errors. Then select GigaAM in the Russian
assistant and test representative Russian commands. Check worker-03 memory during
the first load. To roll back, select Parakeet as the STT provider in the Russian
assistant. Then set `replicas: 0` in `wyoming-gigaam.yaml`, commit, push and sync.
A revert of the commit does not stop the pod, because the sync does not prune.
Keep the retained PV/PVC and cache until deletion is separately reviewed.

## Wyoming Piper TTS

The `wyoming-piper` Deployment runs one `rhasspy/wyoming-piper:2.5.4` CPU replica.
The default voice is `en_US-lessac-medium`. Home Assistant selects the voices
`de_DE-thorsten-medium` and `ru_RU-irina-medium` for the other assistants. One
server serves all three languages. Its ClusterIP Service provides TCP/10200 within
the cluster. Add the Wyoming Protocol integration in Home Assistant with host
`wyoming-piper.home-assistant.svc.cluster.local` and port `10200`. There is no
Gateway route, LoadBalancer or external DNS record.

The `/data` voice cache uses static local PV/PVC `wyoming-piper-local-data`: 1 GiB,
`ReadWriteOnce`, no StorageClass, `Retain`, and Argo `Prune=false,Delete=false`.
The PV maps to `/var/mnt/wyoming-piper` on `talos-worker-03`. The ownership,
placement and `Recreate` constraints are the same as for Parakeet. Kubernetes does
not create the directory. Each voice is about 63 MB. The image downloads the default
voice before the port opens. Other voices download at their first use and stay in
`/data`. Use the German and Russian voices one time with Internet access before you
rely on them offline. The voice cache can be downloaded again after loss.

The requests are `100m` CPU and `384Mi` memory, without limits. The startup probe
allows ten minutes for the first voice download.

**Live change** (before the first sync). Create the directory
and set its owner:

```sh
kubectl -n kube-system debug node/talos-worker-03 -it --profile=sysadmin --image=busybox:1.37 -- sh -c 'mkdir -p /host/var/mnt/wyoming-piper && chown 1000:1000 /host/var/mnt/wyoming-piper && ls -ldn /host/var/mnt/wyoming-piper'
```

The output must show owner and group `1000 1000`. Delete the debug pod by its exact
name, as described in the Parakeet section.

**Read-only verification after sync:**

```sh
kubectl -n home-assistant get deployment,service,pvc | rg 'wyoming-piper|NAME'
kubectl get pv wyoming-piper-local-data
kubectl -n home-assistant get pods -l app.kubernetes.io/name=wyoming-piper -o wide
kubectl -n home-assistant logs deployment/wyoming-piper --tail=100
```

Require the PVC to be Bound, the pod Ready on `talos-worker-03`, and the default
voice download to complete without errors. Then select each voice in an Assist
pipeline and test a spoken reply. To roll back, remove the TTS provider from the
Assist pipelines. Then set `replicas: 0` in `wyoming-piper.yaml`, commit, push and
sync. A revert of the commit does not stop the pod, because the sync does not
prune. Keep the retained PV/PVC and cache until deletion is separately reviewed.

## Assist languages

Create one Assist assistant for each language: English, German and Russian. Each
assistant uses the built-in Home Assistant conversation agent and the Piper voice
of that language. The Russian assistant uses the Wyoming STT entity "GigaAM". The
English and German assistants use the Wyoming STT entity "Parakeet". The built-in
agent matches sentences in one language only.

Assist does not translate names. Add German and Russian aliases to areas and
entities. Russian aliases need the spoken case form. For the command "включи свет
на кухне", the area alias is `кухне`.

## Manual GitOps flow

No application has automated sync, prune, or self-heal. A push alone does not
deploy these resources. The `home-assistant` child Application is already in the
`gitops` catalog; the Wyoming resources stay in its existing Kustomize package.
After reviewing, committing, and pushing, review the Argo diff and sync only
`home-assistant`:

```sh
argocd app diff home-assistant
argocd app sync home-assistant
```

These commands change the live cluster. Run them after the commit and push.
Do not apply this application directory separately because Argo CD is its owner.

## Verification after reconciliation

```sh
argocd app get gitops
argocd app get gateway
argocd app get home-assistant
argocd app diff home-assistant

kubectl -n home-assistant get pods,statefulset,pvc,svc,httproute
kubectl -n home-assistant describe pod home-assistant-0
kubectl -n home-assistant logs statefulset/home-assistant
kubectl -n home-assistant describe pod matter-server-0
kubectl -n home-assistant logs statefulset/matter-server
kubectl -n home-assistant get httproute home-assistant \
  -o jsonpath='{range .status.parents[*].conditions[*]}{.type}{"="}{.status}{" reason="}{.reason}{"\n"}{end}'
kubectl get gateway -A
kubectl -n gateway get gateway home-cloud \
  -o jsonpath='{range .status.conditions[*]}{.type}{"="}{.status}{" reason="}{.reason}{"\n"}{end}'
kubectl get httproute -A
kubectl -n home-assistant port-forward service/home-assistant 8123:8123
```

Require Gateway `Accepted=True` and `Programmed=True`, and route
`Accepted=True` and `ResolvedRefs=True`. Confirm the PVC is Bound, the StatefulSet
has one Ready replica, and logs show no repeated startup failure. Use port-forward
only for controlled onboarding or diagnostics; normal access is
`https://ha.home.antonu.org` after proxy trust and DNS are correct.

## Evidence and missing information

Nodes use VLAN400 (`192.168.40.0/24`). The operator's 2026-10-09 target moves
Synology management/storage to **192.168.40.5/24 in VLAN400**, gateway
`192.168.40.1`; the previous documented address was `192.168.100.5` in VLAN100.
The move is not verified live. Check CSI/iSCSI endpoints and DNS separately;
this documentation does not change workload or storage configuration. After
the move, NAS-to-node storage traffic is local to VLAN400.
VLAN300 (`192.168.30.0/24`) is intended for IoT. The checked-in
router export predates the implemented 300/400 and BGP setup and cannot establish
current firewall, multicast relay or IPv6 behavior. Aruba/ether7 historically
carries only SSIDs/VLAN100 and 200; do not silently add VLAN400 or move devices.

Previous HA screenshots show Cast, Apple TV, Matter/Thread, deCONZ, ESPHome and
Bluetooth integrations. The installed apps include Matter Server, SSH and Studio
Code. HA Container has no Supervisor app lifecycle: those dependencies need an
explicit migration plan. A missing visible DB file does not establish the recorder
backend. Determine the actual database and back it up before migration.

## Networking decision gate

| Traffic | What must work |
|---|---|
| Browser/API | Gateway HTTPS → HA Service; measured, narrow trusted proxy configuration |
| Ordinary device API | Routed unicast with integration-specific firewall permissions and callbacks |
| mDNS / Zeroconf | UDP5353 multicast discovery across required interfaces; ordinary BGP unicast does not relay it |
| SSDP | UDP1900 multicast searches/announcements plus unicast replies; mDNS reflection does not solve this |
| Matter / Thread | Matter Server, IPv6 reachability, border-router access and discovery; validate separately |
| Bluetooth / USB Zigbee | Network proxy or deliberate device passthrough and placement; PVCs cannot migrate hardware |

Start with a discovery inventory, not a networking workaround. Use explicit
addresses where integrations support them, but Cast in the existing setup is a
concrete reason not to promise ordinary pod networking will suffice: upstream
requires host networking for its container discovery support.

Recommended experiment after the foundation: a disposable discovery probe on the
worker's host network, with no production HA credentials. `hostNetwork: true`
places it on VLAN400, **not VLAN300**; it still requires a carefully scoped mDNS
reflector and a separate SSDP solution between the actual device VLAN and 400.
First inspect current RouterOS version/config and any existing relay to avoid
duplicates/loops. Do not reflect guest VLAN200 or open all inter-VLAN traffic.
SSDP may be avoided only where all relevant integrations support explicit setup.
Host-network pods also need `ClusterFirstWithHostNet`; understand Cilium host
firewall/policy behavior rather than assuming ordinary pod policy isolates them.

If discovery tests establish host networking is required, use a single replica on
the node holding its local PV, with controlled replacement (no simultaneous old/new HA
instance), and document the extra network exposure. Host networking is not HA and
does not solve multicast across VLANs. If reliable relaying/IPv6 cannot be proven,
keep production HAOS running; do not force the migration. Do not add Multus or
another CNI as a speculative first step.

## Migration checklist for a later task

1. Supply sanitized live bridge/VLAN, firewall, DNS/mDNS and IPv6 configuration;
   inventory each device's current VLAN and discovery requirements. No Pi changes.
2. Test discovery and callbacks across real boundaries (including Matter IPv6),
   not just ping. Capture traffic from a diagnostic tool, not a Talos shell.
3. Back up HA and app/Matter data securely; restore to an isolated test instance.
   Never run two active production automations/coordinators against the same home.
4. Restore a local PV backup into a distinct test volume. Existing write/reboot
   persistence tests are not backup recovery or abrupt power-loss validation.
5. Validate independent backup and restore for the retained Home Assistant and
   Matter local PVs. Node-local retention is not an independent backup.
6. Inventory external apps, USB/Bluetooth, recorder, WebSocket/proxy behavior, and
   LAN discovery before any later cutover. Preserve the old HAOS instance as a
   stopped rollback copy.

Sources: [Cast](https://www.home-assistant.io/integrations/cast/),
[Zeroconf](https://www.home-assistant.io/integrations/zeroconf/),
[SSDP](https://www.home-assistant.io/integrations/ssdp/),
[Matter](https://www.home-assistant.io/integrations/matter/),
[HTTP / reverse proxy settings](https://www.home-assistant.io/integrations/http/),
[Container installation](https://www.home-assistant.io/installation/linux#install-home-assistant-container),
[Core releases](https://github.com/home-assistant/core/releases).
