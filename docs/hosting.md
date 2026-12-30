# Hosting Trace

Run one Compose stack for a site with invitations and optional GitHub access requests. Web handles the browser, API,
MCP and Lab; offline workers share `trace-data` with web. PostgreSQL stores
accounts and permissions in the private `identity-data` volume.

## Install

Follow the [installation guide](content/hosting.md), and keep `.env` at mode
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

If `grep TRACE_EMULATORS docker-compose.yml` prints nothing, your file is older than
the setting for the number of emulators. The first time you replace such a file, follow
[its own steps](#upgrade-a-compose-file-without-trace_emulators), because old emulator
containers have to go.

For subsequent updates, [back up both volumes](#back-up-and-restore-both-volumes)
before changing the Compose file or `.env`: a pull can bring in an account
migration. Replace `docker-compose.yml` with the file from the newest release
and reapply other local customizations. The file follows `:latest`.

An older Compose file without the two new workers still runs the combined roles
after an image-only update. Replace the file to separate them. Once you use
the separate workers, **do not switch back to combined commands on the same
store**: the combined server cannot pick up queued simulations or settle pending
usage records. To go back, restore both volumes and the matching Compose file
and image from the pre-upgrade backup.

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

A readiness 503 does not say which check failed. Independently check that the
web process can list the project store and that its `/data` mount has space and
the permissions needed for writing. Check the identity database connection and
schema separately when accounts are enabled. These read-only checks can narrow
the cause, but permissions and free space alone do not prove that a write will
succeed: readiness also writes and flushes a temporary file.

Releases that upgrade the bundled ngspice solver (for example from 42 to 45.2)
keep existing stored Lab reports readable, while new runs record the new solver
version. Operator manufacturing approvals in `TRACE_SIM_APPROVALS` match an
exact `solver_version`, so submissions stay blocked until the operator reviews
runs from the new solver and updates the approval record. The image's 45.2 carries
three speed patches of Trace and still reports `45.2`, so the version in an approval
is `45.2` as well. The version alone does not show which build of 45.2 solved a run.
Upgrade `web` and `worker` together before you add `characterized` to an approval:
a release that does not know this key refuses the whole file.

Identity migration `004_github.sql` adds GitHub identities, sign-in attempts
and access requests, and allows a linked account to have no password.
Once applied, older Trace images refuse to start against that database because
they strictly validate migration versions and checksums. To roll back, restore
the backup made before the upgrade with its matching image and Compose file.

### Upgrade to a release without API tokens

Clients using an API token stop working after this upgrade and must sign in
again. Before upgrading, find tokens used in the last 30 days with:

```sh
docker compose exec -T db psql -U trace -d trace -c "
  SELECT u.email, t.name, to_timestamp(t.last_used_at) AS last_used
  FROM api_tokens t JOIN users u ON u.id = t.user_id
  WHERE t.revoked_at IS NULL AND t.last_used_at > extract(epoch FROM now()) - 30 * 86400
  ORDER BY t.last_used_at DESC"
```

There is no database migration for this change. An older release accepts
unexpired tokens again, so revoke them under **Account** there if you go back.

<a id="upgrade-to-a-release-with-firmware-runs"></a>

### Upgrade a Compose file without `TRACE_EMULATORS`

**These steps are for files from v0.25.0 on.** From an older release, follow another section
first, which ends with the new file:

- v0.9.0 or older: [the upgrade from the gateway layout](#upgrade-from-the-gateway-layout).
- v0.10.0 to v0.24.0: [the database transition](#upgrade-the-database-service). You have this
  layout if the following command prints a line:

  ```sh
  grep '^  identity-db:' docker-compose.yml
  ```

If you only replaced the file there and kept `.env`, Trace would ignore your `TRACE_PORT`
and listen on port 8300 of all network interfaces.

An older file keeps working with a new image, so you can replace it when it suits you.
Until then, `TRACE_EMULATORS` in `.env` has no effect:

| Your file | With a new image |
|---|---|
| Has `emulator` to `emulator-7` (from v0.44.0 on) | Seven emulators, as before |
| Has a single `emulator` (v0.19.0 to v0.43.0) | One emulator, so [everything waits for a long run](#what-works-at-the-same-time), and a run ends at 16 MiB of output |
| Has no `emulator` (before v0.19.0) | Firmware runs are refused |

The steps, for files from v0.25.0 on:

1. Wait until no firmware run works, because the upgrade ends it. Then
   [back up both volumes](#back-up-and-restore-both-volumes). This stops all writers
   in the installed file, and keeps the old file and the name of the old image.
2. Replace `docker-compose.yml` with the file of the release that you install, from
   `https://raw.githubusercontent.com/mattv8/trace/<tag>/docker-compose.yml`. Keep `.env`
   and the name of the directory, and carry over your own changes to the file. If `.env`
   already has `TRACE_EMULATORS`, the number takes effect now.
3. If you have a `compose.override.yml`, copy it into the backup directory. Then delete the
   whole entries `emulator-2` to `emulator-7` in it, or Compose keeps these services. If you
   once restored a backup, also
   [undo its image setting](#select-the-backup-image-for-a-restore), or everything stays on
   the old image. Check the result:

   ```sh
   docker compose config --images
   ```

   It has to print only `postgres:16` and `hub.docker.visnovsky.us/library/trace:latest`,
   apart from images that you chose yourself. A line can appear more than once.
4. Pull and start:

   ```sh
   docker compose pull
   docker compose up -d --remove-orphans
   ```

   `--remove-orphans` removes `emulator-2` to `emulator-7`, which would otherwise go on
   running with the old image. It also removes any other container of this Compose project
   that is not in your Compose files.
5. After a short while, check that `docker compose ps` lists the `emulator` containers as
   healthy: seven, or the number in `TRACE_EMULATORS`. Then run the checks in
   [Update](#update).

Projects, accounts and results stay, and runs that wait start afterwards. The old volumes
`firmware-runs`, `firmware-runs-2` and so on hold nothing and can stay.

**In Dockge**, do step 1 and the changes to `compose.override.yml` in step 3 in a terminal
in the directory of the stack. Then select **Edit**,
replace the Compose file, leave `.env` and the name of the stack as they are, and select
**Save**. Select **Update** to pull the image, then **Edit** and **Deploy**. Dockge adds
`--remove-orphans` by itself. The second **Edit** is needed because **Update** only pulls
while the writers are stopped.

**To go back**, [restore the backup](#restore-the-live-site) with its image and Compose
file. The image and the file have to be of the same release: with the new file, an image
from before `TRACE_EMULATORS` gets no healthy emulator and refuses firmware runs.

Reload pages that were open during the upgrade. An old page can miss the last part of
what a powered-on device printed, although the record has it.

If your old file had no `emulator`, packages made before the upgrade must be made again.
Firmware runs are optional for a PCB package: ordinary ICs without a statement and
microcontrollers without firmware don't block it, but an unresolved failed run does.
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
resulting files together in a protected backup location. If your installed file
has only the original `worker`, omit `sim-worker firmware-worker` from `stop`
and `start`:

```sh
umask 077
backup="backup-$(date +%Y%m%d-%H%M%S)"
mkdir "$backup" &&
docker compose stop web worker sim-worker firmware-worker &&
docker inspect "$(docker compose ps -aq web)" --format '{{.Image}}' > "$backup/image-id.txt" &&
docker image inspect "$(cat "$backup/image-id.txt")" --format '{{index .RepoDigests 0}}' > "$backup/image-digest.txt" &&
cp .env docker-compose.yml "$backup/" &&
docker compose exec -T db pg_dump -U trace -Fc trace > "$backup/identity.dump" &&
docker compose run --rm -T --no-deps web tar -C /data -cf - . > "$backup/projects.tar" &&
echo "Backup complete: $backup"
```

Continue only if it prints `Backup complete`, then copy the new directory to a
protected location. Recording the digest requires an image pulled from a registry.
Web and all three workers remain stopped. For an ordinary backup, resume them with
`docker compose start web worker sim-worker firmware-worker`; `start` does not apply a pending update.
For an upgrade, leave writers stopped through the switch. For an
older Compose file, stop and start only the writer services named in that file,
use its database service name (`identity-db`) for the dump if applicable,
and keep its `TRACE_IMAGE` setting, if it has one.

### Select the backup image for a restore

Before any `docker compose up` or `docker compose run`, set the backup's exact
image. If `grep TRACE_IMAGE docker-compose.yml` finds a match in the restored
file, set `TRACE_IMAGE` in the restored `.env` to the reference in
`$backup/image-digest.txt` and skip the override below.

Otherwise use a `compose.override.yml` beside the restored `docker-compose.yml`;
Compose loads it automatically. If that file already exists, don't run this
command: set `image` for every service but the database in it instead, replacing any
existing `image` lines. With `backup` set to the backup directory, run:

```sh
image=$(cat "$backup/image-digest.txt") &&
services=$(docker compose config --services | grep -vxE 'db|identity-db') &&
{
  echo "services:"
  echo "$services" | while read -r service; do
    printf '  %s:\n    image: %s\n' "$service" "$image"
  done
} > compose.override.yml
```

It names every image service in the restored file, including all worker roles and emulators.

**Before returning to the latest release, undo this**, or the site silently stays
on the restored image. Delete the override only if you created it for the
restore; if it holds other settings, remove just the `image` lines, and entries that are
then empty. If you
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
incorrect. Start with fresh rehearsal volumes, including when you retry after a
failed step. Data from an earlier attempt can mask a missing backup record.

Keep `-p rehearsal` on every command:

```sh
docker compose -p rehearsal up -d --wait db &&
docker compose -p rehearsal exec -T db pg_restore -U trace -d trace --exit-on-error --no-owner < identity.dump &&
docker compose -p rehearsal run --rm -T --no-deps web tar -C /data -xf - < projects.tar &&
docker compose -p rehearsal up -d --wait
```

Check sign-in, membership, the current revision, an artifact and your system
notes with an earlier version, then delete the rehearsal and its volumes with
`docker compose -p rehearsal down -v`. The emulators have no data of their own; a
firmware run in the rehearsal is optional.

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
hold the data the backup restores, and what `firmware-worker` (formerly `worker`) shares with the emulators:
`emulators`, or `firmware-runs`, `firmware-runs-2` and so on in an older file. These hold
nothing to keep. Remove `trace-data` and
`identity-data` with `docker volume rm` (with the project prefix Compose prints),
then load the backup:

```sh
docker compose up -d --wait db &&
docker compose exec -T db pg_restore -U trace -d trace --exit-on-error --no-owner < "$backup/identity.dump" &&
docker compose run --rm -T --no-deps web tar -C /data -xf - < "$backup/projects.tar" &&
docker compose up -d --wait
```

For an older backup, substitute its database service name in these commands.
If a step fails, web and the workers stay stopped. Remove both volumes again and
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

Accounts start without system notes. If the workspace has some, copy their text
from **System notes…** before you stop `web`, and paste it there after you have signed
in. The old text stays in `system-notes/workspace` and accounts don't read it.

Stop web and all workers in the installed file, back up `trace-data`, and keep the same Compose project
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

Firmware Lab runs firmware in the `emulator` containers, which are separate from
`web` and the workers. Each one runs the patched QEMU for one firmware at a time, so as
many runs work side by side as there are emulators: seven, unless you
[change the number](#add-emulators).

An emulator has no network, no Docker socket and no project data. The files of a run stay
in the memory of its own container, where other emulators can't reach them. All emulators
share the small volume `emulators` with `firmware-worker`. It holds only the sockets for talking to
that worker, and the emulators can't change it. The container ends after each run on purpose,
and the restart policy starts it again with empty temporary storage, so nothing of one run
is left for the next. That is why `docker compose ps` shows short uptimes for the emulators.

To see whether runs are available, read `available` in the response of
`GET /api/projects/{name}/firmware/capabilities` in a signed-in browser, or
call `firmware_capabilities`. It is `true` while the firmware worker can reach
at least one emulator. `places` in `GET /api/projects/{name}/lab/runs` is the
number of emulators that the worker serves.

How long a run may work is the [time limit of the project](firmware-lab.md#time-limit-progress-and-stop),
10 minutes by default, without an upper bound. So a run can take hours, and the
number of emulators decides what has to wait for it.

### What works at the same time

Trace shares out the emulators by their number:

| Emulators | For long runs and live views | For short runs | For qualification runs and impedance |
|---|---|---|---|
| 1 | one for everything, one after the other | | |
| 2 | the first | the same one | the second, in turn |
| 3 to 5 | all but two | one | one, in turn |
| 6 and more | all but three | one | one each |

A short run is a recording or an experiment of at most 10 seconds of chip time. A live
view is a device that is on. Impedance is the calculation for the nets of a board, which
also runs in an emulator service.

This is what starts at once beside long runs, also when those belong to other members.
"At once" means a few seconds, or up to 12 more if the emulator has just ended a very
short run.

| Emulators | Long runs at the same time, and of one member | A short run | A live view | Impedance | A qualification run |
|---|---|---|---|---|---|
| 7 | 3, and 2 | yes | yes, also beside two long runs of one's own | yes, from 11 processor cores on | yes, from 11 processor cores on |
| 6 | 2, and 1 | yes | yes, also beside a long run of one's own | yes, from 10 processor cores on | yes, from 10 processor cores on |
| 5 | 2, and 1 | yes | yes, also beside a long run of one's own | after a qualification run | after an impedance calculation |
| 4 | 1 | yes | yes, for a member without a long run | after a qualification run | after an impedance calculation |
| 3 | 1 | yes | **when the long run ends** | after a qualification run | after an impedance calculation |
| 2 | 1 | **when the long run ends** | **when the long run ends** | after a qualification run | after an impedance calculation |
| 1 | 1 | **when the long run ends** | **when the long run ends** | **when the long run ends** | **when the long run ends** |

Each further emulator allows one more long run. From four emulators on, long runs always
leave one emulator for a live view, and one member never holds all those for long runs and
live views. A second short run waits for the first. From five emulators on it may use a free
one for long runs, if nobody waits for that and its member could still have a live view
beside it. An impedance calculation gives up after 5 minutes of waiting and says
so, which happens only with a single emulator or if its emulator does not run.

**Processors.** Long runs share the processors that the rest leaves free, and take turns
if there are too few. A run that gives way is paused and keeps its emulator. Short runs,
live views and impedance do not wait for a processor, except beside a qualification run:

- A qualification run has a fixed limit of 2 minutes, so Trace keeps the machine free for it.
  While it works, all long runs pause, on any machine, and their time limit stands still. It
  begins once they stand still, and lasts 130 seconds at most.
- On a machine with N physical processor cores, at most N - 5 live views, short runs and
  impedance calculations work beside it, and none with five cores or fewer. Short runs above
  that number pause meanwhile.
- A live view cannot pause. The qualification run waits while more of them are on than may
  work beside it, and a new live view may have to wait for its end.
- With fewer cores than the table names, a qualification run and an impedance calculation
  take turns, so one waits for the other. Each emulator above seven needs one core more.
- Trace cannot keep other programs on the machine from working. If they slow a qualification
  run down so much that it needs more than its 2 minutes, it ends with an error that gives
  its time and this limit.

**What can wait for hours:**

- A long run, while as many long runs as the table allows are working. Trace does not end
  one to make room.
- A live view, when other live views and long runs hold all the emulators for them.
- A short run, when the run before it has little chip time but computes for very long. The
  time limit of its project ends that at the latest.
- A qualification run, on a small machine, while too many live views are on.

The list of runs says what a run waits for, and owners and editors of its project can stop
any run.

<a id="add-emulators"></a>

### Change the number of emulators

The number is one line in `.env`. If `grep TRACE_EMULATORS docker-compose.yml` prints
nothing, [replace your older Compose file](#upgrade-a-compose-file-without-trace_emulators)
first.

1. Wait until no firmware run works; the Lab tab of each project lists its open runs. The
   change replaces `firmware-worker`, which ends every run that works. Most are shown as
   interrupted. If its emulator stops first, a run ends with "The emulator stopped with an
   error. Start it again to retry." Either way it keeps what it recorded, but can't be
   continued. Runs that wait start afterwards, and `web` stays up.
2. Set the number in `.env`, for example:

   ```sh
   TRACE_EMULATORS=5
   ```

3. Apply it (in Dockge, edit `.env` there and select **Deploy**):

   ```sh
   docker compose up -d
   ```

After a short while, `docker compose ps` lists that many `emulator` containers as healthy,
and `places` in `GET /api/projects/{name}/lab/runs` shows the number. Use a whole number from
0 to 16:

| `TRACE_EMULATORS` | What you get |
|---|---|
| Missing or empty | 7 emulators |
| 1 to 16 | That many |
| 0 | None. Firmware runs and impedance are off, everything else works |
| More than 16 | Compose starts that many containers, but Trace uses 16. The others wait without work and are unhealthy, so `docker compose up --wait` fails |
| Not a whole number, such as `abc` or `2.5` | An error from Compose, which changes nothing. Until you correct the line, the other `docker compose` commands in this guide fail with it too, also `logs` and `down` |

Each emulator **above** seven lets one more long run work, as far as the processors allow.
With **fewer** than seven, more has to wait: the [table above](#what-works-at-the-same-time)
says what starts at once with each number.

An idle emulator needs 11 to 16 MiB of memory, and seven idle ones together about 1% of a
processor core. One that works may use 512 MiB and two processors, so seven busy ones can
take 3.5 GiB. A run that needs more memory ends alone; the others go on.

### ARM computers

The published image is built for linux/amd64, and an ARM computer has to emulate it. The
current Compose file runs no firmware and calculates no impedance there: the emulators need
a Linux function (seccomp) to stay apart from each other, and it is missing under this
emulation. You notice it by two signs:

- Trace says "Firmware runs are not available on this server."
- `docker compose logs emulator` gives the reason, once for each emulator. The `emulator`
  containers wait without work and count as healthy, so `docker compose up --wait` succeeds.

Everything else works. A waiting emulator needs about 44 MiB of memory under emulation,
so seven need about 300 MiB. `TRACE_EMULATORS=0` in `.env` [saves them](#add-emulators).

With an older image or a Linux kernel before 6.1, `docker compose ps` shows the `emulator`
containers as `Restarting` instead, and `docker compose up --wait` fails.

To run firmware on such a computer, **build Trace there**. In a checkout of the release's
tag, run:

```sh
docker build -f docker/Dockerfile -t trace:local .
```

Then put this into `compose.override.yml` beside your `docker-compose.yml`, and run
`docker compose up -d`:

```yaml
services:
  web:
    image: trace:local
  worker:
    image: trace:local
  sim-worker:
    image: trace:local
  firmware-worker:
    image: trace:local
  emulator:
    image: trace:local
```

For an older Compose file, name only the services present in that file, including
each separately named emulator. For an update, build the image of the new release
in the same way instead of pulling.

An older Compose file is no way around building: with that of v0.44.0 the emulators do start
under emulation, but most runs ended with "The emulator stopped with an error" in a test.

### Storage, proxies and restarts

Firmware build and register requests allow up to 22,416,048 bytes (about
22 MB). A reverse proxy in front of Trace may need a larger body limit.
Direct binary firmware uploads, started with `firmware_upload_prepare`, carry up
to about 16.1 MiB. The reverse proxy must preserve the `X-Trace-Upload-Token`
header and must not log that header. Restarting `web` invalidates unused upload
links; call `firmware_upload_prepare` again afterwards. Direct firmware upload
links live in memory in a single `web` process, and startup sweeps the shared
`.firmware-uploads` staging folder, so running multiple `web` processes against
one store is not supported.
Stored serial output can contain anything the firmware prints, including
credentials; protect the project store and its backups accordingly. Live
serial output is stored in the project folder in the same way.

The records of long runs count towards the 512 MiB of [firmware storage](firmware-lab.md#hosted-limits)
of the project's owner, and a run ends when these are full. Once its emulator has written more than 5 MiB, a run also ends
when less than 1 GiB is free on the disk. Its record stays in both cases.

The live view of a powered-on device asks for updates with requests that wait up to 10
seconds, so a reverse proxy must allow longer than that. The usual 60-second
read timeout (nginx's default) is enough.

Simulation results are stored in the project folder, in `lab-results`. Per
project, ordinary reports have a budget of 128 reports and 256 MiB compressed;
bulk campaign reports have a separate budget of 512 reports and 512 MiB
compressed. Each report is limited to 8 MiB before compression. Eviction stays within its class,
with the oldest first and those of simulations of more than a minute last.
These budgets are separate from firmware and field storage. The backups in
[Back up both volumes](#back-up-and-restore-both-volumes) archive the whole
store, so they include the live serial output and the simulation results.
The first write updates the Lab results database. Restore the pre-upgrade
backup before running an older writer against that store.

Project notes are stored in the project folder, in `notes`: up to 500 notes per
project, each of at most 8,000 characters. The backups include them.

System notes are kept outside the projects, in `system-notes`: one text per
account, or one for the whole store without accounts, of at most 32,000
characters, with its last 50 versions. The backups include them.

Without an emulator, a run is refused with "Firmware runs are not available on
this server." Everything else keeps working. A run that waits ends as an error once no
worker has seen it for 24 hours.

A restart of `web` ends no firmware run. A restart or update of `firmware-worker` ends those that
work. They are shown as interrupted or, if an update stops their emulator first, with "The
emulator stopped with an error. Start it again to retry." Both keep what they recorded, and
runs that wait start afterwards. Look at the open runs, or wait, before you update.

If the worker is killed during a run, the next one does not use the emulator of that
run for about two and a half minutes: it first makes sure that nothing of the interrupted run is
left. The other emulators go on at once. With a single one, new runs wait that long. A normal
stop or restart does not cause this pause.

## Long simulations

How long a simulation, a field calculation or a [firmware run](#firmware-runs) may take is a
[setting of each project](simulation.md#long-simulations), 10 minutes by default, without
an upper bound. In the current Compose file, `sim-worker` runs hosted simulations;
`worker` handles CAD and fields, and `firmware-worker` handles firmware. Each worker
has its own limit of 2 CPUs, 2 GB memory and 256 processes. Older Compose files
retain their combined worker behavior: install the Compose file matching the release.
What this means for hosted simulations:

- **Side by side:** `sim-worker` runs as many simulations at once as its processors and memory
  allow, two with the supplied limits. The others wait. Long ones take turns.
- **Memory:** the samples of one simulation may use half of the memory of `sim-worker`. A run that
  needs more ends with a message. With a higher `mem_limit` longer recordings fit.
- **Disk:** a long simulation writes its samples to the project folder, in `lab-runs`, and
  ends if less than 1 GiB stays free and its own files take more than 64 MiB. The files go
  when it ends, except a report that could not be stored as a result: it stays for 24 hours.
  The currents for its fields move to `lab-fields`. A backup that is made meanwhile contains them and can be large.
- **Updates:** restarting `web` does not end running simulations. Restarting `sim-worker`
  interrupts active simulations; start them again. Accepted simulations that have not
  started survive a worker restart; abandoned queued work expires after 24 hours.
  Up to 20 simulations per project can wait for their first turn. If the worker is unavailable, new submissions fail
  temporarily.
- **Bulk batches:** restarting `web` ends the batch coordinator, so it admits no
  new cases until explicit resume. Cases already accepted by `sim-worker` can
  survive the web restart. The worker restart rules above still apply to those cases.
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

Run `docker compose logs -f web worker sim-worker firmware-worker` in the deployment directory (omit roles absent from an older file). Each line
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

PCB packages don't need supplier keys. **Checks → Release package** lists what
blocks a package, and **Files** has **Build manufacturing package** once nothing known
blocks it. Neither page looks up chips. A chip without a statement doesn't
block the package, but someone can ask their agent to look it up with
`component_lookup` and to save a statement after they confirm it. See
[Chips without firmware](manufacturing.md#chips-without-firmware).

The operator accepts each supplier's terms and is responsible for whether they
allow this use. Digi-Key's [API user agreement](https://developer.digikey.com/api-user-agreement)
limits use to public sites and internal purchasing tools and bars building a
database. Mouser's [API terms](https://www.mouser.com/en/apiterms) bar storing
its content.

To stop, remove the keys from `.env` and run `docker compose up -d` again.

For how to use the lookup tool, see [component-lookup.md](component-lookup.md).
