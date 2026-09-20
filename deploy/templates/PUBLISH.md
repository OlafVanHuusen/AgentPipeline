# Mini projects in SurfaceDump

This repository holds small things that do not deserve a repository of their own: a one-page tool, a demo, a canary. Each lives in `apps/<slug>/`, is built by this repository's own workflow, and is deployed by the Surface.

**If an issue asks you to publish an existing repository, this file is not what you want.** That work happens in the repository being published — it gets its own `Dockerfile`, image workflow and `surfacedump.json` by pull request there, and nothing is ever copied into this one. The controller hands the agent the full instructions for that.

## What the Surface does, so you do not build it

- Pulls one image and runs exactly one container per app, as Compose project `sd-<slug>`.
- **Writes the Compose file itself** from your manifest: the loopback-only host binding, the restart policy, the log caps, the memory limit, the env file and the volume mounts.
- **Assigns the host port** from its reserved range, 8100–8199, and keeps it stable. Do not choose one.
- Creates the app's volume directories on the host.
- Reads secret values from `~/.config/surfacedump/<slug>.env`, which only the owner writes. **No value ever goes in this repository.** An app with an unset secret is not started at all and claims no port.
- Polls the health path after starting, and rolls back to the last working image if it never answers.
- **Puts every open pull request on its own URL**, at `https://pr-<number>-<slug>.clicque.de`, and takes it down when the pull request is merged or closed. A preview runs with the app's values from the host but with its own empty data directories.

## Steps

1. **Pick the slug.** Lowercase letters, digits and dashes, at most 32 characters. It becomes the directory, the Compose project, the image name and the subdomain.

2. **Write the app** in `apps/<slug>/`. It must serve HTTP on port **8080** inside the container; `PORT=8080` is set for you.

3. **Write `apps/<slug>/Dockerfile`.** Small base image, non-root where the app does not need root. An app that runs a stock public image instead (like the `probe` canary) has no Dockerfile and simply names that image in its manifest.

4. **Write `apps/<slug>/app.json`:**

   ```json
   {
     "slug": "tetris",
     "image": "ghcr.io/olafvanhuusen/sd-tetris:latest",
     "health": "/",
     "enabled": true
   }
   ```

   Optional fields, all of them documented in one place because getting them wrong is the usual way a deploy fails:

   - `health_timeout` — seconds to wait for the health path, 10 to 900. The default is 90. **Raise it** if the first start seeds a volume, fetches data or runs a migration, or the deployer will tear down a container that was working.
   - `env` — plain configuration, `{"NAME": "value"}`. Never a secret, never a placeholder shaped like one.
   - `secrets` — names only, `["SESSION_KEY"]`, of values the app reads from the environment and that must stay private. Only list what it genuinely cannot run without. Read the app's own source for the real variable names.
   - `volumes` — `{"data": "/app/data"}`, a name for each directory the app must keep between deployments mapped to its path inside the container: a database file, uploads, a cache. Never commit the data.
   - `memory` — a Compose memory limit; `512M` unless the app plainly needs more.
   - `port` — only to pin a specific port, which is almost never wanted.
   - `preview` — omit it. It defaults to true. Set it to `false` only if running an unmerged branch with this app's real values would be wrong.

5. **Do not write a `compose.yml`.** The deployer generates one. An app with unusual needs may keep its own file, in which case that file wins and it must bind loopback only, on port 8080 inside the container — but reach for that last.

6. **Check what you can, and say what you could not.** You cannot build the image or run the app: agent jobs have no Docker access. Read the Dockerfile against the app's real start command, confirm the listen port, confirm the manifest is valid JSON, and say plainly in the pull request which parts are unverified. Do not claim it works.

7. **Open the pull request.** Body: what the app is, the slug, which values the owner must set, what you verified, what you could not.

## After the merge

This repository's `publish` workflow builds every changed app under `apps/` and pushes `ghcr.io/olafvanhuusen/sd-<slug>`. The deployer picks it up within about five minutes, assigns a port, brings the stack up, waits for the health check, and reports where it is.

The owner then adds one public hostname in Cloudflare Zero Trust — Networks → Tunnels → the existing tunnel → Public Hostname → Add, subdomain `<slug>`, domain `clicque.de`, service `HTTP → localhost:<port>` — and the app is reachable at `https://<slug>.clicque.de`. Nothing is reachable from outside until they do.

## Rules

- Never modify another app's directory.
- Never write a secret value, or anything shaped like one, into this repository. Declare the name.
- Never commit an app's data. Declare a volume name.
- Never run `docker`, never deploy, never merge.
- If an app needs a separate database server, a second long-running service, or anything beyond one container plus environment variables and host directories, say so in the pull request instead of inventing infrastructure.
