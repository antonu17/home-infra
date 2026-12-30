# Network addressing plan

This document records current allocations and explicitly reserved space.
Reconciled with repository source and operator evidence on 2026-10-10;
no live infrastructure queries were performed by the agent. Inventory/API
automation remains planned, not an existing source of truth.

Synology `pulsar` is now `192.168.40.5/24` in VLAN400 (Home Cloud),
gateway `192.168.40.1`: operator DNS, packet capture and DSM access confirmed
the move on 2026-10-10. Its former VLAN100 address was `192.168.100.5`.

## VLAN summary

| VLAN | Name | Subnet | Gateway | DHCP range | Notes |
|---:|---|---|---|---|---|
| 1 | Management | `192.168.88.0/24` | `192.168.88.1` | None | Existing router and infrastructure management |
| 100 | Home | `192.168.100.0/24` | `192.168.100.1` | `192.168.100.50-254` | Trusted household network; DHCP DNS `192.168.100.1` (2026-10-10 export) |
| 200 | Guest | `192.168.200.0/24` | `192.168.200.1` | `192.168.200.2-254` | Guest Wi-Fi |
| 300 | IoT | `192.168.30.0/24` | `192.168.30.1` | `192.168.30.100-199` | TV, printer and smart devices; router DNS `.30.1` |
| 400 | Home Cloud | `192.168.40.0/24` | `192.168.40.1` | `192.168.40.100-199` | Talos, Kubernetes and RouterOS-native PXE |

## IPv6 home ULA allocation

The home allocation is `fdb5:841f:2eb7::/48`. The first three hextets identify
the site. The fourth hextet uses the VLAN label as written, without decimal-to-hex
conversion. Each routed LAN receives a /64 and the RB5009 gateway is ::1.
The /48 is an address-plan allocation; interfaces and SLAAC use the individual /64s.

| VLAN | Prefix | Gateway | State |
|---|---|---|---|
| 300 | `fdb5:841f:2eb7:300::/64` | `fdb5:841f:2eb7:300::1/64` | Confirmed 2026-11-05 |
| 400 | `fdb5:841f:2eb7:400::/64` | `fdb5:841f:2eb7:400::1/64` | Confirmed 2026-11-05 |

File25 owns these ULA addresses and ND profiles. VLAN100 currently uses a public
/64, with no home ULA assigned. VLAN1 and VLAN200 have no configured home ULA.
Additional VLAN allocations require an explicit configuration change.

Thread prefixes are separate allocations advertised by border routers. On
2026-11-05, thread-rio-sync installed `fd97:72fc:f25f:1::/64` through tado.
The WAN-learned `fd0b:efcc:b448::/64` is outside the home allocation.
The RIO container uses IPv4 `192.168.30.9/24` in VLAN300.

## VLAN 400 — Home Cloud

| Range | Intended use |
|---|---|
| `192.168.40.1` | RB5009 gateway, DNS resolver, DHCP and TFTP server |
| `192.168.40.2-4` | Reserved network infrastructure |
| `192.168.40.5` | Synology NAS (`pulsar`), observed live 2026-10-10 |
| `192.168.40.6-9` | Reserved network infrastructure |
| `192.168.40.10` | Reserved for a future inventory/API service; currently unused |
| `192.168.40.11-19` | Reserved supporting infrastructure |
| `192.168.40.20` | Kubernetes API virtual IP (`k8s.home.antonu.org`) |
| `192.168.40.21` | First Talos control-plane node (`talos-cp-01`) |
| `192.168.40.22` | Retired node address; no current peer (operator confirmed 2026-10-10) |
| `192.168.40.23` | Retired node address; no current peer (operator confirmed 2026-10-10) |
| `192.168.40.24-29` | Additional Talos control-plane reservations |
| `192.168.40.30-39` | Unused historical LB reservation; service IPs now use `10.40.0.0/24` |
| `192.168.40.40` | `talos-worker-01`, Synology VMM worker, DHCP reservation |
| `192.168.40.41` | `talos-worker-02`, physical worker, DHCP reservation |
| `192.168.40.42` | `talos-worker-03`, physical worker, DHCP reservation |
| `192.168.40.43-99` | Reserved additional VM or physical nodes |
| `192.168.40.100-199` | Dynamic DHCP and machine discovery pool |
| `192.168.40.200-254` | Unallocated expansion space |

RouterOS is the sole DHCP authority. Its native TFTP server supplies only the
small iPXE bootstrap and scripts. Large operating-system artifacts are served
by the local Image Factory and registry, not stored on the router.

The checked-in iPXE menu still uses HTTP to the local factory; see the explicit
configuration drift in [PXE](pxe.md). Both physical Raspberry Pi workers are
already in VLAN400 at `.41` and `.42`. Aruba/ether7 does not need VLAN400.

## Service names

| Name | Address / target | Purpose |
|---|---|---|
| `router.home.antonu.org` | `192.168.88.1` | MikroTik management; primary Home management IP remains `192.168.100.1` |
| `aruba.home.antonu.org` | `192.168.88.3` | Aruba AP management |
| `printer.home.antonu.org` | `192.168.30.3` | IoT Wi-Fi printer, existing DHCP reservation |
| `3dprinter.home.antonu.org` | `192.168.30.4` | Bambu P2S; DHCP reservation for Wi-Fi MAC `EC:B5:0A:86:6F:30` |
| `pulsar.home.antonu.org` | `192.168.40.5` | Synology DSM; CSI API access over hostname-based HTTPS/443 |
| `pihole.home.antonu.org` | `172.31.254.2` | MikroTik Pi-hole frontend; Home access only |
| `vault.home.antonu.org` | `192.168.40.5` | Synology Vault frontend |
| `talos.home.antonu.org` | `192.168.40.5` | Self-hosted Image Factory, HTTPS |
| `registry.home.antonu.org` | `192.168.40.5` | OCI registry for promoted Talos installers, HTTPS |
| `registry-ui.home.antonu.org` | `192.168.40.5` | Read-only web UI for the OCI registry, HTTPS |
| `k8s.home.antonu.org` | `192.168.40.20` | Kubernetes API VIP, TCP/6443 |
| `argocd.home.antonu.org` | `10.40.0.10` | Repository Gateway VIP; current DNS reconciliation is failing (see ExternalDNS guide) |

The implemented uplink places NAS management, storage, services and VMM guests on untagged
VLAN400 through `syno1`, an access port accepting no VLAN-tagged frames.
NAS/VMM traffic on this uplink must be untagged in both directions.
NAS-to-node traffic then stays within Home Cloud; Home
clients reach the NAS through routed firewall policy. Previously, NAS services
used VLAN100 while VMM guests used tagged VLAN400. DNS records, CSI/iSCSI target
references, service bindings and certificates must be checked separately for the
new address; this documentation does not change them or confirm live DNS values.
The 2026-10-10 DHCP export advertises router `192.168.100.1` as Home DNS,
superseding the older `.100.2` DHCP setting. The NAS move does not transfer
either resolver address; any remaining `.100.2` service is not established by
the DHCP export. The old RouterOS DNS scripts still contain the previous
NAS address and must not be treated as current target configuration.

Talos management currently uses the real control-plane endpoint `.21`
(the operator confirmed `.22`/`.23` retired on 2026-10-10)
(TCP/50000), not the Kubernetes VIP. As reported on 2026-10-02, Cilium LB-IPAM
uses `10.40.0.0/24`. All four nodes (ASN 65001) peer with RB5009
`192.168.40.1` (ASN 65000), advertising allocated Service VIPs as /32 routes.
This is routed service space, not a new VLAN/subnet interface on the router.
No permanent BGP /24 aggregate is introduced. See [GitOps](gitops.md) for the
deployed Gateway's configured stable VIP, DNS and separate Tailscale prerequisites.

## Minecraft service reservation — prepared 2026-10-24

| Name | Address | Ports / owner |
|---|---|---|
| `crafty.home.antonu.org` | `10.40.0.10` | Shared Gateway HTTPS443, HTTP80 redirect; minecraft-fabric HTTPRoutes |
| `minecraft.home.antonu.org` | `10.40.0.20` | Cilium LoadBalancer, TCP25565 and UDP24454; minecraft-fabric Service |
| Internet traffic IPFIX receiver | `10.40.0.21` | Reserved Cilium LoadBalancer UDP2055; verify live availability before activation |

`10.40.0.20` is reserved in source; check live Service allocations before sync.
It is distinct from Kubernetes API VIP `192.168.40.20`. ExternalDNS owns the new
A/TXT records after the ownership/collision checks in the application runbook.

## Common DHCP — operator export 2026-10-10

`network/mikrotik-rb5009upr/10-dhcp.rsc` now covers Home100, Guests200, IoT300
and Cloud400, using server names `dhcp100-home`, `dhcp200-guest`, `dhcp300-iot` and
`dhcp400-home-cloud`. Each scope advertises its `.1` gateway as DNS. Home also
advertises DHCP domain `home.antonu.org`; no DNS record is created. Cloud retains
next-server `192.168.40.1` and boot filename `ipxe-x86_64.efi` from the supplied
export, despite the older PXE guide naming a different file.

The supplied export contained Home `.100.26` (now identified as the printer),
CP `.40.21`, and workers `.40.40`, `.40.41`, `.40.42`. The common file preserves
the node reservations and moves only that exact printer identity to IoT `.30.3`. Other leases are preserved. The export omits
pool ranges: the table above records planned/fallback ranges, not confirmed live
pool values. Existing pools are left unchanged until `/ip pool export` is supplied;
missing pools use the documented ranges. No VLAN1/500 DHCP is activated. Configuration
is operator-reported; DHCP delivery and PXE functionality have not been tested here.

## Aruba and printer Wi-Fi follow-up (2026-10-10)

Aruba management is `192.168.88.3/24` on native VLAN1, gateway `192.168.88.1`.
RouterOS policy permits Home full L3 access to this exact IP, including SSH and
the observed HTTPS redirect from 443 to 4343. Ether7 is configured for
native1/tagged100,200,300 membership; VLAN300 is for the printer/IoT SSID, not AP
management. The operator confirmed the printer is now `192.168.30.3` on
2026-10-10. This confirms the address, not every AP configuration detail or
printing protocol. No DNS record is created.

Printer reservation confirmed by operator 2026-10-10: Wi-Fi MAC
`40:23:43:D9:F3:90` → `192.168.30.3/24`, gateway/DNS `192.168.30.1`,
server `dhcp300-iot`. The configuration replaces its former Home reservation
`192.168.100.26` and adds the exact address to `PRINTERS`. The operator clarified on 2026-10-10 that Guests must not print. The updated
firewall source retires the former `Guest IPP printers` allow rule; Guest→IoT
is denied, including this printer. Home printing remains covered by Home→IoT.
Guest discovery remains excluded; the reported absence of discovery is expected
for mDNS-based discovery. Direct printing is not authorized from Guest.

## Discovery and incident references

IPv4 mDNS uses the RouterOS native repeater across VLAN100/300/400. File18 now
prepares unrestricted routed IPv4 multicast between those three VLANs in all six
directions, with TTL=1→2 and IGMP membership-driven delivery. IPv6 and local
224.0.0.0/24 are outside PIM routing. Guests and Management remain excluded.
Broad multicast policy was requested2026-10-12 and is not live-validated.
The operator confirmed earlier DLNA discovery/playback on2026-10-11, but Samsung
currently works only in VLAN400; other clients work across VLANs.
See [PIM configuration](../network/mikrotik-rb5009upr/ssdp-pim.md). The former
ARM64 relay sources are retired; [container/VETH/storage removal](../network/mikrotik-rb5009upr/ssdp-container-removal.md)
is prepared for the operator, not confirmed complete. Existing NAS unicast
permissions remain; IPv6 has not been validated. The
[DLNA postmortem](../incidents/postmortems/2026-10-10-pulsar-dlna-discovery.md)
describes the historical relay incident, not the current delivery mechanism.

The numbered, idempotent router source is
[network/mikrotik-rb5009upr](../network/mikrotik-rb5009upr/README.md).
VLAN500 remains inactive. Application DNS records belong to ExternalDNS;
its current crash loop is recorded in [ExternalDNS](external-dns.md).

Static infrastructure names in this table are owned by
[`14-static-dns.rsc`](../network/mikrotik-rb5009upr/14-static-dns.rsc);
Gateway HTTPRoute names such as `argocd` remain ExternalDNS-owned.

## Prepared Tailscale transit (2026-10-11)

Synology Tailscale was shut down by the operator. The MikroTik replacement is
prepared in [the Tailscale runbook](../network/mikrotik-rb5009upr/tailscale/README.md),
not confirmed deployed. Its isolated container transit proposes
`172.31.255.0/30`: RouterOS `172.31.255.1`, container `172.31.255.2`.
This is a proposed allocation requiring overlap checks, not a confirmed live subnet.
Desired advertised routes are Kubernetes services `10.40.0.0/24`, Home Cloud
`192.168.40.0/24` and Home `192.168.100.0/24`. Exit-node advertising is enabled in the prepared configuration.

2026-10-12 SSDP expansion (prepared, not live-tested): clients100→servers400,
clients300→servers400 and clients100→servers300. File18 now permits Cloud-wide
SSDP announcements and UDP source1900 discovery replies from Cloud/IoT toHome.
IoT general initiation remains denied; new source1900 exceptions are stateless.
Non-NAS400 HTTP/media/control may still need separate unicast permissions.
See the PIM runbook for application, checks and rollback.

2026-10-12: broad multicast policy supersedes the prepared SSDP-only expansion above.

Samsung UE43RU7099UXZG: reserved Wi-Fi192.168.30.107 (8C:79:F5:A5:C6:E8),
Ethernet192.168.30.110 (00:C3:F4:8B:7C:92), prepared2026-10-12. Both belong
to SSDP-SUBNET-CLIENTS for NAS UDP3942 reply SNAT to192.168.30.1. Temporary
workaround confirmed on both interfaces; permanent file19 import remains unconfirmed.

M5Stack Atom Echo voice satellite: reserved `192.168.30.115` (`8C:94:DF:17:A2:58`), imported and working, operator-confirmed 2026-12-30. It is in `VOICE-SATELLITES`, which may reach `10.40.0.10` TCP 443 for Home Assistant audio.

## Pi-hole container subnet

`bridge-pihole` uses `172.31.254.1/30`; `veth-pihole` uses `172.31.254.2/30`.
This is separate from Tailscale `172.31.255.0/30`. Files20/21/22 keep DHCP's
per-VLAN `.1` DNS addresses and DNAT client UDP/TCP53 to Pi-hole without SNAT.
Home100, Guest200, IoT300 and Cloud400 retain their real source addresses.
Public upstream is `1.1.1.1`; RouterOS independently uses the same public resolver.
Pi-hole forwards infrastructure/local PTR queries to RouterOS at `.254.1`;
ExternalDNS retains application A records on RouterOS; Pi-hole forwards
`home.antonu.org` there through `.254.1`.
Data and image root use built-in flash (`flash/volumes/pihole`,
`flash/containers/pihole`). Home administration, NAS TLS verification and
DNS forwarding have separate scoped rules.
See [deployment and rollback](../network/mikrotik-rb5009upr/README.md#router-local-pi-hole).
