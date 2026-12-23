# Hosting Trace

Run one Compose stack for an invite-only site. Web handles the browser, API,
MCP and Lab; an offline worker shares `trace-data` with web. PostgreSQL stores
accounts and permissions in the private `identity-data` volume.

## Install

Follow the [Quick Start](../README.md#quick-start), and keep `.env` at mode
`0600`. Anyone with Docker access can inspect its database password. Changing
`POSTGRES_PASSWORD` later doesn't rotate the password in an existing database.

For remote access, put an HTTPS reverse proxy in front of
`TRACE_BIND_IP:TRACE_PORT` and preserve the `Host` and `Authorization` headers.
Set `TRACE_HOST` to the public hostname and `TRACE_PUBLIC_URL` to the exact
HTTPS origin. Trace ignores forwarded client headers (`proxy_headers=False`).
If `TRACE_BIND_IP` is not loopback, other devices on that network can open
Trace over unencrypted HTTP. Sign in only through HTTPS and firewall the port
so only the proxy's address can reach it. Docker publishes ports past most host
firewalls such as ufw, so put that rule in the `DOCKER-USER` chain or on the
network.

## Update

[Back up both volumes](#back-up-and-restore-both-volumes) before changing the
Compose file or `.env`. The Compose file belongs to the release: when the release
changes it, replace `docker-compose.yml` with that release's file first, and use
that same file for every command below. Then update:

```sh
docker compose pull
docker compose up -d --wait --wait-timeout 180
```

Check `/api/health/ready` and confirm `/mcp` rejects anonymous requests. If web
doesn't become healthy, run `docker compose logs web`. Compose doesn't roll
back automatically. Going back to an older release means restoring the backup
made before the upgrade, with that release's image and Compose file.

Identity migration `003_project_sharing.sql` adds `projects.general_access`.
Once applied, older Trace images refuse to start against that database because
they strictly validate migration versions and checksums. To roll back, restore
the backup made before the upgrade with its matching image and Compose file.

### Upgrade to a release with firmware runs

Firmware runs need the `emulator` service, which an image update alone does not
add. Replace `docker-compose.yml` with the file from the release you install,
keep `.env`, then pull and start as above. `TRACE_IMAGE` in `.env` must name that
release or a later one. An older or pinned older image has no emulator service,
so `docker compose up -d --wait` fails with the new file. The old file with the
new image keeps working; firmware runs are refused until you replace it.

Package checks also change: packages made before this version must be made
again, and an ordinary IC needs a classification before a package is accepted.
See [declaring MCUs](firmware-lab.md#declare-and-inspect-mcus) and
[exceptions and manufacturing](firmware-lab.md#exceptions-and-manufacturing).

### Pin or verify a release

Only a digest pin guarantees the same image. Set `TRACE_IMAGE` in `.env` to a
digest reference, then pull and start as above. A tag can move. To verify a
release, download `release.json` and `release.sigstore.json` from that release
and get `verify.py` from the same tag at
`https://raw.githubusercontent.com/mattv8/trace/<tag>/docker/scripts/verify.py`.
With Cosign 3 and the independently checked release commit, run:

```sh
python3 verify.py release.json release.sigstore.json "$EXPECTED_SHA"
```

Set `TRACE_IMAGE` to the digest reference it prints. Releases up to v0.9.0
were published to GHCR with an older layout; the first Harbor release is newer
than v0.9.0. Don't run an older image after migration without restoring its
matching backup.

## Back up and restore both volumes

Stop writes from all clients, operators and workers. Before changing the Compose
file or `.env`, run these commands in the deployment directory and keep the
resulting files together in a protected backup location:

```sh
umask 077
backup="backup-$(date +%Y%m%d-%H%M%S)"
mkdir "$backup" &&
docker compose stop web worker &&
docker inspect "$(docker compose ps -aq web)" --format '{{.Image}}' > "$backup/image-id.txt" &&
docker image inspect "$(cat "$backup/image-id.txt")" --format '{{index .RepoDigests 0}}' > "$backup/image-digest.txt" &&
cp .env docker-compose.yml "$backup/" &&
docker compose exec -T identity-db pg_dump -U trace -Fc trace > "$backup/identity.dump" &&
docker compose run --rm -T --no-deps web tar -C /data -cf - . > "$backup/projects.tar" &&
echo "Backup complete: $backup"
docker compose start web worker
```

Continue only if it prints `Backup complete`, then copy the new directory to a
protected location. Recording the digest requires an image pulled from a registry.
`start` resumes existing containers without applying a pending update.

### Rehearse a restore

Use a separate protected directory with a copy of the backup files, including
its `docker-compose.yml`, which matches `image-digest.txt`. Don't use the current
file for a rehearsal. Edit the copied `.env` so the rehearsal cannot touch the
live site or send email:

- Remove `COMPOSE_PROJECT_NAME` and every `TRACE_SMTP_` setting.
- Set `TRACE_IMAGE` to the reference in `image-digest.txt`.
- Set `TRACE_PORT` to an unused port, `TRACE_BIND_IP=127.0.0.1`,
  `TRACE_HOST=localhost` and `TRACE_PUBLIC_URL=http://localhost:<port>`.

Keep `-p rehearsal` on every command:

```sh
docker compose -p rehearsal up -d --wait identity-db
docker compose -p rehearsal exec -T identity-db pg_restore -U trace -d trace --exit-on-error --no-owner < identity.dump
docker compose -p rehearsal run --rm -T --no-deps web tar -C /data -xf - < projects.tar
docker compose -p rehearsal up -d --wait
```

Check sign-in, membership, the current revision and an artifact, then delete
the rehearsal and its volumes with `docker compose -p rehearsal down -v`. The
`emulator` service has no data of its own; a firmware run in the rehearsal is
optional.

### Restore the live site

This replaces all current data with the backup, so [rehearse](#rehearse-a-restore)
that backup first and keep a copy of it on another machine. A restore can revive revoked
credentials and shares, so reconcile changes made since the backup. From the
deployment directory, with `backup` set to the backup directory:

```sh
docker compose down
cp "$backup/.env" "$backup/docker-compose.yml" .
docker compose config --format json | jq -r '.volumes[].name'
```

Set `TRACE_IMAGE` in `.env` to the reference in `image-digest.txt`. The printed
volumes are `trace-data` and `identity-data`, which hold the data the backup
restores, and `firmware-runs`, the emulator's shared folder. `firmware-runs` holds
nothing to keep. Remove `trace-data` and `identity-data` with `docker volume rm`
(with the project prefix Compose prints), then load the backup:

```sh
docker compose up -d --wait identity-db &&
docker compose exec -T identity-db pg_restore -U trace -d trace --exit-on-error --no-owner < "$backup/identity.dump" &&
docker compose run --rm -T --no-deps web tar -C /data -xf - < "$backup/projects.tar" &&
docker compose up -d --wait
```

If a step fails, web and worker stay stopped. Remove both volumes again and
repeat the load after fixing the cause.

## Upgrade from the gateway layout

Installations up to v0.9.0 used the project name `trace-production`, a pinned
GHCR image and an HAProxy gateway on `TRACE_BIND_IP:8300`. The new layout has no
gateway, so the filter on the proxy's address (`TRACE_EDGE_IP`) goes away. Add a
[firewall rule](#install) first if only the proxy may reach Trace.

1. [Back up both volumes](#back-up-and-restore-both-volumes). Also copy
   `identity.sql` and the `gateway` directory into the backup; the old layout
   can't start without them.
2. Create a protected `prepared` directory with the new `docker-compose.yml` and
   a copy of `.env`. In that copy set `TRACE_PORT=8300` and remove `TRACE_IMAGE`,
   `TRACE_RELEASE` and `TRACE_EDGE_IP`. Keep the other values, and carry over
   local Compose changes such as [approval mounts](simulation.md).
3. The new file doesn't fix the project name. If the deployment directory isn't
   named `trace-production`, add `COMPOSE_PROJECT_NAME=trace-production` to the
   prepared `.env`. Otherwise Compose creates empty volumes.
4. Check the volume names and pull while the site is still running:

   ```sh
   new="docker compose --project-directory . --env-file prepared/.env -f prepared/docker-compose.yml"
   sh -c "$new config --format json" | jq -r '.volumes[].name'
   sh -c "$new pull"
   ```

   Continue only if this prints `trace-production_identity-data` and
   `trace-production_trace-data`.
5. Remove the gateway with the old file, because it holds port 8300. Then switch
   to the new files:

   ```sh
   docker compose rm -sf gateway
   cp prepared/docker-compose.yml prepared/.env .
   docker compose up -d --wait --wait-timeout 180
   ```

6. Run the checks in [Update](#update).

To go back, [restore the live site](#restore-the-live-site) from the backup and
put `identity.sql` and `gateway` back before starting it. Don't run the old image
against a migrated database.

## Move an existing workspace to accounts

Stop web and worker, back up `trace-data`, and keep the same Compose project
name. Remove `TRACE_TOKEN` and `TRACE_TOKEN_FILE`, then follow the Quick Start
through administrator bootstrap. Existing projects remain hidden until an
operator assigns each one:

```sh
docker compose exec web tracecad accounts adopt owner@example.org led-circuit
```

Repeat for each project. Check that the owner sees the original revision and a
member without access cannot see it. Adoption preserves the project directory
and history. Treat local CLI and stdio access to the volume as privileged.

## Firmware runs

Firmware Lab runs firmware in the `emulator` service, which is separate from
`web` and `worker`. It runs the patched QEMU for one firmware at a time. It has
no network, no Docker socket and no project data: it mounts only the
`firmware-runs` volume, which it shares with `worker`. The service exits after
each run on purpose, so every run gets a fresh container. The restart policy
starts it again, and `docker compose ps` shows short uptimes for `emulator`.

To see whether runs are available, read `available` in the response of
`GET /api/projects/{name}/firmware/capabilities`. It is `true` while the
firmware worker can reach the emulator.

Firmware build and register requests allow up to 22,416,048 bytes (about
22 MB). A reverse proxy in front of Trace may need a larger body limit.
Stored serial output can contain anything the firmware prints, including
credentials; protect the project store and its backups accordingly.

Without the emulator, a run is refused with "Firmware runs are not available on
this server." Everything else keeps working. A queued run that no worker takes
ends as an error after 24 hours.

If the worker is killed during a run, that run ends as an error and new runs pause
for about two and a half minutes: the worker first makes sure that nothing of the
interrupted run is left. A normal stop or restart does not cause this pause.

## View logs

Run `docker compose logs -f web worker` in the deployment directory. Each line
has a timestamp, level, logger name, `request_id` and message. Lines outside a
request show `request_id=-`. The request ID also appears on the uvicorn access
line for that request.

```text
%(asctime)s | %(levelname)-8s | %(name)s | request_id=%(request_id)s | %(message)s
```

Successful health checks and browser polling are hidden by default. Failed
requests always show. To show successful polling and debug messages, set
`TRACE_DEBUG=true` in `.env` and run `docker compose up -d` to apply it.
`TRACE_DEBUG` affects logging only. It accepts `1`, `true`, `yes` or `on`.

`docker compose logs --no-color` removes only Compose's own colors. Trace's ANSI
color codes remain in the output.

## Recover an administrator

Run `docker compose exec web tracecad accounts recover owner@example.org` in a
private terminal. Open the printed single-use reset link within 30 minutes.

## Enable email notifications

SMTP delivers password recovery emails and optional project-sharing
notifications. Ownership transfers automatically notify the new owner when
SMTP is configured.

Set `TRACE_SMTP_HOST` and `TRACE_SMTP_FROM` in the protected `.env`. Use a bare
sender address approved by the relay. Trace uses STARTTLS on port 587 by default;
for implicit TLS set `TRACE_SMTP_SECURITY=tls` (port 465). Set `TRACE_SMTP_PORT`
only to override the default. The relay certificate must match the host and chain
to a trusted authority. Set `TRACE_SMTP_DOMAIN` if the relay specifies an EHLO
domain; otherwise Trace uses the local host identity.

For authentication, set `TRACE_SMTP_USERNAME` and point
`TRACE_SMTP_PASSWORD_FILE` to a file outside the checkout containing only the
password. Make it readable by the web container's group (Linux: `root:10001`,
mode `0440`). For network authentication omit both settings. Trace negotiates
the method after TLS by default; set `TRACE_SMTP_AUTHENTICATION=plain` to
require PLAIN over the verified connection. Keep `TRACE_PUBLIC_URL` set to the
public HTTPS origin because Trace uses it in reset links.

Recreate web with `docker compose up -d --no-deps --force-recreate --wait web`.
Use **Forgot password?** with a test account and check delivery, the link hostname
and sign-in with the new password. The confirmation screen doesn't establish
delivery. Trace schedules up to three emails per address and 100 site-wide in 15
minutes; requests over a limit show the same confirmation. If web restarts during delivery, request a new link. Check web logs
for `Password recovery email delivery failed` if messages don't arrive.

## Connect part suppliers

Trace finds parts in KiCad's symbol libraries without any key. That lookup runs
offline, so it works on a fresh install. To add Digi-Key and Mouser results,
get keys and put them in the protected `.env`:

- Digi-Key: at https://developer.digikey.com, create an organization and a
  production app subscribed to Product Information V4. Copy the client ID and
  client secret into `TRACE_DIGIKEY_CLIENT_ID` and `TRACE_DIGIKEY_CLIENT_SECRET`;
  both are needed. Digi-Key's documentation disagrees on whether apps like this
  need an account ID. If lookups report DigiKey as `unavailable` or `rejected`
  although the keys are right, set `TRACE_DIGIKEY_ACCOUNT_ID` as well.
- Mouser: create a Search API key at https://www.mouser.com/api-hub/ and set
  `TRACE_MOUSER_API_KEY`.

Then run `docker compose up -d`. A supplier is used as soon as its keys are set.

When someone looks up a part, only the text they or their agent typed, plus the
key, goes over HTTPS from the `web` service to api.digikey.com or api.mouser.com.
The `worker` stays offline and never receives the keys. Every signed-in account
can use the lookup, but none can see the keys. Anyone with Docker access can
read them, the same as the database password.

With suppliers set, each account gets 10 lookups a minute and 100 a day, and
each supplier gets 900 requests a day. These counters live in memory, so a
restart resets them. A server that uses one shared token instead of accounts has
one shared allowance. Trace doesn't cache supplier results, but a part number or
link saved in a design stays there.

The package page has a button for one chip that has no statement yet. It is
shown to people who can change the project, and only for suppliers with keys.
The button sends the chip's part number from the design, not typed text. It
counts against the same limits as a lookup. Trace shows the supplier's text
with the supplier's name and does not save it. The person writes the reason. A
supplier's link can fill the datasheet field, and the design keeps that link
only when the person confirms the chips. See
[Chips without firmware](pcbway.md#chips-without-firmware).

The operator accepts each supplier's terms and is responsible for whether they
allow this use. Digi-Key's [API user agreement](https://developer.digikey.com/api-user-agreement)
limits use to public sites and internal purchasing tools and bars building a
database. Mouser's [API terms](https://www.mouser.com/en/apiterms) bar storing
its content.

To stop, remove the keys from `.env` and run `docker compose up -d` again.

The supplier connections were built from the published API descriptions and
haven't been checked with real keys. For how to use the lookup tool, see
[component-lookup.md](component-lookup.md).
