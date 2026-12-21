# medvault

Deployment of `medvault` on the home cluster. The Helm chart is in the private
`antonu17/medvault` repository (`infra/k8s/medvault`). This directory holds what the
chart does not: namespace, secrets and data services. Hostnames:

- `medvault.home.antonu.org`
- `medvault-api.home.antonu.org`

Both names are covered by the wildcard certificate on Gateway `home-cloud`. Exposure is
home network only. Mailpit has no route.

## Contents

| File | Content |
|---|---|
| `namespace.yaml` | Namespace `medvault` |
| `vault-store.yaml` | SecretStore `home-cloud-vault` (Vault role `eso-medvault`) |
| `external-secrets.yaml` | ExternalSecrets for the application and the data services |
| `postgres.yaml` | Postgres 16 StatefulSet and Service |
| `redis.yaml` | Redis 7 Deployment and Service |
| `s3.yaml` | SeaweedFS StatefulSet and Service (S3 on 8333) |
| `clamav.yaml` | ClamAV Deployment and Service (clamd on 3310) |
| `mailpit.yaml` | Mailpit Deployment and Service (SMTP 1025, UI 8025) |

## Argo CD

Two Applications in AppProject `medvault` (`kubernetes/gitops/medvault.yaml`), both
without automated sync or pruning:

| Application | Wave | Source |
|---|---|---|
| `medvault-infra` | 0 | `kubernetes/apps/medvault` in this repository |
| `medvault` | 1 | `infra/k8s/medvault` in the medvault repository, pinned to a commit |

The `medvault` Application sets `targetRevision` to a full commit SHA and sets the
image tags through `helm.parameters`. Update these values for each release. The values
file `values-home.yaml` is in the medvault repository.

Argo CD reads the private repository through the credential in
`kubernetes/argocd/repo-credential.yaml` (Vault path `home-cloud/argocd/medvault-repo`).

## Vault and ESO

Terraform adds the roles `eso-medvault` (namespace `medvault`, reads
`home-cloud/medvault/*`) and `eso-argocd` (namespace `argocd`, reads
`home-cloud/argocd/*`). See `docs/secret-management.md`.

| Vault path | Used for |
|---|---|
| `medvault/postgres` (`password`) | `medvault-postgres` Secret |
| `medvault/redis` (`password`) | `medvault-redis` Secret |
| `medvault/s3` (`access_key_id`, `secret_access_key`) | `medvault-s3-config` Secret (SeaweedFS identity file) |
| `medvault/app` | `medvault-secrets` Secret: the application environment, see the application repository |
| `argocd/medvault-repo` (`username`, `token`) | Argo CD repository credential |

`medvault-secrets` copies every property of `medvault/app` into the Secret. Values that
go into URLs must be URL-safe. No secret value is in Git.

## Images

Application images are `linux/arm64` only, built on the `talos-rpi5` builder, and pushed
to `registry.home.antonu.org/apps/medvault-api:<tag>` and
`registry.home.antonu.org/apps/medvault-web:<tag>`. The registry allows anonymous pull. The
workloads are pinned to `kubernetes.io/arch: arm64` by the chart values.

Pinned upstream images. Each tag has `linux/amd64` and `linux/arm64` (checked with
`docker buildx imagetools inspect` on 2026-12-02).

| Component | Image |
|---|---|
| Postgres 16 | `postgres:16.16-alpine3.24` |
| Redis 7 | `redis:7.4.12-alpine` |
| SeaweedFS | `chrislusf/seaweedfs:4.56` |
| ClamAV | `clamav/clamav-debian:1.5.5` |
| Mailpit | `axllent/mailpit:v1.34.1` |

The security context of each data service follows the image user (Postgres 70, Redis
999, SeaweedFS and Mailpit 1000). ClamAV keeps the upstream root start because the init
script drops privileges itself. These contexts have not run on the cluster yet; check
the first start of each pod.

## Storage and backup

| Claim | Size | Class | Reclaim |
|---|---|---|---|
| `data-medvault-postgres-0` | 10 Gi | `synology-block` | Retain |
| `data-medvault-s3-0` | 20 Gi | `synology-block` | Retain |

Both claims come from StatefulSet `volumeClaimTemplates` with
`persistentVolumeClaimRetentionPolicy` `Retain` on delete and on scale-down. Argo CD
does not track them, so pruning cannot remove them. Redis uses `emptyDir` and loses its
data on restart. ClamAV and Mailpit use `emptyDir` and lose their data on restart.

The Synology LUN, its retained PV and NAS snapshots share one failure domain and are
not an independent backup. No other backup is configured.

ClamAV is pinned to `talos-worker-01` (requests 1.5 Gi, limit 2.5 Gi). The first start
downloads signatures and can take several minutes. Postgres, SeaweedFS, Redis, Mailpit
and cloudflared are also pinned to `talos-worker-01`, so that worker-03 keeps memory for
the voice services. worker-01 is amd64; these upstream images include amd64. The API,
worker, web and app images are arm64 only, and the chart `values-home.yaml` pins them to
arm64 nodes. A move of Postgres or SeaweedFS detaches and attaches the `synology-block`
LUN, so the service stops until the pod is Ready on the new node.

## Deployment

1. Review and apply the Vault Terraform for `eso-argocd` and `eso-medvault`.
2. Write the Vault secrets for the paths above. The application repository writes
   `medvault/postgres`, `medvault/redis` and `medvault/s3` together with `medvault/app`,
   so that the values in all four paths match. Do not generate these values again in
   this repository. Write the repository credential:

   ```sh
   vault kv put home-cloud/argocd/medvault-repo \
     username='antonu17' token='REPLACE_WITH_GITHUB_READ_ONLY_REPO_TOKEN'
   ```

3. Push the images, then set `targetRevision` and the image tags in
   `kubernetes/gitops/medvault.yaml`. Commit and push this repository.
4. Sync in order: `argocd`, `gitops`, `gateway`, `medvault-infra`, `medvault`. Do not
   prune. Wait for the data services to become Ready before the `medvault` sync:

   ```sh
   kubectl -n medvault get externalsecret
   kubectl -n medvault rollout status statefulset/medvault-postgres statefulset/medvault-s3
   kubectl -n medvault rollout status deployment/medvault-redis deployment/medvault-clamav --timeout=900s
   ```

## Verification

Read-only checks:

```sh
kubectl -n medvault get pod,pvc,service,httproute,ciliumnetworkpolicy
kubectl -n medvault get externalsecret
kubectl -n medvault port-forward service/medvault-mailpit 8025:8025
```

ExternalDNS creates the DNS records from the HTTPRoutes.

## Rollback

To remove the workloads, delete the `medvault` Application. Keep `medvault-infra` and the
retained claims until the data is not needed. Do not delete the PVCs, PVs or LUNs
without a decision to lose the data.
