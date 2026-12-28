# Trace guides host

This separate static server binds to loopback by default. It serves the signed `guides.tar.gz`
release asset, not the application image. No DNS change is needed. These files do
not change the host until an operator installs them.

## Prerequisites

Use a Linux host with Docker Compose, `flock`, GNU coreutils, Python 3, curl,
GitHub CLI (`gh`), and cosign. The account running the updater needs read access
to `mattv8/trace` releases and tag objects. Authenticate `gh` for that account
without placing credentials in this directory. Install a trusted cosign
release independently. The release workflow must publish `guides.tar.gz` and
`guides.sigstore.json`; the updater verifies the tag-specific release workflow
identity, OIDC issuer, workflow SHA and the archive's `docs/revision.txt`.

The updater owns `/opt/trace-guides` by default. Restrict write access to the
updater's administrator account; the nginx container reads it only. Retain old
release directories for rollback. Do not run another process that writes
`current`, `pending`, or the release directories.

## Bootstrap locally, then enable the existing edge route

1. Install this directory at `/opt/trace-guides-deploy`, preserving the
   executable bit on `update.sh`. Create `/opt/trace-guides` and ensure its
   contents are readable by the unprivileged nginx container. Start the
   loopback server:

   ```sh
   docker compose -f /opt/trace-guides-deploy/compose.yml up -d
   ```

2. Run `/opt/trace-guides-deploy/update.sh` as the account with `gh`
   credentials, **without** `GUIDES_PUBLIC_URL` for this first bootstrap.
   Check `http://127.0.0.1:18302/docs/revision.txt` matches the resolved release
   commit and inspect `/docs/`, a guide deep link, and a missing path locally.
   The missing path must return 404.
3. If the Pangolin connector runs elsewhere, set `GUIDES_BIND_IP` in the
   Compose `.env` to the host’s private address, restrict port 18302 to the
   connector at the firewall, then recreate the service. Set `GUIDES_LOCAL_URL`
   to the corresponding private `/docs/revision.txt` URL for the updater.
   On the **existing** Pangolin Trace resource, match exactly `/docs` and
   the `/docs/` prefix before the application target. Forward the original
   path to port 18302. Confirm that `/`, `/mcp` and `/api` still reach Trace.
   Strip inbound credentials, including `Authorization` and `Cookie`, at the
   edge before proxying; do not forward credentials to this static service.
   Verify the actual edge configuration supports this before enabling the
   route. Do not create or change DNS records.
4. Check `https://trace.visnovsky.us/docs/revision.txt` returns the same SHA. Set
   `GUIDES_PUBLIC_URL` in `/etc/trace-guides/update.env` to that complete HTTPS
   URL. `GUIDES_LOCAL_URL` and `GUIDES_ROOT` are optional overrides; if changing
   the root, set the same `GUIDES_ROOT` for Compose. Protect the environment
   file from unauthorized writes; do not put credentials in it.
5. Install the included service and timer under `/etc/systemd/system`, reload
   systemd, and enable `trace-guides-update.timer`. The service runs as root by
   default, so root must have the required `gh` authentication. Test the service
   and timer after installation. Configure the public URL before enabling the
   timer. The scheduled service requires the public revision URL; manual
   bootstrap only checks the local URL.

The server disables access logs and container logging. The updater reports
errors to its caller or systemd journal. It serializes with host `flock`, verifies
before extracting, stages on the release filesystem, records the previous
pointer, and atomically swaps `current`. It checks both configured revision
URLs before accepting a switch. A failure restores the previous pointer; the
next run also restores it after an interrupted switch. It accepts only a newer
stable `vMAJOR.MINOR.PATCH` release than the current symlink target.

## Rollback

Stop the timer first. If a pending update exists, running the updater recovers
it first but may then install the latest release; check the result. Under the
same `/opt/trace-guides/update.lock` flock, select a retained, previously verified `releases/vMAJOR.MINOR.PATCH`
directory, create a temporary symlink to it inside `/opt/trace-guides`, then
atomically rename that symlink over `current` with `mv -T`. Verify both local
and public revision URLs and the guide pages. If the edge route itself is the
problem, restore its previous Pangolin configuration instead. Keep the timer
stopped until the reason for rollback is resolved: otherwise the updater will
reapply a newer release. Do not delete retained releases during recovery.
