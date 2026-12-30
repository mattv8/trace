# Host Trace

Run Trace with Docker Compose on your own machine, or put it behind an HTTPS proxy for remote access.

## 1. Prepare the release files

Install Docker with Compose 2.23.1 or newer. Open the [latest release](https://github.com/mattv8/trace/releases/latest), download its source archive and extract `.env.example` and `docker-compose.yml` from it. These files are in the release source archive, not separate release assets. The image is built for linux/amd64; firmware emulation isn't available with this image on ARM computers.

In a new directory, save `.env.example` as `.env` beside `docker-compose.yml`. Generate a password with `openssl rand -hex 32` and put it in `POSTGRES_PASSWORD` in `.env`. Set `TRACE_BIND_IP=127.0.0.1` for local use because the default exposes HTTP on all IPv4 interfaces.

```sh
chmod 600 .env
docker compose up -d --wait
```

## 2. Create the administrator

Use your own email in place of the example. The command asks for a password.

```sh
docker compose exec web tracecad accounts bootstrap you@example.com
```

Open [localhost:8300](http://localhost:8300) and sign in. For remote access, configure HTTPS, the exact public URL and the network restrictions in the [hosting reference](https://github.com/mattv8/trace/blob/development/docs/hosting.md#install).

## 3. Back up before updating

Back up both volumes before replacing the Compose file or pulling a release. Follow the [update and restore procedures](https://github.com/mattv8/trace/blob/development/docs/hosting.md#update), including any one-time upgrade steps that apply to your installation.

The current Compose stack has separate CAD, simulation and firmware workers. Keep the Compose file and image from the same release, and stop all writers when backing up or restoring.

## Next

- [Connect your agent](/docs/connect/)
- [Advanced hosting and storage reference](https://github.com/mattv8/trace/blob/development/docs/hosting.md)
