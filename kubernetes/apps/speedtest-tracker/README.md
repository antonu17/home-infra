# Speedtest Tracker

This Argo-owned singleton provides scheduled benchmark history. The schedule is
`17 */6 * * *` (Europe/Berlin). An empty `SPEEDTEST_SCHEDULE` stops the scheduled
tests. The upstream multi-architecture GHCR image is
pinned to digest `sha256:3851956ddff5b230a096c5414bfdf005e91aff3af48da9bcb4327dc41eff49e4`.

Deployed on 2026-12-03 on `talos-worker-03`. The first test gave 265 Mbit/s download,
49 Mbit/s upload and 9 ms ping, and used 209 MB. No wired client comparison is recorded.

## Verified locally (2026-12-03, pinned image, no egress)

- The image starts with the capability set and `allowPrivilegeEscalation: false`
  from `deployment.yaml`.
- The cron schedule uses `DISPLAY_TIMEZONE` (`Europe/Berlin`), not UTC. The slots
  00:17, 06:17, 12:17 and 18:17 do not fall on the DST change.
- The API contract matches workplan section 7. An empty database returns HTTP 404
  with the message `No query results for model [App\Models\Result].`. A token with
  only `results:read` gets HTTP 403 on the run endpoint.
- One queue worker runs the jobs (`--tries=3`, job timeout 120 s). Tests cannot
  overlap.

## Configuration

- `speedtest-tracker-local-data`: 1 GiB RWO local PV at `/var/mnt/speedtest-tracker`
  on `talos-worker-03`, PV reclaim `Retain`. Kubernetes does not create the directory.
  It must exist, with owner 1000:1000, before the first start.
  Namespace and PVC have Argo prune protection; retention is not backup.
- `/config` holds SQLite and app state. Back it up consistently with `APP_KEY`
  to independent encrypted storage before enabling scheduled tests.
- Vault `home-cloud/speedtest-tracker/app` supplies `APP_KEY`, `ADMIN_NAME`,
  `ADMIN_EMAIL` and `ADMIN_PASSWORD` through scoped ESO. The admin values seed
  only a new database; use non-default credentials before first start. No public route.
- Only HA ingress TCP80 is allowed by the ingress policy. Verify kubelet probes
  and localhost port-forward behavior with Cilium before relying on them.
- Benchmark egress uses existing policy. Confirm Ookla control/data ports and
  node routing under a supervised test.

## Deployment and verification

All live commands are operator-run. Follow
[`docs/internet-monitoring-workplan.md`](../../../docs/internet-monitoring-workplan.md)
for preflight, diff, manual Argo sync and acceptance. Stage the app and credentials
first, run one supervised test from the authenticated UI, then set
`SPEEDTEST_SCHEDULE=17 */6 * * *` (00:17, 06:17, 12:17 and 18:17 Europe/Berlin)
after the performance and volume gate. Confirm one run per slot over two slots. Roll back scheduling by restoring the empty value
and syncing the app; retain PVC and credentials.
