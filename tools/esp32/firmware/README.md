# Firmware build tool

Builds firmware from a source snapshot, in Docker, with the recipe in this directory.
`build` accepts a committed [production profile](../../../docs/esp32-lab.md#build-the-production-firmware)
for a project's networked run. `build-fixture --acceptance-profile` builds a test fixture that comes with an
[acceptance profile](#a-source-owned-acceptance-profile).

The other commands build the firmware of the [controller
example](../../../examples/garage-controller/firmware/README.md): `build` its production images,
`build-test-pair` a pair of test-key images, and `build-fixture` without a profile its built-in
fixture. For that firmware the tool replaces the binary a previous session left in the firmware
repository's `.pio/` directory, whose build inputs are not known (see "Reproducibility").

The tool never builds inside the source directory, never changes the source
repository, and never writes output into a git repository.

## Commands

Run with the project's Python (3.12), from the repository root:

    uv run --project . python tools/esp32/firmware/build.py build <source-dir> <profile> <out-dir>
    uv run --project . python tools/esp32/firmware/build.py build-test-pair <source-dir> <profile> <key-dir> <out-dir>
    uv run --project . python tools/esp32/firmware/build.py build-fixture <source-dir> <out-dir>
    uv run --project . python tools/esp32/firmware/build.py build-fixture <source-dir> <out-dir> --acceptance-profile acceptance.json

- `<source-dir>`: the top level of a git work tree of the firmware repository, or of the
  repository that holds the acceptance profile. A
  subdirectory of a work tree is refused. The build uses `HEAD`.
- `<profile>`: `tinypico` or `mini` (`profiles/`), or for `build` only, a relative `.json`
  file in a clean firmware repository. It declares `pio_env`, `version_marker` and `target_marker`.
  This path uses Trace's `native-rmt` package pins. The receipt records the normalized
  profile and its normalized digest in `production_profile_sha256`, plus the staged pins digest
  in `production_pins_sha256`. The reader requires both image markers to occur exactly once
  and checks their values against the recorded version and target in the hashed firmware image.
  A project-production build receipt without this embedded profile cannot pass the new reader;
  existing stored evidence records remain readable. Built-in legacy profiles retain their
  existing marker and source-literal fallback behavior.
  The receipt is unsigned: these checks show internal consistency, not authenticated provenance
  or independent verification of the pins.
- `<out-dir>`: empty, and outside every git repository. It receives `firmware.bin`,
  `firmware.elf`, `bootloader.bin`, `partitions.bin` and `build.json`.
- `--allow-uncommitted`: builds a source with uncommitted changes and records it as
  unverified (`source_commit_verified: false`). Other build paths can also accept a
  directory that is not a repository, but a custom acceptance-profile fixture always
  requires a git source with a valid HEAD. For the built-in fixture it also allows
  uncommitted changes in the fixture's three input files.
- `--no-cache`: rebuilds the fetch stage once (so packages are downloaded once per run),
  then the build and out stages, without the Docker cache. An intended option, for an
  independent repeat.

`build-test-pair` builds versions 1.1.0 and 1.1.1 of the profile it names (`<profile>`, which
must be a `repository` or a `derived` profile; a fixture has no update to sign and is refused).
It has no default profile. Each build is made with that profile's environment and config, and
its subject is `test-key-image`. The pair is built with a synthetic test public key substituted
into `include/ota_public_key.h` and the version changed in `include/firmware_version.h`, in
scratch copies. It then runs the pair check (`container/pair_check.py`): each image has its
version marker once, carries exactly one key block equal to the test public key, and, when its
target came from the image's marker, names that target in its target marker. The 1.1.1 manifest
is signed with the test private key and verified against the key compiled into that image.
Outputs: `test-1.1.0/`, `test-1.1.1/`, `test-1.1.1.manifest.json`, `pair-check.json`.

## The built-in pulse fixture (`build-fixture`)

    uv run --project . python tools/esp32/firmware/build.py build-fixture [--allow-uncommitted] [--no-cache] <firmware-source-dir> <out-dir>

Without `--acceptance-profile`, this builds the fixture of the controller example: the application in `firmware/esp32_guest` (its
`platformio.ini` and `src/main.cpp`, `src/rmt_timer.cpp`), linked with the three controller
sources, PlatformIO environment `native-rmt` only, in the same pinned, offline stages as
`build`. It is not the production firmware; `build.json` and the summary say so.

Inputs and their rules:

- The firmware source (`<firmware-source-dir>`) is copied by the rules of `build`: the verified
  archive of a clean commit, or the listed files of a work tree with `--allow-uncommitted`.
  The three controller files are taken from its `src/control/`; one that is missing is refused
  by name.
- The fixture's input files are `platformio.ini`, `src/main.cpp` and `src/rmt_timer.cpp` in
  `firmware/esp32_guest`. They come from this repository's commit when all three equal that
  commit, read as git blobs of it. Otherwise the command needs `--allow-uncommitted`, and the
  fixture is recorded as not verified. An uncommitted README or `run.py` there does not count:
  neither is read.
- The fixture's platform must be the one the firmware's lock installs: `platformio.ini` must
  ask for exactly `espressif32@<version>` (in `[env:<env>]` or `[env]`), and the version must
  equal the one in the firmware lock's platform line. Any other request, a range or a URL, is
  refused before Docker runs, and the message names both versions.
- A symbolic link among the files read is refused and named, in either source; the message
  names the tree that holds the link.

Outputs, in `<out-dir>`: `firmware.bin`, `firmware.elf`, `bootloader.bin`, `partitions.bin`;
`sources/` with the three controller files exactly as built (the acceptance's
`--fixture-sources`); and `build.json`, which records the fixture commit and whether it is
verified, the SHA-256 of each fixture file and each controller file, and `manifest_target: null`
with origin `not-applicable`. A fixture has no manifest target and no firmware version
(`firmware_version: null`, origin `not-applicable`).

The build fails unless the text `TRACE_TARGET native-rmt` occurs exactly once in `firmware.bin`,
in either compiled form: GCC turns `printf("...\n")` into `puts`, so the text may end in a NUL
or a newline. The text must be preceded by a non-printable byte or by the start of the image,
so a longer name or a prefixed string does not count. The record check says that the image
contains the text once; it is not proof that the image prints it. The acceptance's own check
of the serial line is that proof. `--no-cache` applies as for `build`.

## A source-owned acceptance profile

With `--acceptance-profile`, `build-fixture` reads the profile path relative to the
source root and builds the sources it declares. Use a clean standalone git work tree
and an empty output directory outside every git repository. For a verified build the profile
and sources come from the same commit. Declared sources must be under `src/` or
`include/` without `.git` or `.pio` path components. Path traversal and symbolic links
are refused. `--allow-uncommitted` permits unverified source but still requires a git
work tree with a valid HEAD; it does not make that source verified.

The tool supplies the trusted `native-rmt` PlatformIO environment and pinned build
inputs, rather than taking build commands from the profile. Fixture code is still
trusted code: do not provide secrets or attach hardware. The fetch stage needs network
access; the build stage runs without it. The output includes the declared source files
under `sources/`, the profile and build record, and the firmware artifacts. The custom
build profile is `fixture-profile-rmt`; this is distinct from the acceptance profile.
The tool records and checks the captured profile and source identities.

For the schema, example, project wiring and acceptance commands, see
[acceptance profiles](../../../docs/esp32-lab.md#acceptance-profiles).

## Refusals

Before Docker runs, the tool refuses:

- a source that is a subdirectory of a work tree, and a source that has a `.git` entry git
  cannot read (for example a broken `.git/HEAD` or git's "dubious ownership" error). Such a
  source is never copied as a plain directory, even with `--allow-uncommitted`; git's own
  message is shown;
- a source with uncommitted changes, unless `--allow-uncommitted` is given;
- an output or key directory inside a git repository (a `.git` entry or bare-repository
  layout counts), a symbolic link, a path that is a file, a path containing a colon, and
  an output and key directory inside one another (compared after resolving links);
- an unknown profile name (`../x` is not a profile name);
- a test-pair source without `include/ota_public_key.h`, since the release key guard needs
  it.

## What is copied into the build context

These rules describe production builds and the built-in fixture. An acceptance-profile
fixture instead copies its declared sources and profile into the fixture project.

- A clean work tree: `git archive` of `HEAD`. The tool then compares the extracted files
  with `git ls-tree` (names) and with `git cat-file` (bytes). Any difference is refused and
  named, with the likely causes: attributes (`export-ignore`, `export-subst`, `eol`
  filters) or a submodule. A committed file name with a newline is refused.
- A work tree with uncommitted changes: exactly the files `git ls-files --cached --others
  --exclude-standard` names. Ignored files such as `*.pem` are not copied.
- A directory that is not a repository (only with `--allow-uncommitted`): the whole
  directory, minus `.git`, `.pio`, `.sessions` and `__pycache__`. It is copied whole into
  the build context, so it must not hold private files.

Any symbolic link among the files to be copied is refused and named. A link is never
followed.

## Pinning

For production builds and the built-in fixture, build inputs come from the firmware repository, read
from the source directory and never copied into this repository. Acceptance-profile
fixtures instead use the trusted pins and installer in `native-rmt/`:

- `tools/platformio-ci.lock`: PlatformIO platform, framework, tools and toolchain, each
  with its exact version and SHA-256. `tools/install_toolchain.py` checks each archive
  against it while installing.
- `requirements-ci.txt` and `tools/esptool-ci.txt`: exact versions and SHA-256 of the
  Python wheels. The release-signing pin `cryptography==51.0.1` is not used; the esptool
  pin (`cryptography==45.0.7`) is.

Added by this tool, in `locks/linux-arm64.json`, used only on a linux/arm64 host (Docker on
Apple silicon): the firmware lock's toolchain line is replaced by the `linux_aarch64`
archive of the same GCC release (`8.4.0+2021r2-patch5`, lock package 12549). The override
must name the same package id, name and version as the firmware lock's line. If the
firmware moves to another toolchain, the build stops with a message to update
`locks/linux-arm64.json`. On linux/amd64 the repository's lock is used as it is.

- The toolchain archive's SHA-256 (`52c3b958…aff6`) comes from the PlatformIO registry API
  (`api.registry.platformio.org/v3/packages/espressif/tool/toolchain-xtensa-esp32`). One
  source; not cross-checked.
- The four compiled wheels for linux/aarch64 (`bitarray`, `cffi`, `charset-normalizer`,
  `cryptography` 45.0.7): their SHA-256 values were recorded from one download each, which
  is trust on first use. The CI pins only x86_64 digests for them.

Every downloaded wheel is checked by `container/verify_wheels.py` before it is installed.
A wheel must match the firmware repository's pin for its name and version, or on arm64
one of the four recorded aarch64 digests. Anything else stops the build.

The base image and the syntax frontend are pinned by digest.

## What is trusted

The source directory's own installer and lock (`tools/install_toolchain.py`,
`tools/platformio-ci.lock`, `requirements-ci.txt`, `tools/esptool-ci.txt`) run in the
fetch stage with network access, and PlatformIO then runs the source's `platformio.ini`.
The source is therefore trusted code: a build runs whatever those files tell it to. With
`--allow-uncommitted` the source is the working tree as it stands, including any
uncommitted change to those files. git runs with `LC_ALL=C` wherever its text is read.
git's `core.fsmonitor` is not disabled; the source is trusted for that reason too.

## Stages

- `fetch` is the only stage with network. It downloads the Python wheels, verifies them,
  installs PlatformIO and runs the repository's installer, which downloads each package and
  checks its SHA-256.
- `build` runs `pio run` and `record_build.py` under `RUN --network=none`. The profile's
  files (`profile.json`, and `profile.ini` for a derived profile) reach this stage only,
  so the fetch stage is shared by every profile.
- `record_build.py` writes `build.json` and an `export/` directory for every build; a fixture
  build also writes `export/sources/`, with its hashed source files. The `out`
  stage copies `export/` and the output files: `out` holds the output files, `build.json`, and
  for a fixture `sources/`. A firmware build's export is empty.
- Before the output is copied, the tool compares the returned record and files with what it
  sent (see "What the record is checked against").

Every `docker build` and `docker run` names its platform (`--platform linux/<arch>`), and
every container the tool runs has `--network none`. Both come from one command builder
each; a test refuses a `docker run` written anywhere else. `docker info` names no platform.

## Images and caches

- The fetch image is a cache. Its tag is `trace-esp32-firmware:fetch-<hash>-<arch>`, where
  the hash covers the Dockerfile, the pin files, the container scripts and the
  architecture. The profile is not an input. Runs with the same inputs share the image; a
  change to any of them gets a new tag. You may remove these images at any time; the next
  run rebuilds them and downloads the packages again.
- Docker's own build cache holds the build and out stages. `--no-cache` ignores it for those
  stages and for the fetch stage, as described above.
- Scratch directories live under `~/.cache/trace-esp32-firmware` and are removed after each
  run. On Colima only `$HOME` is shared with the VM, which is why scratch and key
  directories live under it.

## Arguments

The Dockerfile's arguments have no defaults, so an argument the build uses but the tool did
not pass fails the Docker build. `build.py` passes every argument the Dockerfile declares
(a test checks this). An empty base image is refused before Docker runs. `record_build.py`
refuses a verified build without a commit, an unverified build without a source-tree hash,
and a missing wheel-provenance file. It does not refuse other empty values, such as an
empty `--profile` or `--base-image`; those reach the build as recorded text.

## build.json

Each build writes `build.json` beside its outputs. It holds no timestamps. It records:

- the profile and its environment, the architecture and the Docker base image;
- `source_commit`, and `source_commit_verified`: true only when the built tree is
  `git archive` of that commit and passed the name-and-byte check;
- `source_dirty` and `source_tree_sha256`: `source_dirty` is true when the copied tree is not
  a verified commit. That covers uncommitted changes, a directory that is not a repository,
  and the test pair's substituted headers. The tree hash then identifies the exact bytes
  built;
- `manifest_target` and `manifest_target_from`: the target read from the built image's
  marker (`image-marker`), or from the source's manifest literal for an older commit
  (`source-literal`), or `null` with `unknown`;
- `firmware_version` and `firmware_version_from`: the version the image's marker names,
  `image-marker`, or `null` with origin `unknown`. The rule: the marker
  `garage-door-opener:firmware-version:` occurs exactly once in `firmware.bin`, the text up to
  the NUL after it is three numeric parts, each `0` or one to four digits without a leading
  zero (for example `1.1.0`); a part with a leading zero is outside Trace's shape.
  The firmware's own parser accepts up to nine digits per part and refuses a leading zero; a
  version outside Trace's shape is not recorded as a version.
  `unknown` covers an image with no marker, two markers, a marker without its NUL, and text that
  is not a version such as `1.1.0-rc1` or `1.1`. A fixture has `null` with origin
  `not-applicable`;
- `pins_from_tool_lock`: which pins came from the tool's own lock (the arm64 toolchain
  and the arm64 wheels), and `tool_pin_provenance` with the trust-on-first-use note;
- the locked packages, `platformio_core_version`, `tool_content_sha256` (below), and each
  output's SHA-256 and size;
- for a derived profile, `profile_ini_sha256` and `profile_verification`, the verification
  texts themselves (not a hash of them);
- for the test pair, `subject: test-key-image`, `test_key_public_sha256` and
  `substituted_headers`.

`tool_content_sha256` covers the files that decide what a build does: the Dockerfile,
`build.py`, the container scripts, the locks and the profiles. The README and other files
do not count. It is computed from the working tree when a build is assembled, not from a
commit: a tool with uncommitted changes records the hash of those changes.

### Subject words

The record's `subject` names what the image is. The word follows the profile's kind, not its name:

- `firmware-image`: an image of a `repository` profile, the firmware's own environment, unchanged.
- `profile-image`: an image of a `derived` profile, built from the repository's flags for another board or environment; it is not the firmware's production image.
- `fixture`: an image of a `fixture` profile, a test application; the built-in fixture links the controller sources.
- `test-key-image`: a test-key build, with the substituted test key, whatever its profile.

A test-key build carries `test-key-image` whether its profile is a `repository` or a `derived` one;
to tell them apart, read `profile` and `pio_env`.

### What the build record is checked against

After the container returns, before any output is copied, the tool compares the returned
`build.json` and files with what it sent. The record must carry each of these with the value
sent: `subject`, `profile`, `pio_env`, `build_arch`, `base_image`, `source_commit` (`null` for
a directory that is not a repository), `source_commit_verified` and `tool_content_sha256`. It
must also carry `source_tree_sha256` when one was sent (an unverified build), and for a
test-key build `test_key_public_sha256` and `substituted_headers`. A `firmware_version` is
compared only for a test-key build, which asks for one version per image; a normal build asks
for none. A fixture's record must carry `fixture_commit`, `fixture_commit_verified`,
`fixture_files` and `controller_sources`, and `sources/` must hold exactly the three controller
files, each with the bytes whose hash the record gives. For an acceptance-profile fixture
`sources/` must hold exactly the declared source files instead, and the record must also carry
`acceptance_profile` with the profile's digests. Each output file must exist, and its
record's SHA-256 and size must equal the file's. A missing key is a difference, whatever was
sent. A firmware build must not have `sources/`. A refusal names the difference and writes no
output.

### What a build record does and does not say

This list describes production builds and the built-in fixture. For an acceptance-profile fixture
`source_commit` and `fixture_commit` name the same commit, the one that holds the profile and the
sources.

- `source_commit` names the firmware commit, not the thing built. Read `subject` with it: a
  fixture's record names the firmware commit it was built with, not a production image.
- A `null` `manifest_target` with origin `not-applicable` is a fixture, which has no target.
  It is not `unknown`, which is a firmware image whose target could not be found.
- `fixture_commit` names what was built only when `fixture_commit_verified` is `true`. When it
  is `false`, HEAD of this repository is not what was built.
- A fixture is verified when `source_commit_verified` and `fixture_commit_verified` are both
  `true`. `source_commit_verified` covers the firmware's commit only. `fixture_commit_verified`
  covers the three fixture input files: they equal this repository's commit.
- The record is not signed. Beside its outputs it shows that the outputs agree with it, not
  where they came from.
- Both flags are about source bytes. Neither says anything about the tool that built the image;
  the tool is identified only by `tool_content_sha256`, from the working tree.
- The record is not proof that the image prints the target line. The acceptance's check of the
  serial line is that proof.

## Derived profiles

A derived profile copies one section, `[env:<base>]`, of the source's `platformio.ini`.
Shared `[env]` sections and other `[platformio]` settings are not copied. Within that
section every option is copied except the three the profile sets: `board`,
`board_build.flash_mode` and `board_build.f_flash`. An option the firmware adds to the base
environment reaches the derived environment on the next build, without a change here.

The profile sets no manifest target. The derived environment inherits the base
environment's `-DFIRMWARE_TARGET=\"$PIOENV\"`, which PlatformIO expands to the environment's
name. In the current source the derived `mini` image therefore has the target
`trace-derived-mini`. If the firmware ever writes the target as a literal, the derived image
signs that literal, and `build.py` prints a warning line computed from the record: `WARNING:
this image signs <target>, a release target`. A source before the per-target change signs
`tinypico`, so that warning is printed for it every time, as intended.

## Profiles

- `tinypico`: the repository's `env:tinypico`, unchanged.
- `mini`: `env:tinypico`'s options on the board `esp32dev`, with the environment named
  `trace-derived-mini`. The board is the generic ESP32 Dev Module definition in PlatformIO
  `espressif32@6.12.0` (cached `boards/esp32dev.json`); no PSRAM flags.

### Mini: each value and its status

Every verification text in the profile begins `not verified:` except where it says it
is verified. These are texts, recorded in `build.json` and printed by the summary; they are
not checks.

| Setting | Value | Status |
|---|---|---|
| Module | ESP32-MINI-1-N4 (4 MB flash in package) | the target board |
| PSRAM | none | not verified: per the ESP32-MINI-1 datasheet v1.8 excerpt read through a search index; the document itself was not read. The excerpt lists 4 MB in-package flash and no PSRAM for N4 |
| Board definition | `esp32dev` | not verified: this platform version has no MINI-1 or DevKitM-1 classic-ESP32 board |
| Flash mode | DIO | not verified: the datasheet excerpt gives the flash's maximum clock and voltage, not the mode; DIO is the conservative choice |
| Flash frequency | 40 MHz | not verified: within the 80 MHz maximum in the excerpt's flash table; the module's own clock setting is not stated in what was read |

Sources: Espressif ESP32-MINI-1 datasheet v1.8 (`documentation.espressif.com/esp32-mini-1_datasheet_en.pdf`),
read through a search index's extract of the document; the PDF itself was not opened. The
module page `espressif.com/en/module/esp32-mini-1-en`. PlatformIO `espressif32` 6.12.0
(platform archive SHA-256 `83ef4f2c…6816`, lock package 8026), `boards/esp32dev.json`.

The Mini's manifest target is described under "Derived profiles".

## Reproducibility

What was compared with what:

- `tinypico` from firmware commit `25a9146`, verified, on an arm64 Docker host (Colima),
  with the Docker cache and with `--no-cache`: `firmware.bin` (`e47c03c2…62f`),
  `bootloader.bin` (`3d97b71a…4656`), `partitions.bin` (`0a8b5720…17b7`) and `build.json` were
  identical.
- `tinypico` from commit `25a9146` matches the firmware repository's leftover build for
  `bootloader.bin` and `partitions.bin`, byte for byte. Its `firmware.bin` (`324fd7a8…807d`,
  1094800 bytes) does not match this tool's (`e47c03c2…62f`, 1094736 bytes): the difference
  is 64 bytes of IRAM and the link order of the same `libstdc++` members. The leftover was
  built on macOS by an earlier session, with the vendor's macOS build of the same GCC release.
  The firmware's owner found its `src/`, `include/` and `platformio.ini` identical to commit
  `25a9146`; that is probable, not proven, and the cause of the 64 bytes is not isolated.
- `mini` from `25a9146` (environment `trace-derived-mini`) gives `firmware.bin` `a9b49296…1b`,
  the same hash as the earlier scratch Mini build.
- `mini` from the firmware clone at `e545e54` (verified) gives `firmware.bin` `efbef287…8fda`.
- Not compared: amd64; other commits than those above; `mini` with and without `--no-cache`.

## Test-key mode

`build-test-pair` uses a key pair for emulator runs only: test images, and a test
signature over a manifest. Its key directory must be outside every git repository and under
`$HOME` on Colima. The tool creates the pair when the directory is empty (private key mode
0600, generated inside the build container, never printed, never on a command line, in a
build argument or in a layer). A non-empty directory is accepted only if it holds exactly
the two key files and a `KIND` marker that carries the SHA-256 of the public key file. On that
reuse path the tool refuses a key directory or a private key that has any group or other permission bit,
and prints the `chmod go-rwx` that repairs it; it does not check owners or access control lists.

What the key checks are, and what they are not:

- They are a guard, not proof. The tool refuses a key directory whose public key is the
  source's own release verification key from `include/ota_public_key.h`, compared as the
  key's curve point, so the same key in another PEM encoding is still refused.
- `KIND` binds the public key file to the directory's contents. Anyone can write `KIND`. The
  guard cannot tell a synthetic key from a different release key or from any other real key;
  it checks only against the one release key in the source.
- Keys never leave the directory: the tool copies no key into any build context, and the
  pair check mounts the key directory read-only.

The test images are marked `subject: test-key-image`, `source_commit_verified: false` (the
substituted headers differ from the commit), with `substituted_headers` and the public key's
SHA-256 in `build.json`.

## Tests

`tests/test_esp32_firmware_inputs.py` runs without Docker. It covers:

- the Dockerfile: pinned digests, the network rule (`ADD` of a URL, a remote `COPY --from`,
  and network `RUN`s outside `fetch`), no `ARG` defaults, every `ARG` passed by `build.py`,
  and profile files reaching only the build stage;
- the locks: exact versions and digests, and the arm64 override fitting the firmware lock's
  line, including the `linux_aarch64` name;
- profiles: allowed keys, the derived rules (PSRAM refused, the base section only);
- the refusals listed above, run with only git on `PATH`;
- the archive check (links, `export-ignore`, `export-subst`, newline names, the C locale), the
  listed-files copy, and the broken-repository refusal;
- the key directory: exact release key in any encoding, `KIND` digest, links, the colon, a
  half-made directory, a non-text public file; `keygen`'s mode, silence and no overwrite;
- the test pair's build specification, mounts and `--no-cache` filters, with Docker faked at
  one layer (`run_logged`);
- `record_build.main` on a temporary build directory: the verified flag, commit and tree
  requirements, the provenance mapping, a missing source file;
- the pair check: the origin and marker rules, and its signature on synthetic bytes;
- the summary's warning for a derived profile, and the tool-content hash's allow-list;
- the fixture: its profile and refusals, its input files from the commit or the working copy,
  its links, its flags for each repository, the exact build context, the record writer's
  fixture fields, the result check for each field, the platform pin and the output's `sources/`;
- the subject words: each word for each kind of profile and for a test key, the word refused when
  the container returns another, the record writer's four words, the word's place on the summary's
  first line, and a word decided before any container step;
- the test pair's profile: the `tinypico` request as before, a derived profile's environment,
  config, context, record and printed summary, the fixture refused before Docker, and a call
  without a profile refused by the parser.

The tests run with Docker replaced by a fake that writes what the container writes. They do not
run the container, so the Dockerfile's own steps are checked only by a real build.

## Limits

- Tested on an arm64 host (Colima, Docker 29). amd64 is not exercised.
- Python 3.12 is required.
- `build.py` is one module of about 1000 lines. It is not split into export, keys and Docker
  modules.
- Localized git is not exercised beyond running it in the C locale.
