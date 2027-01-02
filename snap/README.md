# Orcastra Mini snap

`snap install orcastra` runs Orcastra Mini on one host without Docker. Each part of
`docker-compose.mini.yml` is a snap service:

| Compose service | Snap service | Listens on |
| --- | --- | --- |
| postgres (17) | `orcastra.postgres` (PGDG 17, runs as `snap_daemon`) | a Unix socket in `run/sock` |
| redis | `orcastra.redis` (Ubuntu 24.04 redis, `snap_daemon`, asks for a password) | a Unix socket in `run/sock` |
| vault | `orcastra.openbao` (OpenBao, the open-source fork with the same API) | 127.0.0.1:334, 335 |
| backend | `orcastra.backend` | 127.0.0.1:336 |
| frontend | `orcastra.frontend` | 127.0.0.1:337 |
| nginx | `orcastra.nginx` (TLS and client-certificate sign-in) | 0.0.0.0:6969, and [::]:6969 where the host has IPv6 |
| autoheal | `orcastra.watchdog` | none |

Only root can listen on ports below 1024, so another user of the host cannot take the place of a service.
Only root and the two services can enter `run/sock`. The loopback ports answer every user of the host,
and ask for the same credentials as the dashboard does. On a host with other users, set `https-port` to a
port below 1024 as well, such as 443: 6969 is free for anybody while nginx is down. Version 1.0.0
answered on IPv4 only: with a public IPv6 address, check that the firewall covers it before the update.
`status` warns when the host has lowered that limit (`net.ipv4.ip_unprivileged_port_start`). An install
or update stops, and says why, when another program holds one of these ports. To look into the database:
`sudo psql -h /var/snap/orcastra/common/run/sock -p 54329 -U orcastra`, with `POSTGRES_PASSWORD` from
`orcastra.env`. Version 1.0.0 used the loopback ports 54329, 63799, 18200, 18201, 14050 and 12025.

## Install

```bash
sudo snap install orcastra            # a local build: sudo snap install --dangerous ./orcastra_*.snap
sudo orcastra status
sudo orcastra bootstrap-admin         # writes admin.p12 and prints its password once
orcastra.url                          # the address to open
```

Import `/var/snap/orcastra/common/admin.p12` into the browser, open the address, then delete the file.
`bootstrap-admin` waits until the dashboard is up, which takes a minute or two right after the install.

Clusters are added from the dashboard as in the Docker install. The backend reaches LXD over HTTPS
with client certificates (also an LXD on the same host, for example `https://127.0.0.1:8443`), so the
snap needs no `lxd` interface. Builds exist for amd64 and arm64.

## Settings

| Setting | Meaning | Default |
| --- | --- | --- |
| `host` | DNS name or IP address operators open | the address of the default route |
| `https-port` | port of the dashboard | 6969 |
| `console-host` | a second DNS name that serves console links and nothing else | none |

```bash
sudo snap set orcastra host=dashboard.example.com https-port=443
sudo snap unset orcastra host
```

`http://` on the dashboard's port leads to `https://`.

A value that cannot work is refused with the reason, and the dashboard goes on with the old one. That
covers names and addresses that are not valid, the ports Orcastra uses itself, a port another program
holds, and a certificate nginx does not accept.

Without `host` the dashboard follows the network. When the address changes, or the network comes up
after the snap at boot, browsers are sent to the new address within about two minutes and the
self-signed certificate is made again for it. An address the host still has is kept, so a VPN that
comes and goes moves nothing. Set `host` when operators use a DNS name.

`console-host` needs a DNS record to this host and a certificate that names it. The self-signed one
does; your own has to. Without it, console links open on the dashboard's address.

## Files

Everything lives in `/var/snap/orcastra/common` (root only):

- `orcastra.env`: generated secrets and settings (mode 600). An update adds the settings a new version
  needs and never changes a value that is there.
- `secrets/openbao-init.json`: OpenBao unseal key and root token. With it the snap unseals itself after
  a reboot or a crash. To harden, move the file off the host; OpenBao then stays sealed until an
  Administrator unseals it from Host Health.
- `postgres/17`, `redis`, `openbao/data`: data
- `certs/server.{crt,key}`: self-signed, valid for 825 days and renewed in the last 30, after which a
  browser asks once more to accept it. To use your own, which the snap never changes, put it there,
  `sudo touch certs/custom` in the same folder, and `sudo snap restart orcastra.nginx`
- `uploads`, `config`: what the image keeps in `/app/uploads` and `/app/config`
- `backups`: copies made before an update (below)
- `nginx/logs`: the access log, cut at 50 MB with five older files kept

## Back up and restore

Stop the services first. A copy of a running database cannot be trusted.

```bash
sudo snap stop orcastra
sudo snap save orcastra               # prints the number of the snapshot
sudo snap start orcastra
```

To restore, on the same host or a new one where the snap is installed:

```bash
sudo snap stop orcastra
sudo snap restore <number>
sudo snap start orcastra
```

The order matters. If a restore runs without the stop, the watchdog notices the replaced folder and
starts every service on it within a minute, but changes made in between are lost.
`snap export-snapshot <number> <file>` and `snap import-snapshot <file>` move a snapshot to another host.
Keep the snapshot until the dashboard is up: when an install fails, snapd deletes the data restored before it.

## Updates, and the way back

snapd updates the snap by itself. Before a new version starts, the snap copies the database, the
secrets, OpenBao's data, the settings, `config` and the certificates to `backups`. If that copy cannot
be made, for example because the disk is full, the update does not happen and the old version goes on.
The copy needs free space of about a third of the data plus 300 MB. Copies of the last two versions stay.
Uploads are not in it, since an update does not touch them.

An older version cannot read a database that a newer one has changed, so `snap revert` alone leaves the
dashboard down. To go back:

```bash
sudo orcastra backups                 # what can be restored
sudo orcastra restore-backup          # the newest copy of the previous version; asks first
sudo snap revert orcastra
```

What was changed after the update is not in that copy. It is not deleted either: `restore-backup` keeps
the current data in `backups/replaced-...`.

If you reverted first and the backend does not start, restore in the old version: `restore-backup` takes
the copy made when that version was updated. Then start it. Do not revert a second time.

```bash
sudo orcastra restore-backup
sudo snap start orcastra
```

Version 1.0.0 has no `restore-backup`. There run `sudo snap refresh orcastra` to return to the new
version, then the commands above.

To hold updates until it suits you: `sudo snap refresh --hold=72h orcastra`.

## Recovery

| Problem | What to do |
| --- | --- |
| No Administrator can sign in: every certificate is lost, revoked or expired | `sudo orcastra recover-admin you@example.com`. It prints where the new certificate is and its password. When another Administrator can still sign in, it refuses unless you add `--force` |
| An operator lost their access before 1.1.0, and API keys they made may still work | `sudo orcastra revoked-access` lists them. An integration may use one, so rotate a key you still need on the **API Keys** page first, then run it again with `--end you@example.com` or `--end-all` |
| A service is down | `sudo orcastra status`, then `sudo orcastra logs <service>` |
| OpenBao is sealed | It unseals itself within half a minute when `secrets/openbao-init.json` is there. Otherwise unseal it in Host Health |
| The browser says the certificate has expired or is not valid yet | The page shows the server's clock. Correct the clock, or issue a new certificate |
| `status` says the disk is LOW | Free space. PostgreSQL stops when the disk is full |

## Differences from the Docker install

- OpenBao 2.x instead of HashiCorp Vault 1.17 (Vault's BSL licence does not allow redistributing
  it in a product like this one). The backend talks to it through the same `/v1` API.
- nginx 1.24 from Ubuntu 24.04. The snap serves the same `mini/nginx/mini.conf` and
  `zz-console.conf` as Docker; `snap/local/bin/edge.py` changes only the lines that name Docker's
  hosts, paths and ports, and stops when it meets one it does not know.
- Host Health shows the disk of `/var/snap/orcastra/common` (strict confinement hides the host mount table).
- No ACME; put your own certificate in `certs/`.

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
refuses to run twice unless `--force` is given. The database in a bundle decides who the Administrators
are, so take in only one you exported yourself. Links in `config/` and uploads are left out. A bundle that cannot be read changes nothing, and a
connection that drops does not stop it: its lines are also in `run/import.log`. CI tests this on every push.

## Build and release

`snapcraft pack` from the repository root (needs LXD or Multipass). A push to `orcastra-mini` or
`feature/snap-**` builds amd64 and arm64 in `.github/workflows/snap.yml` and tests, on fresh runners,
the install, sign-in, PKI, restart, a move from Docker, the update from the version the store serves
and the way back, every setting, a changing address, snapshots, and the repairs.

`.github/workflows/snap-publish.yml` sends the snaps of a green run to `latest/edge`: push the tag
`snap-edge-<run id>` on the commit that run built. `snapcraft release orcastra <revision> stable
--progressive <percent>` moves a revision on to `latest/stable`, for amd64 and arm64 each.
