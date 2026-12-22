# Hosting Trace

Run one Compose stack for an invite-only site. The web service handles the
browser, API, MCP and Lab. The offline KiCad worker shares `trace-data` with
web. PostgreSQL 16 runs on a private Compose network with its own `identity-data`
volume and no published port. It stores accounts, permissions, audit and usage.

## Local Docker

For a new development installation, run from the repository root. No secret
files are needed. Replace `owner@example.org` with the first administrator's
email; the password prompt is interactive.

```sh
docker compose build web
docker compose run --rm web tracecad accounts migrate
docker compose run --rm web tracecad accounts bootstrap owner@example.org
docker compose up -d --no-build --wait
```

Open [localhost:8300](http://localhost:8300), sign in and [invite a member](accounts.md).
To add demo data, run `docker compose run --rm web tracecad demo`, then
[assign the projects](#move-an-existing-workspace-to-accounts) `led-circuit`
and `garage-controller` to your account. The local database password is for
development only.

## Move an existing workspace to accounts

Stop web and worker, save a copy of `trace-data` and keep the same Compose project
name. Remove `TRACE_TOKEN` and `TRACE_TOKEN_FILE`. Follow the setup above through
bootstrap. Existing projects stay hidden until an operator assigns each one to
an existing account. For example, to assign the demo project:

```sh
docker compose run --rm web tracecad accounts adopt owner@example.org led-circuit
```

Repeat for each project, then start the stack. Check that the owner sees the
original revision and that a member without access cannot see it. Adoption preserves
the project directory and history. Treat local CLI and stdio access to this
volume as privileged operator access.

## Production and updates

From a trusted checkout, copy the contents of `docker/`, including `verify.py`,
into a protected deployment directory. Install `docker-compose.prod.yml` there as `docker-compose.yml`. Copy
[`docker/.env.example`](../docker/.env.example) to `.env` in that directory,
set its production values and restrict it to mode `0600`. Keep `identity.sql`
and `gateway/haproxy.cfg` at mode `0644`, because their containers read them as
unprivileged users. Run the commands in this section from that directory.

Set `POSTGRES_PASSWORD` to a newly generated hex password, `TRACE_HOST` to the
hostname and `TRACE_PUBLIC_URL` to its exact HTTPS origin. Point your HTTPS
proxy at `TRACE_BIND_IP:8300`, preserve `Host` and `Authorization`, and set
`TRACE_EDGE_IP` to the proxy's source address. The gateway uses host networking;
keep the application port on loopback. Anyone with Docker access on the host can
see `POSTGRES_PASSWORD` using `docker inspect`. Changing the variable does not
rotate an existing database password.

For first install and each update, download both release assets. Verify the
image reference with Cosign 3 and the independently checked release commit:

```sh
python3 verify.py release.json release.sigstore.json "$EXPECTED_SHA"
```

Set `TRACE_IMAGE` to the printed digest reference and `TRACE_RELEASE` to the
commit. For a first install, pull the image, migrate and bootstrap the first
administrator, then start the stack:

```sh
docker compose pull
docker compose run --rm web tracecad accounts migrate
docker compose run --rm web tracecad accounts bootstrap owner@example.org
docker compose up -d --no-build --wait
```

For an update, keep the previous values and a coordinated backup. Pull the
image, stop web and worker, migrate, then start the stack:

```sh
docker compose pull
docker compose stop web worker
docker compose run --rm web tracecad accounts migrate
docker compose up -d --no-build --wait
```

Updates briefly interrupt service. Check `/api/health/ready` for the expected
commit and confirm `/mcp` rejects requests without a token. If the administrator
loses access, run `docker compose run --rm web tracecad accounts recover owner@example.org`
in a private terminal. Open the printed single-use reset link within 30 minutes.

## Automatic updates from a release

The release workflow can update the host after it publishes an image. Its
`deploy` job runs on a self-hosted runner with the label `trace-production` and
calls one root-owned command:

```sh
sudo /usr/local/sbin/trace-update vX.Y.Z FULL_COMMIT_SHA
```

The command checks the release signature with `verify.py`, refuses an older
version, pulls the image, stops web and worker, saves both volumes to
`backups/` in the stack directory, migrates and starts the stack. If it fails
before the migration, it starts the previous release again. After that point it
leaves the stack as it is and refuses further updates. Restore the backup named
in `.update-pending` as described [below](#back-up-and-restore-both-volumes),
then remove that file. It changes only the image and release
in `.env`: apply changes to the Compose file, `identity.sql`, `verify.py` or the
gateway by hand first. Details are in `/var/log/trace-update.log`. Old backups
are not deleted.

This repository is public, so treat the runner as reachable by anyone who can
open a pull request. On the host:

1. Install `docker/update.sh` as `/usr/local/sbin/trace-update` and
   `docker/runner/job-started.sh` as `/usr/local/libexec/trace-runner-job-started`,
   both owned by root with mode `0755`. The command needs `cosign`, `jq` and
   `python3`.
2. Create a user for the runner without a password and outside the `docker`
   group. Give it one sudo rule:
   `trace-runner ALL=(root) NOPASSWD: /usr/local/sbin/trace-update`
3. [Register the runner](https://docs.github.com/actions/hosting-your-own-runners)
   for this repository with only the label `trace-production`, and run it as a
   service under that user.
4. Set `ACTIONS_RUNNER_HOOK_JOB_STARTED=/usr/local/libexec/trace-runner-job-started`
   in a root-owned drop-in for the service. The hook refuses every job except
   this workflow on a release tag.

## Enable password reset emails

Set `TRACE_SMTP_HOST` and `TRACE_SMTP_FROM` in the stack's protected `.env`.
Use a bare sender address approved by the relay. Trace uses STARTTLS on port
587 by default. For implicit TLS set `TRACE_SMTP_SECURITY=tls` (port 465).
Set `TRACE_SMTP_PORT` only to override the default. The relay certificate must
match the host and chain to a trusted authority.
If your relay specifies an EHLO domain, set `TRACE_SMTP_DOMAIN` to that DNS
name. Otherwise Trace uses the local host identity.

If the relay requires authentication, set `TRACE_SMTP_USERNAME` and point
`TRACE_SMTP_PASSWORD_FILE` to a file outside the checkout containing only the
password. Make it readable by the web container's group (Linux: `root:10001`,
mode `0440`). For a relay that authenticates by network, omit both settings.
By default, Trace negotiates the authentication method after TLS. Set
`TRACE_SMTP_AUTHENTICATION=plain` to require the relay to offer PLAIN over
the verified connection. Only web needs outbound SMTP. Keep `TRACE_PUBLIC_URL` set to the public HTTPS
origin; Trace uses it to build the email link.

Recreate web with `docker compose up -d --no-build --no-deps --force-recreate --wait web`.
Use **Forgot password?** with a test account and check delivery, the link's
hostname and sign-in with the new password. The confirmation screen alone
does not establish delivery. Leave the host unset to use administrator-issued
reset links exclusively. Invitation links are still shared manually.

Trace schedules up to three emails per address and 100 site-wide in 15
minutes. Each web process handles up to 300 anonymous requests per 15-minute
window and up to four recovery tasks at once. Requests
over those limits return the same confirmation. Delivery runs in memory;
if web restarts during delivery, request a new link. Check the web logs for
`Password recovery email delivery failed` if messages do not arrive.

## Back up and restore both volumes

Stop writes from all clients, operators and workers. From the deployment
directory, save both files together, then move them to a protected backup location:

```sh
umask 077
docker compose stop web worker
docker compose exec -T identity-db pg_dump -U trace -Fc trace > identity.dump
docker compose run --rm -T --no-deps web tar -C /data -cf - . > projects.tar
docker compose up -d --no-build --wait
```

Test recovery from a separate protected deployment directory with a separate
Compose project name, empty volumes and the corresponding image. Copy the backup
files there, configure its `.env` and set a different `TRACE_PORT` for the
rehearsal. Use `-p <name>` on every Compose
command so none targets the live project. The gateway uses host networking, so
start only `identity-db`, `web` and `worker` during the rehearsal:

```sh
docker compose -p <name> up -d --wait identity-db
docker compose -p <name> exec -T identity-db pg_restore -U trace -d trace --exit-on-error --no-owner < identity.dump
docker compose -p <name> run --rm -T --no-deps web tar -C /data -xf - < projects.tar
docker compose -p <name> run --rm web tracecad accounts migrate
docker compose -p <name> up -d --no-build --wait identity-db web worker
```

Replace `<name>` with the rehearsal project name in every command. Check
sign-in, membership, current revision and an artifact before switching traffic.
Restoring a snapshot can revive previously revoked credentials and shares;
reconcile changes since the backup. Roll back with a matched image and backup
pair. Never expose a shared-token release against private projects.
`docker compose down -v` deletes the volumes.

## Upgrade from the secret-file layout

Keep the existing Compose project name and volumes, and save the old `.env`
and Compose file for rollback. The production file defaults to `trace-production`;
if the existing name differs, use `docker compose -p <name>` on every command
with the existing name. Set `POSTGRES_PASSWORD` to the existing database
password; changing the variable does not rotate it. Remove `COMPOSE_PROFILES`,
`TRACE_POSTGRES_PASSWORD_FILE` and `TRACE_IDENTITY_DB_FILE` from the new
configuration. Set `TRACE_PORT` explicitly, since its default changed from 8300
to 18301, and carry over any local Compose changes such as
[approval mounts](simulation.md). Check the result with `docker compose config --quiet`,
then follow the production update procedure above. If the release is unchanged,
skip `docker compose pull`.

Existing local development databases retain their old password. Either use a
different project name or change the role password through
`docker compose exec identity-db psql -U postgres -d trace`:

```sql
ALTER ROLE trace PASSWORD 'trace_dev';
```
