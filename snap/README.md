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
from the dashboard as in the Docker install. For an LXD on the same host:
`sudo snap connect orcastra:lxd lxd:lxd`.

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
- `app/core/node_metadata.py` reads `ORCASTRA_CONFIG_DIR` (patched at build time; upstream fix pending).

## Build

`snapcraft pack` from the repository root (needs LXD or Multipass), or push to
`feature/snap-poc`: `.github/workflows/snap.yml` builds it and tests install, sign-in, PKI and a
restart on a fresh runner.

## Not done yet

- Snap Store name registration and publishing (needs the Sivali Ubuntu One account)
- Migrating an existing Docker Mini (pg_dump/restore plus a Vault-to-OpenBao export of the PKI)
- arm64 build
- Store review for the `lxd` interface auto-connection
