# Internet traffic IPFIX receiver

GoFlow2 v2.2.7 decodes RouterOS IPFIX on UDP2055. A Python adapter keeps bounded,
in-memory flow rows and serves a read-only, authenticated `GET /v1/current` on
ClusterIP TCP8080. Cilium LoadBalancer `10.40.0.21/UDP2055` accepts only the
router `192.168.40.1`. The adapter does not log or persist destinations or raw
flows. A restart clears the window.

The source is gated. `interfaces.json` holds no verified interface IDs,
`VALIDATED_EXPORT=false` and the image is not published. The API reports
`unverified` until the router values and the image digest are set. The ordered
activation list is in
[`docs/internet-monitoring-workplan.md`](../../../docs/internet-monitoring-workplan.md),
section 11.

## Decoder mapping

`collector/mapping.yaml` adds these IPFIX fields to the GoFlow2 output: post-NAT
source and destination address (225, 226), system init time (160), flow start and
end uptime (22, 21) and flow start and end in milliseconds (152, 153). Fields that
the template does not contain are missing keys in the output. The adapter accepts a
missing key, null, an empty string and a zero value as "no value".

- Flow time: absolute milliseconds when present. Otherwise system init time plus
  the 32-bit uptime counters, with the wrap chosen nearest to the current time.
  A flow shorter than 1 s counts as 1 s. A record with no time is a fault.
- Client: for download, post-NAT destination then destination. For upload, source
  then post-NAT source. An IPv4 address must lie in the subnet of its VLAN. An IPv6
  address must not be unspecified, link-local or multicast.
- Traffic that enters or leaves the router itself (interface ID 0) goes to
  `unattributed` and is not a fault. Traffic on another unmapped interface also goes to
  `unattributed`. Router containers use such interfaces all the time, so a small share
  is accepted. A VLAN interface with a new ID must not look complete, so more than
  10 % of the window bytes on unmapped interfaces makes the coverage `incomplete`.
  Traffic between two LAN interfaces is ignored.
- Tailscale exit-node traffic uses an interface of the router container. It is in
  `unattributed` and can set `incomplete` if it exceeds the 10 % limit.

## Window and coverage

The adapter reports a 60 s average over `[now - 120 s, now - 60 s]`. The 60 s
settle time leaves margin for a 30 s active timeout plus a 15 s inactive timeout
of the RouterOS export. A flow is allocated to the window by the overlap of its
interval, so the rate is an estimate. The API also returns
`max_export_lag_seconds` (largest delay from flow start to arrival in the window)
and `unmapped_interfaces` (at most 10 interface IDs).

`coverage` takes the first matching value:

| Value | Condition |
|---|---|
| `unverified` | `VALIDATED_EXPORT` is not `true`, or the interface map is incomplete |
| `warming_up` | the process is younger than 120 s |
| `no_export` | no IPFIX or template packet for 90 s |
| `incomplete` | a parse error, decoder error, dropped packet, full buffer or client overflow in the last 120 s; or more than 5 % of the window bytes arrived later than 60 s after the flow start; or more than 10 % of the window bytes use an unmapped interface other than ID 0 |
| `vlan_only` | more than 10 % of the VLAN bytes in the window have no client address |
| `ok` | none of the above |

The three share rules (late bytes, unmapped interface, no client address) apply only
if the rate of the affected bytes is also more than 0.1 Mbit/s (`GAP_FLOOR`). A small
flow in an idle window does not change the state. Late data changes the state after
the poll that reads the affected rows; a poll before the late export does not show it.

Export liveness comes from valid records and from the GoFlow2 packet counter, which
the adapter reads every 10 s.
The buffer holds 100000 records and 4096 client addresses for 300 s. The adapter
does not detect UDP loss between the router and the pod.

## Image

The Deployment pins `registry.home.antonu.org/apps/internet-traffic:v0.1.0`. The
image is multi-architecture because the cluster has AMD64 and ARM64 workers. Build
and push (operator-run, live registry write):

```sh
docker buildx build --platform linux/amd64,linux/arm64 \
  -t registry.home.antonu.org/apps/internet-traffic:v0.1.0 --push \
  kubernetes/apps/internet-traffic/collector
```

Read the index digest from the registry output. Replace the tag in
`deployment.yaml` with `v0.1.0@sha256:<digest>` before the first sync.

## Tests

Both tests are offline. The second one builds the image and runs it on an
`--internal` Docker network with synthetic IPFIX.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s kubernetes/apps/internet-traffic/collector
python3 kubernetes/apps/internet-traffic/collector/verify_image.py
```

No live acceptance is recorded. The RouterOS field set is an assumption from the
RouterOS documentation until a router capture confirms it.
