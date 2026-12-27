# Orcastra Mini snap (proof of concept)

`snap install orcastra` runs Orcastra Mini on one host with no Docker. Each part of
`docker-compose.mini.yml` is a snap service:

| Compose service | Snap service | Listens on |
| --- | --- | --- |
| postgres (17) | `orcastra.postgres` (PGDG 17, runs as `snap_daemon`) | 127.0.0.1:54329 |
| redis | `orcastra.redis` (Ubuntu 24.04 redis, `snap_daemon`) | 127.0.0.1:63799 |
| vault | `orcastra.openbao` (OpenBao, the open-source fork with the same API) | 127.0.0.1:18200 |
| backend | `orcastra.backend` | 127.0.0.1:14050 |
| frontend | `orcastra.frontend` | 127.0.0.1:12025 |
| nginx | `orcastra.nginx` (TLS + client-certificate sign-in, `snap/local/conf/nginx.conf.in`) | 0.0.0.0:6969 |
| autoheal | `orcastra.watchdog` (restarts backend/frontend after 5 failed health checks) | none |

## Install

```bash
sudo snap install orcastra            # store; for a local build: sudo snap install --dangerous ./orcastra_*.snap
sudo snap set orcastra host=dashboard.example.com   # optional; default is the address of the default route
sudo orcastra status
sudo orcastra bootstrap-admin         # prints the admin.p12 password once
orcastra.url
```

Import `/var/snap/orcastra/common/admin.p12` into the browser, open the URL. Clusters are added
from the dashboard as in the Docker install. The backend reaches LXD over HTTPS with client
certificates (also for an LXD on the same host, for example `https://127.0.0.1:8443`), so the snap
needs no `lxd` interface. Builds exist for amd64 and arm64.

## Files

Everything lives in `/var/snap/orcastra/common` (root only):

- `orcastra.env`: generated secrets and settings (mode 600)
- `secrets/openbao-init.json`: OpenBao unseal key and root token. This is the installer's
  convenience mode, so the snap unseals itself after a reboot. To harden, move the file off the
  host; OpenBao then stays sealed after a reboot until an Administrator unseals it from Host Health.
- `postgres/17`, `redis`, `openbao/data`: data
- `certs/server.{crt,key}`: self-signed for `host`; put your own there and `touch certs/custom`
- `uploads`, `config`: what the image keeps in `/app/uploads` and `/app/config`

Backup: `sudo snap stop orcastra && sudo tar -C /var/snap/orcastra -czf orcastra-backup.tgz common && sudo snap start orcastra`
(or `sudo snap save orcastra`).

## Differences from the Docker install

- OpenBao 2.x instead of HashiCorp Vault 1.17 (Vault's BSL licence does not allow redistributing
  it in a product like this one). The backend talks to it through the same `/v1` API.
- nginx 1.24 from Ubuntu 24.04: `listen ... ssl http2` instead of `http2 on`, and loopback
  upstreams instead of the Docker resolver.
- Host Health shows the disk of `/var/snap/orcastra/common` (strict confinement hides the host mount table).
- No ACME/console vhost from the Mini override; put your own certificate in `certs/`.

## Move a Docker Mini to the snap

1. On the Docker host, as root (Vault must be unsealed; the token stays inside the backend container):
   `sudo python3 snap/migrate/orcastra-export-docker.py --compose-dir /opt/orcastra-mini --out /root/orcastra-export.tgz`
   (add `--stop` to stop the Docker stack first so nothing changes during the export).
2. Install the snap on the new host, then
   `sudo mkdir -p /var/snap/orcastra/common/import && sudo cp orcastra-export.tgz /var/snap/orcastra/common/import/`
3. `sudo orcastra import-docker /var/snap/orcastra/common/import/orcastra-export.tgz`

Carried over: the database, all Vault `secret/` entries (including the encryption key), the secret
keys and Authentik settings from `.env`, `config/` and uploads. Existing client certificates keep
working. Not carried over: the Vault PKI CA key (new certificates come from the snap's CA, which
browsers must trust), other Vault mounts, Redis (cache only) and the TLS certificate. The import
refuses to run twice unless `--force` is given. CI tests this on every push.

## Build

`snapcraft pack` from the repository root (needs LXD or Multipass), or push to
`feature/snap-poc`: `.github/workflows/snap.yml` builds it and tests install, sign-in, PKI and a
restart on a fresh runner, for amd64 and arm64, plus a Docker-to-snap migration.

## Not done yet

- Snap Store name registration and publishing
