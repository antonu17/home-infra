# Offline voice control

Reference architecture for local voice control of Home Assistant. This document
describes the design and the state of each part in source. It does not record
live health.

## Scope and status

Offline means that a voice command works without Internet access after the
images and models are downloaded. Speech recognition, intent handling and speech
synthesis all run on local hosts.

| Part | State |
|---|---|
| Home Assistant | In source, existing workload |
| Parakeet STT | Deployed. English commands confirmed on 2026-12-04 |
| GigaAM STT (Russian) | Manifests in source, not deployed |
| Piper TTS | Manifests in source, not deployed |
| Satellites and the firewall exception | Atom Echo imported and working, operator-confirmed 2026-12-30 |

## Architecture

```mermaid
flowchart LR
    sat["Atom Echo satellite, VLAN300"]
    cli["Browser or Companion app, VLAN100"]
    ha["Home Assistant, worker-02"]
    stt["Parakeet STT, worker-03, TCP 10300"]
    sttru["GigaAM STT, Russian, worker-03, TCP 10300"]
    intent["HA conversation agent, intents"]
    tts["Piper TTS, worker-03, TCP 10200"]
    sat -->|audio| ha
    cli -->|audio, HTTPS| ha
    ha -->|audio| stt
    stt -->|text| ha
    ha -->|Russian audio| sttru
    sttru -->|text| ha
    ha --> intent
    intent -->|reply text| ha
    ha -->|reply text| tts
    tts -->|reply audio| ha
    ha -->|reply| sat
    ha -->|reply| cli
```

Home Assistant is the hub of the pipeline. It talks to each Wyoming service as a
client. The Wyoming services never connect to each other.

## Pipeline

| Stage | Component | Location | Protocol and port | Local data |
|---|---|---|---|---|
| Wake word | microWakeWord on the satellite; no openWakeWord server | Satellite | None | Model on the device |
| End of speech | Home Assistant VAD; `--vad-endpointing` stays off | Home Assistant | None | None |
| STT, English and German | `rhasspy/wyoming-whisper:3.9.1`, Parakeet TDT 0.6b v3 int8, 25 languages (includes de, en, ru, uk) | worker-03 | Wyoming, TCP 10300 | Model cache on a local PV |
| STT, Russian | `rhasspy/wyoming-whisper:3.10.0`, GigaAM v3 e2e RNN-T (`gigaam-v3-e2e-rnnt`) int8 through `onnx-asr` | worker-03 | Wyoming, TCP 10300 | Model cache on a local PV |
| Intent | Built-in Home Assistant conversation agent; no LLM and no cloud agent | worker-02 | None | None |
| TTS | `rhasspy/wyoming-piper:2.5.4`, voices `en_US-lessac-medium`, `de_DE-thorsten-medium` and `ru_RU-irina-medium` | worker-03 | Wyoming, TCP 10200 | Voice cache on a local PV |

## Network flows

The states in this table come from `network/mikrotik-rb5009upr/09-firewall-filter.rsc`. They are not checked on the live router.

| Source | Destination | Protocol and port | Policy | State |
|---|---|---|---|---|
| Home Assistant pod | Wyoming Services | TCP 10300, 10200; ClusterIP | In the cluster, no NetworkPolicy | Parakeet deployed; GigaAM and TTS in source, not deployed |
| Home VLAN100 | `ha.home.antonu.org` (`10.40.0.10`) | TCP 443 | Permitted by `Home to routed cloud web services` | Permitted in source. Browsers need HTTPS for the microphone |
| Home Assistant | ESPHome satellite in VLAN300 | TCP 6053 | Permitted by `Home Cloud to IoT access` | Permitted in source. API audio is required. Without it, the device sends UDP audio to Home Assistant, and `IoT to Home Cloud deny` blocks it |
| Satellite in VLAN300 | Home Assistant URL for the spoken reply | TCP 443 | Permitted by `IoT voice satellites Home Assistant` for `VOICE-SATELLITES` to `10.40.0.10` | Atom Echo connection test passes, operator-confirmed 2026-12-30. Other IoT sources stay blocked by `IoT to Home Cloud deny` |
| Satellite in VLAN300 | Router `192.168.30.1` | UDP and TCP 53 | Permitted by `IoT DNS UDP` and `IoT DNS TCP` | Permitted in source |
| Home Assistant | Satellite in VLAN100 | TCP 6053 | No rule permits this flow. `forward default deny` drops it | Blocked in source. Do not place satellites in VLAN100 |

`IoT voice satellites Home Assistant` accepts the `VOICE-SATELLITES` address list to `10.40.0.10`, TCP 443, before `IoT to Home Cloud deny`. The list holds reserved satellite addresses; the Atom Echo uses `192.168.30.115` (MAC `8C:94:DF:17:A2:58`). The rule also lets these satellites reach all other HTTPS routes on the shared Gateway. Set the local Home Assistant URL to `https://ha.home.antonu.org`. Without it, Home Assistant falls back to `http://<pod IP>:8123`, which no satellite can reach.

### Add a satellite

1. Flash the ready-made voice firmware from `https://esphome.io/projects/` (Voice Assistant). ESPHome Web "Prepare for first use" installs only a minimal firmware without voice.
2. Reserve a fixed VLAN300 lease in `10-dhcp.rsc` and add the address to `VOICE-SATELLITES` in `07-address-lists.rsc`. Import file10, then file07.
3. Add the device in Home Assistant with its address and port 6053. mDNS discovery does not cross from VLAN300 to Home Cloud.
4. Run the satellite setup. Capture with `/tool sniffer quick ip-address=<satellite>`; the audio download goes to `10.40.0.10:443`.

A satellite keeps retrying an audio URL that it received earlier. After a change of the Home Assistant URL, power-cycle the satellite; a reload of the ESPHome entry is not sufficient. Ping to `10.40.0.10` loops with TTL exceeded, because Cilium handles only the service ports on the VIP; test TCP 443 instead.

## Storage and placement

Home Assistant and Matter Server use local PVs on worker-02. Parakeet, GigaAM and
Piper each use a local PV on worker-03. The model caches can
be downloaded again and need no backup. Each pod is pinned to its node, so the
cache cannot follow a pod to another node. The Home Assistant configuration and
Matter data need an independent backup; see the
[Home Assistant runbook](../kubernetes/apps/home-assistant/README.md) for the
volumes, the node mount and the directory prerequisite.

## Offline behavior and failure domains

| Failure | Effect on voice control |
|---|---|
| Internet loss | Commands continue to work. Image and model downloads fail. Certificate renewal fails, so HTTPS clients fail after the certificate expires |
| worker-03 loss | No STT and no TTS. deCONZ also stops, so Zigbee devices do not respond. Home Assistant continues to run |
| worker-02 loss | No Home Assistant and no voice control |
| RB5009 loss | No client path, no DNS and no VIP route. worker-02 and worker-03 connect to router ports, so Home Assistant also cannot reach STT |
| NAS loss | No Kubernetes API, no rescheduling and no Vault. The pods on the physical workers are expected to continue; this is not tested. Voice also needs CoreDNS, and its placement is not recorded |

All Kubernetes VMs and their storage share the Synology failure domain; see
[Talos cluster](talos-cluster.md). The DNS record for `ha.home.antonu.org` is
reconciled by ExternalDNS. Its recovery is not recorded; see the
[ExternalDNS runbook](external-dns.md).

## Decisions

| Decision | Reason | Rejected alternative |
|---|---|---|
| Parakeet TDT 0.6b v3 int8 through the Sherpa backend | One CPU model covers English and German with no GPU. Russian uses GigaAM | Whisper through faster-whisper. Upstream measured 0.4-0.7 s for a command on a Raspberry Pi 5, and 3.5 s for the Whisper models that Parakeet replaced |
| Wake word on the satellite | No audio streams to the cluster until the wake word is detected | openWakeWord server in the cluster |
| End of speech in Home Assistant VAD | One endpointing configuration for all STT providers | `--vad-endpointing`, which replaces the Home Assistant endpointing |
| Built-in conversation agent | Works offline and has a predictable result | LLM or cloud agent |
| GigaAM for Russian | Parakeet was not reliable for Russian in use on 2026-12-04. A local test on 2026-12-04 (synthetic speech, 30 recordings of 10 commands, Mac) gave correct transcripts that the Home Assistant Russian matcher accepted. The test did not use worker-03 or a real voice | Parakeet for all languages |
| STT and TTS on worker-03 | The local NVMe holds the caches; Home Assistant stays on worker-02. Cost: both STT servers, TTS, deCONZ, Crafty and Speedtest Tracker share one node and its memory, and the STT servers have no memory limit | Run them on worker-02 with Home Assistant |
| Wyoming Services as ClusterIP only | Only Home Assistant needs them | Gateway route or LoadBalancer |
| One assistant for each language: English, German and Russian | The built-in conversation agent matches sentences in one language | One assistant for all languages |
| `rhasspy/wyoming-whisper:3.9.1` pinned for Parakeet; `3.10.0` pinned for GigaAM | Version 3.9.1 was checked for arm64 and amd64 on 2026-12-04. Only version 3.10.0 has `--onnx-quantization`, which GigaAM needs | Version 3.10.0 for Parakeet, not evaluated |

## Open items

- worker-03 has 7411 MiB of allocatable memory, and the requests use almost all of it. Crafty requests 3 GiB, Parakeet 1280 MiB, GigaAM 512 MiB and Piper 384 MiB. Measure GigaAM after the first commands.
- German commands are not confirmed.
- Russian with GigaAM is not confirmed.
- Satellite hardware: M5Stack Atom Echo, added 2026-12-30.
- The satellite must validate the HTTPS certificate of `ha.home.antonu.org`. Test this with the selected hardware.

## References

- [Home Assistant runbook](../kubernetes/apps/home-assistant/README.md)
- [Addressing](addressing.md)
- [RouterOS configuration](../network/mikrotik-rb5009upr/README.md)
- [Wyoming Whisper](https://github.com/OHF-Voice/wyoming-faster-whisper)
- [Wyoming Piper](https://github.com/rhasspy/wyoming-piper)
- [Home Assistant Assist](https://www.home-assistant.io/voice_control/)
