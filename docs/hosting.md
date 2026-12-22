# Hosting Trace

Run one Docker Compose project per trusted workspace. The web service handles
the browser, API, MCP and Lab. An offline KiCad worker shares its `trace-data`
volume. The bearer token gives full workspace access.

## Local Docker

From the repository root on Linux, create a token once and build the image:

```sh
mkdir -p .trace
test -e .trace/token || (umask 077 && openssl rand -hex 32 > .trace/token)
sudo chown root:10001 .trace/token
sudo chmod 0440 .trace/token
docker compose build web
docker compose --profile tools run --rm --no-deps seed
docker compose up -d --no-build --wait
```

Open [localhost:8300](http://localhost:8300) and enter the token from the file.
Skip `seed` for an empty workspace. The browser then opens **Connect your AI
harness**. For Streamable HTTP `/mcp` client configuration, see
[Connect an AI harness](byoh.md). The optional `emulator` service runs
trusted inputs offline with separate storage.

## Production and updates

Use a protected `.env` based on the production section of [`.env.example`](../.env.example).
Mount a random token outside the checkout, readable by container GID 10001.
Point your HTTPS proxy at `TRACE_BIND_IP:8300`, preserve `Host` and
`Authorization`, and set `TRACE_EDGE_IP` to the proxy's source address.
The `prod` profile adds a gateway; keep the application port on loopback.

From a trusted checkout, download both release assets. Verify the image
reference with Cosign 3 and the independently checked release commit:

```sh
python3 docker/verify.py release.json release.sigstore.json "$EXPECTED_SHA"
```

Set `TRACE_IMAGE` to the printed digest reference and `TRACE_RELEASE` to the
commit. Save the previous values for rollback. Run `docker compose pull` then
`docker compose up -d --no-build --wait`. Updates briefly interrupt service.
Check `/api/health/ready` for the expected commit and confirm `/mcp` rejects
requests without a token. To roll back, restore the prior values and repeat.

Stop web and worker before archiving or restoring `trace-data`. Preserve file
ownership. Test restores in a separate project before replacing live data.
`docker compose down -v` deletes the volumes.
