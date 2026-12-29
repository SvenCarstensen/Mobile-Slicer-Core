# Mobile Slicer server

An independent, self-hosted OrcaSlicer 2.5.4 service for iPad and Android. A tablet sends its model and print settings to the server and downloads the result. The server needs no desktop app, printer connection or Bambu account. Starting a service does not start a print.

<a name="deploy-the-prebuilt-package-on-an-intel-or-amd-nas"></a>

## Deploy the prebuilt Docker package on a Linux server or NAS

Download the archive and matching SHA-256 checksum for your Docker host from the [v0.4.2 release](https://github.com/SvenCarstensen/Mobile-Slicer-Core/releases/tag/v0.4.2). These packages use core revision `4151619`, which appears in the filenames to distinguish them from earlier v0.4.2 builds.

| Docker host | Package | Checksum |
| --- | --- | --- |
| Intel or AMD x86-64 (`linux/amd64`) | [Download Docker archive](https://github.com/SvenCarstensen/Mobile-Slicer-Core/releases/download/v0.4.2/Mobile-Slicer-Server-0.4.2-17-core-4151619-linux-amd64.tar) | [Download SHA-256](https://github.com/SvenCarstensen/Mobile-Slicer-Core/releases/download/v0.4.2/Mobile-Slicer-Server-0.4.2-17-core-4151619-linux-amd64.tar.sha256) |
| 64-bit ARM (`linux/arm64`, AArch64) | [Download Docker archive](https://github.com/SvenCarstensen/Mobile-Slicer-Core/releases/download/v0.4.2/Mobile-Slicer-Server-0.4.2-17-core-4151619-linux-arm64.tar) | [Download SHA-256](https://github.com/SvenCarstensen/Mobile-Slicer-Core/releases/download/v0.4.2/Mobile-Slicer-Server-0.4.2-17-core-4151619-linux-arm64.tar.sha256) |

The host needs Docker Engine with Linux containers, the Docker Compose plugin with `config --environment` and `up --wait`, a POSIX shell, tar, OpenSSL and `sha256sum` or `shasum`. Allow at least 4 GiB of RAM for the service plus memory for the host, and several GB of free storage. Use a private, persistent directory on a local filesystem that supports Unix permissions and hard links. Run commands on the Docker host with the same account each time.

If you already run Mobile Slicer, carry over your settings and token by following the [upgrade instructions](#operation).

Keep both downloaded files in the same directory on the Docker host. Run the commands for your architecture in that directory. If `sha256sum` is unavailable, use `shasum -a 256 -c` in place of `sha256sum -c`.

**Intel or AMD (`linux/amd64`)**

```sh
bundle=Mobile-Slicer-Server-0.4.2-17-core-4151619-linux-amd64
sha256sum -c "$bundle.tar.sha256" &&
  tar -xf "$bundle.tar" &&
  cd "$bundle" &&
  sh install.sh --offline
```

**64-bit ARM (`linux/arm64`)**

```sh
bundle=Mobile-Slicer-Server-0.4.2-17-core-4151619-linux-arm64
sha256sum -c "$bundle.tar.sha256" &&
  tar -xf "$bundle.tar" &&
  cd "$bundle" &&
  sh install.sh --offline
```

Check the running service with a real slice from the installed directory while the server is idle.

```sh
docker compose ps
docker compose exec -T slicer python3 -B /opt/server/smoke_test.py
```

The test checks the authentication challenge, rejects an incorrect token, verifies the engine and downloads the P1S 0.4 mm profile. It slices a 20 mm cube at 0.20 mm, verifies extrusion on all 100 layers of the downloaded G-code and deletes the job. No printer is contacted.

The installer verifies the bundle contents, host architecture and image identity. It loads the packaged image locally, generates a private `slicer_token`, writes `.env` and waits for a successful health check. Neither Git nor a registry login, compiler or source checkout is needed. The image is also available as `image.tar.gz` for [Docker image import](https://docs.docker.com/reference/cli/docker/image/load/). Importing it alone does not configure the service.

The default network address is **127.0.0.1:8080** on the host. A physical tablet needs a reachable address as described below. If port 8080 is occupied, set `SLICER_PORT=18080` before the first installation. The local Compose project is called `mobile-slicer`. For an additional concurrent instance, use a distinct `COMPOSE_PROJECT_NAME`, port and installation directory on every invocation.

## Connect a tablet

The v0.4.2 Docker packages support layer events and large painted regions. The authenticated `GET /v1/health` response lists these capabilities under `features`. Before uploading the model, the app checks that the server supports the features used by the job. Older servers still accept ordinary slices.

- `layer_events` carries a height in units of 0.0001 mm, an event type and, for manual changes, a preview color. The engine selects an allowed command from the printer profile and checks its placement in the resulting G-code.
- `dense_facet_paint` supports a compact representation for large fills in projects and slices. Each tool can supply the original list of face/value pairs or a string with one state per triangle in mesh order. The character `0` means unpainted. Materials use `1` through `9` and `A` through `G` for slots 1 through 16. The other tools use `1` and `2`.

Use a dedicated **HTTPS** origin on the trusted LAN or VPN. Keep the service on loopback and forward to it through a host reverse proxy. The included [nginx configuration](nginx.conf.example) can be installed in the host's nginx HTTP context. Replace the example hostname and certificate paths, match the upstream port, check the configuration with `nginx -t` and apply it through the host's usual process. If using the NAS reverse proxy, forward `/v1/` intact, preserve Authorization and Content-Length, allow 256 MiB uploads, disable caching, logging of request contents and disk buffering, and leave the server source download available. The certificate must be trusted by the tablet. Restrict inbound traffic to the trusted network. Keep the plaintext port off the public internet. See [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/).

For a **temporary private LAN test** without a proxy, enter the host's private IPv4 address in `SLICER_BIND` in `.env` and rerun `sh install.sh --offline`. For example, a server bound to 192.168.1.20 on port 8080 can be tested at `http://192.168.1.20:8080`. The app requires explicit consent for HTTP. Plaintext HTTP exposes tokens, models and returned printer instructions to interception or changes. Return to loopback and HTTPS after testing. Edit `.env` on an existing installation. Shell bind and port overrides apply to initial setup.

1. Open **Settings → Slicing server**. On Android enable **Use a self-hosted slicing server**. On the independent iPad app the server also supplies the printer catalog.
2. Enter the origin, for example `https://slicer.example.org`, without a path, credentials or query. A tablet's own loopback address cannot reach a separate NAS.
3. Transfer the content of `slicer_token` privately into **Access token**. Use **Test connection**, then **Save**. Allow local network access when prompted.
4. Import a test model, slice, and review the layer preview and selected printer profile before exporting or sending the file. Only use a server you trust to create machine instructions.

The app keeps the configuration in protected device storage. **Forget server** removes the saved settings. Changing the origin requires the token again. On Android, turning the switch off and saving restores on-device slicing. A failed remote job never switches silently to a different engine.

### Dedicated LAN address and Nginx Proxy Manager

For a server with an existing Docker macvlan network, the package includes [compose.macvlan.yaml.example](compose.macvlan.yaml.example). Use a Docker Compose version that understands `!reset`. Before installation, copy the example to `compose.override.yaml` in the same directory. Edit the external network name and IPv4 address. Confirm the address is free, belongs to that network and is reserved outside the DHCP pool. The installer uses this local override if present. Treat it as trusted operator configuration because it can change every Compose setting. Keep it private and copy it when upgrading or rolling back.

Check `docker compose config` before starting. The slicer should have only the selected LAN network and no published host ports. This setup exposes the service on **HTTP port 8080 at the container address**. Host bind and port settings no longer apply. Limit LAN access to trusted devices, ideally the reverse proxy. The Docker host may be unable to reach a macvlan container directly. Use a proxy connected to that network or test from a separate LAN device. See [Docker macvlan networking](https://docs.docker.com/engine/network/drivers/macvlan/).

For Nginx Proxy Manager, set **Scheme** to `http`, **Forward Hostname / IP** to the static container IP and **Forward Port** to `8080`. Use a valid TLS certificate for the public hostname. Enable HTTPS for clients, allow uploads up to 256 MiB and disable proxy caching and buffering. Keep the bearer header intact. Use the HTTPS hostname in the app. A `GET /v1/health` request without credentials should return HTTP 401. Test the complete HTTPS route from a machine that can resolve the hostname and reach the proxy.

```sh
docker compose exec -T slicer python3 -B /opt/server/smoke_test.py --origin https://slicer.example.org
```

Replace the example with the exact HTTPS origin you control. The test sends the access token to that host.

To check the large-model path through the proxy, run the following test while the server is idle. It uploads a 20 mm cube as 1,009,200 triangles (about 35 MiB of vertices) and slices it with the stock P1S 0.4 mm nozzle profile. It verifies extrusion on all 100 layers, checks the toolpath preview and compares the packaged G-code with the standalone download. The test deletes its job and never contacts a printer.

```sh
docker compose exec -T slicer python3 -B /opt/server/smoke_test.py --dense-cube --origin https://slicer.example.org
```

## Build from source

Use the project revision matching the app and initialize the two pinned submodules. An extracted `/v1/source` archive already includes the required upstream input files. Enter its `mobile-slicer` directory and skip the Git commands in that case. The source build requires internet access, Docker BuildKit with the local Docker image store, and extra resources to compile C++.

```sh
git clone https://github.com/SvenCarstensen/Mobile-Slicer-Core.git
cd Mobile-Slicer-Core
git submodule update --init Vendor/OrcaSlicer Vendor/BambuStudio
./server/install.sh
cd server
docker compose exec -T slicer python3 -B /opt/server/smoke_test.py
```

`server/install.sh` without `--offline` builds the engine and server and starts Compose. Run `server/build.sh` alone from the repository root to build `mobile-slicer-server:local` without starting it. Set `BUILD_JOBS=2` to lower peak build memory. Build on a native machine when possible. The installer uses a non-root identity inside the container. A host installation started by root uses container UID and GID 10001.

### Package an offline release

Run with Python 3.10 or later in the project root. [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/) require a builder that supports the target, either natively or under emulation.

```sh
python3 -B server/package.py --platform linux/amd64
```

This builds both images and writes the versioned deployment tar and SHA-256 file under `Artifacts/docker/`. Use `--output DIRECTORY` for another destination. Existing release files are preserved. For an ARM server, build with `--platform linux/arm64`. An explicit `SLICER_PLATFORM=linux/amd64` permits running the x86-64 package on an emulator for testing. A native Intel or AMD host needs no override. The build script `server/build.sh` and packager `server/package.py` are available in the server source archive.

## Operation

Run Compose from the installed directory containing `compose.yaml` and `.env`. In a source checkout this is `server/`.

```sh
docker compose ps
docker compose logs --tail 50 slicer
docker compose down
docker compose up -d --no-build --pull never --wait
```

- **Update or roll back.** Finish jobs and stop the old deployment with `docker compose down`. Keep that directory intact. Verify and unpack the new release into a separate directory. Privately copy `.env` and `slicer_token` there. If you use `compose.override.yaml`, copy it too. Then run `sh install.sh --offline` from the new directory. Repeat the smoke test before reconnecting the tablets. For rollback, stop the new deployment and rerun the previous installer in its original directory. For source installations use `sh install.sh` after selecting the desired Git revision and updating its submodules.
- **Rotate access.** Stop the service and replace the token privately using `(umask 077; openssl rand -hex 32 > slicer_token.new && mv slicer_token.new slicer_token)`. Rerun the installer and update each tablet. Keep the directory, token and settings private. Do not copy them into a deployment package.
- **Troubleshooting.** Check free memory, the selected architecture and port, file ownership, health and service logs. A 401 response from `/v1/health` without a token is expected. Check host port mapping and reverse-proxy limits when the in-container test passes but the app cannot connect. For older NAS Compose versions that lack the required flags, update the Compose plugin.
- **Remove.** Run `docker compose down` and retire the private token and settings when they are no longer needed. Images and release archives stay on the host.

One shared token grants access to the whole service. Keep it within one trust domain. A separate worker processes each job. The Compose service has a read-only root filesystem, a 2 GiB temporary filesystem, a 4 GiB memory limit, a 192-process limit and bounded logs. It drops Linux capabilities. One job can run at a time. Individual inputs are limited to 100 MiB, metadata to 32 MiB, total upload and total output files to 256 MiB each, and job execution to 15 minutes. The client requests deletion on completion or cancellation. Abandoned results expire after 15 minutes. Restarts discard active jobs and their temporary storage.

The v0.4.2 Docker packages accept up to 2,097,150 triangles per slicing job, matching the mobile project limit. Earlier images may reject a mesh above 600,000 triangles on import or above one million on slicing even if the mobile client can display it. The mobile performance notice starting at 500,000 triangles requires no server configuration.

## Protocol and source

Protocol v1 uses bearer authentication. `GET /v1/health` reports protocol and engine version. `GET /v1/assets/<name>.json` serves printer presets, field identifiers and translations. The independent app verifies the field list against the digest generated by `scripts/prepare_profile_fields.py`. Regenerate and review both outputs together when updating the engine. `POST /v1/jobs` accepts a length-delimited binary request (four-byte big-endian metadata size, UTF-8 JSON with request and file manifest, then consecutive file bytes). Poll `GET /v1/jobs/<id>`, retrieve `GET /v1/jobs/<id>/files/<name>`, and send `DELETE /v1/jobs/<id>` to cancel or clean up. See `server/protocol.py` in the source archive for supported operations and size checks. Run `python3 -B -m unittest discover -s server/tests` with a C compiler for protocol tests.

The service and engine integration use [GNU AGPL version 3](LICENSE). Upstream licenses and notices remain in effect. **[Section 13](https://www.gnu.org/licenses/agpl-3.0.html#section13) requires a source offer for remote users of a modified program.** The app displays the source address in server settings. The public endpoint `GET /v1/source` provides the source archive built into this image without a token. Keep that route available to every user. When modifying the server, update the source inclusion lists for any new files, rebuild both images from the same clean sources, and verify the archive matches what you run. Never put secrets, private projects or personal profiles in the build inputs.

The source archive includes the profile and translation generators, their upstream profile JSON and gettext inputs, and the generated JSON served by the image. From the extracted `mobile-slicer` directory, run `python3 -B -m server.regenerate_assets` to regenerate the catalogs and field identifiers using the upstream revisions recorded in `app/assets/profiles/sources.json`. This command also refreshes the generated filament ID table and Dart data files. The Docker build generates its own server catalog from the allowlisted inputs and verifies that the field list and filament ID table match the release inputs.
