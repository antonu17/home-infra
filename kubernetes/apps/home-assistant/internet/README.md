# Internet telemetry in Home Assistant

The ConfigMap is mounted read-only at `/config/repo-internet`; the existing
configuration, Recorder database, `.storage` and local 5 GiB PVC retain their
owners. The existing home view must receive `home-card.yaml` through its editor;
the mount does not alter that view. The mounted package is inert until merged
into the existing private `/config/configuration.yaml`.

## FRITZ mapping

Add FRITZ!Box Tools against `192.168.178.1`, using a dedicated FRITZ user.
This user needs the Settings permission, so it is a
configuration-capable credential, not a read-only account.
Verify TR-064/UPnP access and the FRITZ!OS version. The package exposes seven
`input_text.internet_fritz_*` helpers for actual native entity IDs. `package.yaml` sets
them at each HA start. If an entity ID changes, change `initial` there. Received/sent rates require native `kB/s`; physical/provider rates
require native `kbit/s`. A unit mismatch makes the derived sensor unavailable.
Enable diagnostic link sensors if the integration has them disabled. Validate
that `link_kb_s_*` is physical and `max_kb_s_*` represents provider capacity on
this 6591 firmware; otherwise leave the relevant helper empty. WAN state uses the
native `Link` binary sensor. The connection is DS-Lite, so the native `Connection` sensor
(IPv4 only) is always off. Fixed entity names and unique IDs are in `package.yaml`.

## Private configuration merge

After Tracker exists, store two properties at Vault
`home-cloud/home-assistant/internet-monitoring`: `tracker_token` (the scoped
`results:read` Tracker token) and `traffic_token` (the collector API token).
Confirm that ESO has projected both header files in `/config/internet-private/`:
`headers.yaml` (from `tracker_token`) and `traffic-headers.yaml` (from
`traffic_token`). HA fails to start with a missing include file. Review the existing private file and
merge without replacing its existing keys:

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

If packages or dashboards already exist, merge only the new nested entries.
Validate HA configuration before a planned restart. Save a private copy of the
original file and home card for rollback. Do not commit them. Restore the
private file and old home view to roll back; leave the ESO Secret and historical
data in place. Configure the Recorder as described in the next section.

## Recorder

`sensor.internet_mikrotik_clients` carries the client lists as attributes. The
attributes change each 10 seconds and the HA volume has 5 GiB. Merge this entry
into the existing private `recorder:` block, after you review its filters:

```yaml
recorder:
  exclude:
    entities:
      - sensor.internet_mikrotik_clients
```

The normalized traffic, utilization, VLAN and test sensors stay in the Recorder.

The package is not activated in the production instance. `test_templates.py`
checks the configuration and the sensor and card templates against the pinned
2026.12.4 image with fixtures. Inspect mobile and desktop renders after activation.
The ordered activation list is in
[workplan](../../../../docs/internet-monitoring-workplan.md), section 11.
