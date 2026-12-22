# Hosting Trace

Run one Compose stack for an invite-only site. The web service handles the
browser, API, MCP and Lab. The offline KiCad worker shares `trace-data` with
web. PostgreSQL 16 runs on a private Compose network with its own `identity-data`
volume and no published port. It stores accounts, permissions, audit and usage.

## Local Docker

For a new installation on Linux, run the following from the repository root.
Replace `owner@example.org` with the first administrator's email. The password
prompt is interactive. The secret files must match; keep both out of Git.

```sh
set -eu
umask 077
mkdir -p .trace
test ! -e .trace/postgres-password
test ! -e .trace/identity-dsn
openssl rand -hex 32 > .trace/postgres-password
printf 'postgresql://trace:%s@identity-db/trace\n' "$(cat .trace/postgres-password)" > .trace/identity-dsn
sudo chown root:999 .trace/postgres-password
sudo chown root:10001 .trace/identity-dsn
sudo chmod 0440 .trace/postgres-password .trace/identity-dsn
docker compose build web
docker compose up -d --wait identity-db
docker compose run --rm admin migrate
docker compose run --rm admin bootstrap owner@example.org
docker compose up -d --no-build --wait
```

Open [localhost:8300](http://localhost:8300), sign in and [invite a member](accounts.md).
The database image reads the password on initialization; replacing the files
alone does not rotate an existing database password. The optional `emulator`
service runs trusted inputs offline with separate storage.

## Move an existing workspace to accounts

Stop web and worker, save a copy of `trace-data` and keep the same Compose project
name. Remove `TRACE_TOKEN` and `TRACE_TOKEN_FILE`. Follow the setup above through
bootstrap. Existing projects stay hidden until an operator assigns each one to
an existing account. For example, to assign the demo project:

```sh
docker compose run --rm admin adopt owner@example.org led-circuit
```

Repeat for each project, then start the stack. Check that the owner sees the
original revision and that a member without access cannot see it. Adoption preserves
the project directory and history. Treat local CLI and stdio access to this
volume as privileged operator access.

## Production and updates

Use a protected `.env` based on the production section of [`.env.example`](../.env.example).
Mount the password and DSN outside the checkout using the two file variables.
Set `TRACE_HOST` to the hostname and `TRACE_PUBLIC_URL` to its exact HTTPS origin.
Point your HTTPS proxy at `TRACE_BIND_IP:8300`, preserve `Host` and
`Authorization`, and set `TRACE_EDGE_IP` to the proxy's source address.
The `prod` profile adds a gateway; keep the application port on loopback.

From a trusted checkout, download both release assets. Verify the image
reference with Cosign 3 and the independently checked release commit:

```sh
python3 docker/verify.py release.json release.sigstore.json "$EXPECTED_SHA"
```

Set `TRACE_IMAGE` to the printed digest reference and `TRACE_RELEASE` to the
commit. Keep the previous values and a coordinated backup. Run `docker compose pull`,
stop web and worker, run `docker compose run --rm admin migrate`,
then `docker compose up -d --no-build --wait`. Updates briefly interrupt service.
Check `/api/health/ready` for the expected commit and confirm `/mcp` rejects
requests without a token. If the administrator loses access, run
`docker compose run --rm admin recover owner@example.org` in a private terminal.
Open the printed single-use reset link within 30 minutes.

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

Stop writes from all clients, operators and workers. From a protected backup
directory with the Compose file selected, save both files together:

```sh
umask 077
docker compose stop web worker
docker compose exec -T identity-db pg_dump -U trace -Fc trace > identity.dump
docker compose run --rm -T --no-deps --entrypoint tar admin -C /data -cf - . > projects.tar
docker compose up -d --no-build --wait
```

Test recovery using a separate Compose project name, empty volumes, separate
host port and the corresponding image. Configure its secret files first.

```sh
docker compose up -d --wait identity-db
docker compose exec -T identity-db pg_restore -U trace -d trace --exit-on-error --no-owner < identity.dump
docker compose run --rm -T --no-deps --entrypoint tar admin -C /data -xf - < projects.tar
docker compose run --rm admin migrate
docker compose up -d --no-build --wait
```

Check sign-in, membership, current revision and an artifact before switching
traffic. Restoring a snapshot can revive previously revoked credentials and
shares; reconcile changes since the backup. Roll back with a matched image and
backup pair. Never expose a shared-token release against private projects.
`docker compose down -v` deletes the volumes.
