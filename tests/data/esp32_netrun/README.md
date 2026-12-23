# Real Docker output used by the networked launcher's tests

Captured once, on 2026-12-22, from a throwaway Compose project of its own:

- project name `trace-esp32-capture` (removed afterwards with `down -v`, along with its containers and volumes);
- three services, `running`, `zero` and `nonzero`, from the image `python:3.12-slim-bookworm` (already on the machine,
  not pulled), with `network_mode: none`, under profile `firmware`;
- `absent`, a fourth service under profile `other`, so that `--profile firmware` leaves it without a container.

Versions: Docker Compose 5.8.1; Docker client 29.10.2; engine 29.2.1 on Ubuntu 24.04.4 LTS.

Commands (`$P` is the project name; `$ID` the identifier written in `ps-<service>.txt`):

    docker compose -p $P -f compose.yml --profile firmware ps -a -q <service>
    docker inspect --format '{{.State.Status}} {{.State.ExitCode}}' $ID

Files:

- `ps-running.txt`, `ps-zero.txt`, `ps-nonzero.txt`: standard output of `ps -a -q`, one 64-character lowercase
  identifier and a newline each.
- `ps-absent.txt`: empty standard output, exit status 0, for a service with no container.
- `inspect-running.txt` (`running 0`), `inspect-zero.txt` (`exited 0`), `inspect-nonzero.txt` (`exited 3`).
- `inspect-missing.stderr.txt`: the standard error of `inspect` for an identifier that does not exist (exit status 1,
  nothing on standard output).

Standard error was empty for every call except the last. The launcher reads the `ps` output only on exit status 0,
and it reads `inspect` standard output only on exit status 0.

## Identity inspection (revision 2026-12-21d, section 13)

Captured on 2026-12-22 from a second throwaway project `trace-esp32-identity` (one service `emulator`, the image
`python:3.12-slim-bookworm`, entry point and command as the simulator file's guard, command `["sleep", "600"]`;
removed afterwards with `down -v`), with Docker Compose 5.8.1, client 29.10.2, engine 29.2.1:

    docker inspect --format '{{.Image}} {{json .Config.Cmd}}' $ID

- `inspect-identity.txt`: the image ID (`sha256:` and 64 hexadecimal characters, equal to the image's own `Id`), a
  space, and the command as a JSON list.
