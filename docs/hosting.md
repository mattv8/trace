# Hosting Trace

Run one Compose stack for a site with invitations and optional GitHub access requests. Web handles the browser, API,
MCP and Lab; an offline worker shares `trace-data` with web. PostgreSQL stores
accounts and permissions in the private `identity-data` volume.

## Install

Follow the [Quick Start](../README.md#quick-start), and keep `.env` at mode
`0600`. Anyone with Docker access can inspect its database password. Changing
`POSTGRES_PASSWORD` later doesn't rotate the password in an existing database.

For remote access, put an HTTPS reverse proxy in front of
`TRACE_BIND_IP:PORT` and preserve the `Host` and `Authorization` headers.
Set `TRACE_PUBLIC_URL` to the exact HTTPS origin; its hostname determines the
allowed remote Host and its origin determines the allowed Origin. For accounts,
a missing or invalid URL fails startup; in local mode it falls back to
loopback-only access. Trace ignores forwarded client headers
(`proxy_headers=False`).
The default binding is `0.0.0.0:8300`: it exposes plaintext HTTP on all IPv4
interfaces. Set `TRACE_BIND_IP=127.0.0.1` when the proxy runs on the same host.
Otherwise other devices on that network can open Trace over unencrypted HTTP.
Sign in only through HTTPS and firewall the port
so only the proxy's address can reach it. Docker publishes ports past most host
firewalls such as ufw, so put that rule in the `DOCKER-USER` chain or on the
network.

## Enable GitHub sign-in

Bootstrap the first administrator with a password before enabling GitHub.
Register a [GitHub OAuth App](https://github.com/settings/developers) for
this instance. Set its homepage to `TRACE_PUBLIC_URL` and its authorization
callback to that origin plus `/api/auth/github/callback`, for example
`https://trace.example.com/api/auth/github/callback`. Omit callback query
strings from reverse proxy logs. Rate-limit `POST /api/auth/github/start`
per client at the HTTPS proxy, where the client address is known. Trace
ignores forwarded addresses and keeps only the newest 4,096 anonymous
attempts for up to ten minutes, separately from account linking.

Set `TRACE_GITHUB_CLIENT_ID` in `.env`. Put the client secret alone in a file
outside the checkout, readable by the web process, and set
`TRACE_GITHUB_CLIENT_SECRET_FILE` to its absolute host path. Compose mounts
it read-only in web. Run `docker compose up -d` and use a private window to
check that **Continue with GitHub** appears. Web needs outbound HTTPS to
`github.com` and `api.github.com`. Trace requests `user:email` and discards
the provider token after reading identity data. Agents use their own Git
credentials.

Follow [the account linking instructions](accounts.md#sign-in-with-github)
before using GitHub for an existing account. Before removing the configuration,
have GitHub-only members set passwords or issue them administrator reset links.

## Update

For the first upgrade from the old `identity-db` service, follow
[the transition](#upgrade-the-database-service) **before replacing either
file**. Do not start both layouts together.

For subsequent updates, [back up both volumes](#back-up-and-restore-both-volumes)
before changing the Compose file or `.env`: a pull can bring in an account
migration. Replace `docker-compose.yml` with the file from the newest release
and reapply other local customizations. The file follows `:latest`.
**If you restored a backup, first [remove its image setting](#select-the-backup-image-for-a-restore)**,
or the site silently stays on the restored image. Then run:

```sh
docker compose pull
docker compose up -d --wait --wait-timeout 180
```

Check `/api/health/ready` and confirm `/mcp` rejects anonymous requests. If web
doesn't become healthy, run `docker compose logs web`. Compose doesn't roll
back automatically. Going back to an older release means restoring the backup
made before the upgrade, with that release's image and Compose file.

Releases that upgrade the bundled ngspice solver (for example from 42 to 45.2)
keep existing stored Lab reports readable, while new runs record the new solver
version. Operator manufacturing approvals in `TRACE_SIM_APPROVALS` match an
exact `solver_version`, so submissions stay blocked until the operator reviews
runs from the new solver and updates the approval record. The image's 45.2 carries
three speed patches of Trace and still reports `45.2`, so the version in an approval
is `45.2` as well. The version alone does not show which build of 45.2 solved a run.

Identity migration `004_github.sql` adds GitHub identities, sign-in attempts
and access requests, and allows a linked account to have no password.
Once applied, older Trace images refuse to start against that database because
they strictly validate migration versions and checksums. To roll back, restore
the backup made before the upgrade with its matching image and Compose file.

### Upgrade to a release with firmware runs

Firmware runs need the `emulator` service, which an image update alone does not
add. Replace `docker-compose.yml` with the file from the release you install,
keep `.env`, then pull and start as above. Use the matching release image.
An older image has no emulator service, so `docker compose up -d --wait` fails
with the new file. The old file with the new image keeps working; firmware runs
are refused until you replace it.

Package checks also change: packages made before this version must be made
again, and an ordinary IC needs a classification before a package is accepted.
See [declaring MCUs](firmware-lab.md#declare-and-inspect-mcus) and
[exceptions and manufacturing](firmware-lab.md#exceptions-and-manufacturing).

### Verify a release

To verify a release, download `release.json` and `release.sigstore.json` from
that release and get `verify.py` from the same tag at
`https://raw.githubusercontent.com/mattv8/trace/<tag>/docker/scripts/verify.py`.
With Cosign 3 and the independently checked release commit, run:

```sh
python3 verify.py release.json release.sigstore.json "$EXPECTED_SHA"
```

Compare the digest reference it prints with the pulled image's `RepoDigests`:

```sh
docker image inspect --format '{{json .RepoDigests}}' hub.docker.visnovsky.us/library/trace:latest
```

They match only when the verified release is the one `latest` points to.
Releases up to v0.9.0 were published to GHCR with an older layout; the first
Harbor release is newer than v0.9.0. Don't run an older image after migration
without restoring its matching backup.

### Upgrade the database service

This Compose release renames `identity-db` to `db` while retaining the
`identity-data` volume. It also replaces `TRACE_PORT` with `PORT`, removes
`TRACE_HOST`, `TRACE_DEBUG` and `TRACE_IMAGE`, and defaults the bind address to
all IPv4 interfaces. Preserve an explicit bind address and port in the new
`.env` (`PORT` replaces `TRACE_PORT`). If the old `TRACE_BIND_IP` was unset,
set `TRACE_BIND_IP=127.0.0.1` to preserve its previous loopback default. Set
`TRACE_PUBLIC_URL` to the exact public origin and choose `LOG_LEVEL` if needed.
Keep the project name, database
password, SMTP settings and other local settings. Update any cron or automation
that names the old service or variables.

1. Prepare the matching new Compose file and `.env` separately from the live
   files, and obtain the release image. Carry over other local customizations,
   but not an image pin. Confirm the resolved project and
   volume names match the existing deployment. Keep the prepared files separate
   until after the old stack is down.
2. Stop all writers and take a final backup of both volumes, the old Compose
   file and private `.env` using the **old** file and its `identity-db` service.
   Record its exact image digest and verify the backup. Do not restart writers
   after the backup; keep them stopped through the switch.
3. Use the **old** Compose file to run `docker compose
   down` without `-v`. Confirm no container uses the database volume before
   starting `db`; never run two PostgreSQL containers on the same volume.
4. Switch to the prepared files, start `db`, then start the full stack and run
   the checks in [Update](#update). Keep the old files, exact image and backup
   together. If rollback requires an older database schema, restore the backup
   rather than starting the old image against migrated data.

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
docker compose exec -T db pg_dump -U trace -Fc trace > "$backup/identity.dump" &&
docker compose run --rm -T --no-deps web tar -C /data -cf - . > "$backup/projects.tar" &&
echo "Backup complete: $backup"
```

Continue only if it prints `Backup complete`, then copy the new directory to a
protected location. Recording the digest requires an image pulled from a registry.
Web and worker remain stopped. For an ordinary backup, resume them with
`docker compose start web worker`; `start` does not apply a pending update.
For an upgrade, leave writers stopped through the switch. For an
older Compose file, use its database service name (`identity-db`) for the dump
and keep its `TRACE_IMAGE` setting, if it has one.

### Select the backup image for a restore

Before any `docker compose up` or `docker compose run`, set the backup's exact
image. If `grep TRACE_IMAGE docker-compose.yml` finds a match in the restored
file, set `TRACE_IMAGE` in the restored `.env` to the reference in
`$backup/image-digest.txt` and skip the override below.

Otherwise use a `compose.override.yml` beside the restored `docker-compose.yml`;
Compose loads it automatically. If that file already exists, don't run this
command: set `image` for the three services in it instead, replacing any
existing `image` lines. With `backup` set to the backup directory, run:

```sh
image=$(cat "$backup/image-digest.txt") &&
cat > compose.override.yml <<EOF
services:
  web:
    image: $image
  worker:
    image: $image
  emulator:
    image: $image
EOF
```

**Before returning to the latest release, undo this**, or the site silently stays
on the restored image. Delete the override only if you created it for the
restore; if it holds other settings, remove just the three `image` lines. If you
set `TRACE_IMAGE`, remove it from `.env`. Then follow [Update](#update).

### Rehearse a restore

Use a separate protected directory with a copy of the backup files, including
its `docker-compose.yml`, which matches `image-digest.txt`. Don't use the current
file for a rehearsal. Edit the copied `.env` so the rehearsal cannot touch the
live site or send email:

- Remove `COMPOSE_PROJECT_NAME` and every `TRACE_SMTP_` setting.
- For the current layout, set `PORT` to an unused port.
- For an older layout, set `TRACE_PORT` to an unused port and set
  `TRACE_HOST=localhost`. Use the old database service name `identity-db` instead
  of `db` in the commands below.
- For either layout, set `TRACE_BIND_IP=127.0.0.1` and
  `TRACE_PUBLIC_URL=http://localhost:<port>`, using the selected port.

Set `backup=.` and [select the backup image](#select-the-backup-image-for-a-restore)
before starting anything. Inspect `docker compose -p rehearsal config` and
verify the rendered published port binds to `127.0.0.1` and the rendered
`TRACE_PUBLIC_URL` matches the selected localhost port. Stop if either is
incorrect.

Keep `-p rehearsal` on every command:

```sh
docker compose -p rehearsal up -d --wait db
docker compose -p rehearsal exec -T db pg_restore -U trace -d trace --exit-on-error --no-owner < identity.dump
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

[Select the backup image](#select-the-backup-image-for-a-restore) before any
`up` or `run`. The printed volumes are `trace-data` and `identity-data`, which
hold the data the backup restores, and `firmware-runs`, the emulator's shared
folder. `firmware-runs` holds nothing to keep. Remove `trace-data` and
`identity-data` with `docker volume rm` (with the project prefix Compose prints),
then load the backup:

```sh
docker compose up -d --wait db &&
docker compose exec -T db pg_restore -U trace -d trace --exit-on-error --no-owner < "$backup/identity.dump" &&
docker compose run --rm -T --no-deps web tar -C /data -xf - < "$backup/projects.tar" &&
docker compose up -d --wait
```

For an older backup, substitute its database service name in these commands.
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
   a copy of `.env`. In that copy set `PORT=8300` and remove `TRACE_IMAGE`,
   `TRACE_RELEASE`, `TRACE_EDGE_IP`, `TRACE_HOST`, `TRACE_DEBUG` and `TRACE_PORT`.
   Set `TRACE_PUBLIC_URL` and preserve the explicit `TRACE_BIND_IP`. If it was
   unset, set `TRACE_BIND_IP=127.0.0.1` to preserve the old default. Keep the
   other values, and carry over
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
5. Stop writers and take a final verified backup. Keep writers stopped through
   the switch. With the old file, stop and
   remove its containers without removing volumes, then confirm no container
   uses the database volume. Switch to the new files:

   ```sh
   docker compose down
   cp prepared/docker-compose.yml prepared/.env .
   docker compose up -d --wait db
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
credentials; protect the project store and its backups accordingly. Live
serial output is stored in the project folder in the same way.

A powered-on device is a live session on the same `emulator` service, which
runs one firmware at a time. While a device is on, other runs wait for up to a
minute. The live view asks for updates with requests that wait up to 10
seconds, so a reverse proxy must allow longer than that. The usual 60-second
read timeout (nginx's default) is enough.

Simulation results are stored in the project folder, in `lab-results`, up to
64 MiB per project. If they need more, or are more than 50, the oldest go first, those of
simulations of more than a minute last. They are not part of the firmware budget. The backups in
[Back up both volumes](#back-up-and-restore-both-volumes) archive the whole
store, so they include the live serial output and the simulation results.

Project notes are stored in the project folder, in `notes`: up to 500 notes per
project, each of at most 8,000 characters. The backups include them.

Without the emulator, a run is refused with "Firmware runs are not available on
this server." Everything else keeps working. A queued run that no worker takes
ends as an error after 24 hours.

If the worker is killed during a run, that run ends as an error and new runs pause
for about two and a half minutes: the worker first makes sure that nothing of the
interrupted run is left. A normal stop or restart does not cause this pause.

## Long simulations

How long a simulation or field calculation may take is a
[setting of each project](simulation.md#long-simulations), 10 minutes by default, without
an upper bound. What this means for the server:

- **Side by side:** `web` runs as many simulations at once as its processors and memory
  allow, two with the supplied limits. The others wait. Long ones take turns.
- **Memory:** the samples of one simulation may use half of the memory of `web`. A run that
  needs more ends with a message. With a higher `mem_limit` longer recordings fit.
- **Disk:** a long simulation writes its samples to the project folder, in `lab-runs`, and
  ends if less than 1 GiB stays free and its own files take more than 64 MiB. The files go
  when it ends, except a report that could not be stored as a result: it stays for 24 hours.
  The currents for its fields move to `lab-fields`. A backup that is made meanwhile contains them and can be large.
- **Updates:** a restart or update of `web` ends its running simulations. They are shown as
  interrupted and have to be started again. Open the list of runs, or wait, before you update.
- **Reverse proxy:** a request for a simulation waits up to 25 seconds for its end, or a little longer
  while the database is busy, so the usual timeouts are enough.
- **Going back:** Trace 0.40.0 and older open a project with a testbench of more than
  100,000 samples or 5,000,000 steps, but can neither simulate nor change it until the
  bench is removed.

## Field calculations

After a Lab run, `worker` calculates the currents and fields on the board, one
calculation at a time for the whole site. A long one holds up those of other
projects; the page says how many go first. Owners and editors of its project can stop it.

- **Time:** the limit of the project holds for each calculation. At the limit a
  calculation keeps the best result it has.
- **Memory:** a calculation uses what the worker's `mem_limit` leaves beside KiCad:
  up to 1400 MiB (about 1.4 GiB) with the supplied 2 GB, and more with a higher
  limit. One that needs more ends with a message, and the worker keeps running.
  Keep at least 2 GB in `docker-compose.yml`.
- **Order:** no calculation starts while a check, preview or manufacturing job
  waits or runs. If such a job arrives during a calculation, it starts at once
  and the calculation continues at the lowest CPU priority. Only while KiCad
  fills the board's zones for a calculation, the calculation stops and starts
  again after the job, because two such KiCads need more than 2 GB.
- **Storage:** field data, pad currents, filled boards and impedance values are
  stored in the project folder, in `lab-fields`, up to 128 MiB per project. The
  currents that a simulation leaves for its fields have another 256 MiB, or more
  if a single one is larger.
  Trace removes the oldest first; a person can start a removed calculation
  again. The [backups](#back-up-and-restore-both-volumes) include this folder.

## View logs

Run `docker compose logs -f web worker` in the deployment directory. Each line
has a timestamp, level, logger name, `request_id` and message. Lines outside a
request show `request_id=-`. The request ID also appears on the uvicorn access
line for that request.

```text
%(asctime)s | %(levelname)-8s | %(name)s | request_id=%(request_id)s | %(message)s
```

Successful health checks and browser polling are hidden by default. Failed
requests show at their configured level. To show successful polling and debug
messages, set `LOG_LEVEL=DEBUG` in `.env` and run `docker compose up -d`.
The default is `INFO`; supported levels are `DEBUG`, `INFO`, `WARNING`, `ERROR`
and `CRITICAL`, case-insensitively. Invalid values fall back to `INFO`.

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

- Digi-Key: at https://developer.digikey.com, create an organization and in it a
  production app. Enter `https://localhost` as the OAuth callback, which Trace
  doesn't use, and select only ProductInformation V4. Copy the client ID and
  client secret into `TRACE_DIGIKEY_CLIENT_ID` and `TRACE_DIGIKEY_CLIENT_SECRET`;
  both are needed. This works without an account ID. If lookups still report
  DigiKey as `unavailable` or `rejected`, set `TRACE_DIGIKEY_ACCOUNT_ID` as well.
- Mouser: sign up for the Search API at https://www.mouser.com/api-search/. The
  form asks what your application does. Set the key you get as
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

For how to use the lookup tool, see [component-lookup.md](component-lookup.md).
