# Next steps — execution detail

Rewritten 2026-09-19, after the publish flow was redesigned and steps A, B and C were built and run
on real work. Everything here is either verified on the Surface or explicitly marked as unverified.

Read [TODO.md](TODO.md) first for *why* each piece exists. This file is *how*, and what is left.

**Picking this up in a fresh session?** Jump to **PICKUP POINT** below. It is the next actual piece of
work, it needs no context beyond that section, and it waits only on the owner creating one token and
merging one pull request.

**Deadline context:** the owner leaves Monday 2026-09-21 for three weeks, with remote SSH access but
limited attention. The queue runs unattended: intake every 10 minutes, one job at a time, a bounded
repair loop, and a daily health report on GitHub. `agentctl pause` and the timers are the master
switches.

---

## 0. Current state — verified facts

### Hosts and accounts

| Thing | Value |
| --- | --- |
| Server | `surface`, Ubuntu 24.04.4, LAN `192.168.2.148`, Tailscale `100.64.113.23` |
| Agent account | `claudedev` (in `docker`, no sudo). Admin account is `neo`. |
| SSH from Windows | `ssh -o BatchMode=yes -o IdentityAgent=none -o IdentitiesOnly=yes -i C:/Users/lclic/.ssh/id_ed25519_surface_dev claudedev@192.168.2.148` |
| Claude login | `claude.ai`, **Pro**, `<claude-account-email>` — a *different* account from the owner's local Claude Code login, so server jobs do not consume their personal quota |
| Codex login | ChatGPT, `gpt-6-astra` (= `/model astra`), effort `medium` |
| GitHub | `gh` as `OlafVanHuusen`, scopes `gist, read:org, repo, workflow` — **no `read:packages`** |
| Domain | `clicque.de`, apps at `<slug>.clicque.de` |
| Disk | ~38 GB free on `/` |
| RAM | 7.6 GB total, swap in use; one agent job at a time |

### Installed layout on the server

```
~/.local/src/remote-agents/          source, synced by tar over ssh from the Windows repo
~/.local/lib/remote-agents/          installed agentctl.py, deployctl.py, agent-env.sh
~/.local/bin/{agentctl,deployctl,codex,claude,gh,tmux}
~/.local/share/remote-agents/        queue.sqlite3, repositories.json, repos/, worktrees/, runs/
~/.local/share/surfacedump-deploy/   registry.json, state.json, repo/ (SurfaceDump), generated/
~/.local/share/surfacedump-data/     per-app persistent volumes, <slug>/<name>/
~/.config/surfacedump/               per-app <slug>.env, mode 600, values only, never in git
~/.config/systemd/user/              agent-{worker,poll,doctor}.{service,timer},
                                     surfacedump-deployer.{service,timer}
```

Install, both idempotent, both run for every change:

```bash
cd ~/.local/src/remote-agents
python3 -m unittest discover -s tests   # 118 tests, all passing as of 2026-09-19
bash scripts/install-user.sh            # agentctl + worker, poll and doctor units
bash scripts/install-deployer.sh        # deployctl + deployer units
```

The agentctl tests import `fcntl`, so they only run on the server; the deployctl tests run anywhere.
The source of truth is `OlafVanHuusen/remoteClaudeCode` on `main`, committed as `00a85fc`.

Sync from Windows, including the CRLF strip that breaks shebangs and heredocs if skipped:

```bash
tar czf - agentctl.py deployctl.py scripts services tests deploy \
  | ssh <surface> 'tar xzf - -C ~/.local/src/remote-agents && cd ~/.local/src/remote-agents \
      && find . -type f -exec sed -i "s/\r$//" {} +'
```

### Timers

```bash
systemctl --user enable --now agent-poll.timer             # intake, every 10 min      ENABLED
systemctl --user enable --now agent-worker.timer           # one job at a time         ENABLED
systemctl --user enable --now agent-doctor.timer           # daily 07:30 report        installed
systemctl --user enable --now surfacedump-deployer.timer   # app reconcile, 5 min      DISABLED
```

The deployer timer is deliberately off: without the ghcr token every pull of a private image fails, so
it would retry a known failure every five minutes. Enable it in the same sitting as the
`docker login` in section 1.

### Host quirks that cost time to discover

- **Codex cannot use its own sandbox here.** `kernel.apparmor_restrict_unprivileged_userns=1` blocks
  the user namespaces bubblewrap needs, so every bwrap-backed mode dies with
  `bwrap: setting up uid map: Permission denied`, reviews included. Every repository is therefore
  registered with `codex_sandbox: danger-full-access`, the only bwrap-free mode. The alternative,
  which restores the sandbox everywhere, is one command as `neo`:
  `echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/60-codex-userns.conf && sudo sysctl --system`.
- **`systemctl --user is-active` returns exit 3 for a `Type=oneshot` unit that is running** (state
  `activating`). Poll the job row via `agentctl jobs`, never the unit state.
- **`rm` and `mv` are blocked for agent jobs.** A real run hit this and used `find -delete`.
- **Ports in use:** 22, 139, 445, 3000 (rps-frontend), 8001 + 8081 (unstable-unicorns), 8080
  (rps-backend, bound `0.0.0.0`). Managed apps use **8100–8199**, loopback only, and the deployer
  assigns them.
- **cloudflared** is a token-run (dashboard-managed) tunnel, so public hostnames are added in the
  Zero Trust UI, not in a file on the host. The token sits in the process command line, readable by
  any local user — **rotating it is still outstanding** (TODO item 0).

---

## How the pieces fit

```
issue labelled agent-ready / agent-publish
        │  agent-poll.timer, every 10 min, one gh search per label over all 37 repositories
        ▼
agentctl poll ── registers an unknown repository on its DETECTED default branch
        │        dedupes on the issue itself; drops its own queued jobs whose label went away
        ▼
queue row in ~/.local/share/remote-agents/queue.sqlite3
        │  agent-worker.timer, every 10 min, one job at a time behind a flock
        ▼
agentctl work-once ── git worktree of the working repository on agent/<kind>-…-<jobid>
        │             one headless agent turn: claude -p … / codex exec …
        │             API keys stripped, DOCKER_HOST dead, 1800 s, 3 GB, 1 CPU
        ▼
       ┌──────────────── agent-ready ────────────────┐   ┌──── agent-publish ────┐
       │ pull request in that repository             │   │ pull request in the    │
       │        ▼                                    │   │ repository being       │
       │ review job for the OTHER provider           │   │ published: Dockerfile, │
       │   GO / unclear → phase=approved, owner merges│   │ image workflow,        │
       │   NO-GO → same worktree, author's session    │   │ surfacedump.json       │
       │           resumed with the findings, pushes  │   │        ▼               │
       │           the same branch, re-reviewed       │   │ deployctl register,    │
       │           3rd NO-GO → blocked + @mention     │   │ comment on the issue   │
       └─────────────────────────────────────────────┘   └───────────────────────┘
        ▼                                                          ▼
owner merges                                              owner merges → the repo's
                                                          own Action builds the image
        ▼                                                          ▼
surfacedump-deployer.timer, every 5 min ── deployctl sync
        reads apps/*/app.json in SurfaceDump (mini projects) AND surfacedump.json from
        every registered repository's default branch; assigns a port in 8100-8199;
        creates ~/.config/surfacedump/<slug>.env and ~/.local/share/surfacedump-data/<slug>/…;
        writes the Compose file itself; waits for the health path; rolls back on failure;
        comments on the original issue with the port and the Cloudflare step
        ▼
owner adds one public hostname in the Zero Trust dashboard. Nothing is reachable until then.
```

---

## What is proven, on the real subscriptions

Every line was run on the Surface on 2026-09-19.

| Path | Evidence |
| --- | --- |
| Label intake across all repositories | one poll found `agent-publish` on MoodSwings#3 and aoc_utils#1 and `agent-ready` on aoc_utils#2, and queued all three |
| Auto-registration of an unknown repository | `SurfaceDump` (`main`), `aoc_utils` (**`master`**, detected not guessed), `MoodSwings` (`main`) |
| `agent-ready` end to end | aoc_utils#2 → [aoc_utils#3](https://github.com/OlafVanHuusen/aoc_utils/pull/3) |
| Automatic review by the other provider | Codex reviewed that pull request and returned `NO-GO` with two findings, each with a file and line |
| The repair loop, complete | the findings were published as a PR comment, the ticket requeued as `phase=repair`, the author's **own session resumed**, a second commit pushed to the **same branch**, the old review marked `stale`, a fresh review queued for the new head — and it returned **`GO`**. One pull request throughout. |
| The three-round cap and the ping | unit-tested; a real third `NO-GO` has not happened |
| `agentctl doctor` | ran green on both logins, the token and its scopes, disk and the enabled timers, and correctly failed on the disabled deployer timer and on `hello` being unhealthy |
| The publish flow, as redesigned | MoodSwings#3 → [MoodSwings#4](https://github.com/OlafVanHuusen/MoodSwings/pull/4): five files in the repository being published (`Dockerfile`, `.github/workflows/surfacedump-image.yml`, `docker-entrypoint.sh`, `surfacedump.json`, `CLOUDFLARE.md`), nothing vendored, the repository registered with the deployer, the issue answered |
| The agent choosing its own health deadline | that manifest sets `health_timeout: 600` for the first-start scrape, unprompted — the exact failure that would otherwise roll back a working container |
| The refusal path | aoc_utils#1 → no commits, no pull request, and [an explanation on the issue](https://github.com/OlafVanHuusen/aoc_utils/issues/1) that the repository is a Ruby gem; the deployer registry untouched |
| No attribution | the MoodSwings commits carry no `Co-Authored-By` trailer |
| The schema migrations | ran on the live queue; historical jobs survived intact |

### Not proven

- **Nothing has deployed yet.** The generated Compose file, the port assignment, the volume creation
  and the "it is up" comment have never run against Docker, because of section 1. This is the single
  biggest gap, and everything else below is small next to it.
- **No image has been built yet either.** The generated workflow reads correctly — it pushes to
  `ghcr.io/olafvanhuusen/moodswings`, which matches the repository name so the package auto-links and
  `GITHUB_TOKEN` can push it — but it has never run. The `better-sqlite3` native build is the most
  likely snag, and it will fail visibly in the Actions log if it does.
- The three-round cap and the ping have unit coverage; a real third `NO-GO` has not happened.
- The usage-limit resume path has unit coverage on both agents but has never met a real rate limit.
- No CI gating: a pull request is reported ready without any required check having passed.

---

## What is left, in priority order

### 1. Only the owner can do these two

**1a. A token so the Surface can pull a private image.** github.com → Settings → Developer settings
→ **Personal access tokens → Tokens (classic)** → *Generate new token (classic)*, note `surface ghcr
read`, tick **`read:packages` only**, generate, then as `claudedev`:

```bash
echo '<TOKEN>' | docker login ghcr.io -u OlafVanHuusen --password-stdin
```

It persists in `~/.docker/config.json` across reboots, and no agent job can reach it.

**1b. Merge the publish pull request.**
[MoodSwings#4](https://github.com/OlafVanHuusen/MoodSwings/pull/4) is the first. The merge is the
deploy trigger: the repository's own Action builds `ghcr.io/olafvanhuusen/moodswings` and the manifest
lands on `main`, where the deployer reads it.

Order does not matter between them: the image build uses GitHub's own `GITHUB_TOKEN`, and only the
Surface's *pull* needs 1a.

---

## PICKUP POINT: bring the deployer up, once 1a and 1b are done

**Everything from here is on the Surface over SSH, and an assistant session can do all of it.** The
owner's part is finished after 1a and 1b. Starting a fresh chat with roughly *"the ghcr token is in and
MoodSwings#4 is merged — bring the deployer up and watch the first deploy"* is enough; this section is
the instruction.

```bash
docker login ghcr.io                                                  # 1a landed if it does not prompt
gh pr view 4 --repo OlafVanHuusen/MoodSwings --json state,mergedAt     # 1b landed?
gh run list --repo OlafVanHuusen/MoodSwings --limit 3                  # did the image build?

deployctl check     # moodswings should now appear from OlafVanHuusen/MoodSwings, not as a `wait` line
deployctl sync      # once, in the foreground. MINUTES, not seconds - see below.
systemctl --user enable --now surfacedump-deployer.timer
```

`deployctl sync` blocks for as long as the health check takes. MoodSwings' manifest sets
`health_timeout: 600` because its entrypoint scrapes roughly 130 cards and images into its volume on
the very first start, so budget up to ten minutes and do not mistake a slow first run for a hang. Watch
it from a second connection with `deployctl status` rather than interrupting it.

Then verify, in this order — each step rules out a different way the new code could be wrong, and
**none of it has ever run against Docker**:

1. **The image was pullable at all.** A `denied` from `sync` means 1a did not take effect for this
   package; check `docker pull ghcr.io/olafvanhuusen/moodswings:latest` by hand.
2. **The generated Compose file** at
   `~/.local/share/surfacedump-deploy/generated/moodswings/compose.yml`: binds `127.0.0.1` only, names
   the project `sd-moodswings`, mounts `${SD_DATA}/data:/app/data` and
   `${SD_DATA}/cards:/app/public/cards`, and carries `COOKIE_SECURE` / `TRUST_PROXY` from the
   manifest's `env`.
3. **The volumes exist and the container could write them.**
   `ls -la ~/.local/share/surfacedump-data/moodswings/` shows `data/` and `cards/`, and after a
   successful first start `data/` holds the scraped card data and `app.db`. The container drops to the
   `node` user via gosu, so a permission error here is the thing to look for.
4. **The port** is inside 8100-8199, recorded in `deployctl status`, and
   `curl -sI http://127.0.0.1:<port>/` answers.
5. **The owner was told.** The deployer should have commented on
   [MoodSwings#3](https://github.com/OlafVanHuusen/MoodSwings/issues/3) exactly once, with the assigned
   port and the Cloudflare click-path. That comment is the only thing that tells the owner what to do
   next, so if it is missing, find out why before anything else.
6. **`agentctl doctor` goes green.** Both of its current failures — the disabled deployer timer and
   `hello` being unhealthy — are the same missing token, so both should clear in this sitting.

If the health check fails the deployer rolls back to the last working digest or stops the stack; it
never leaves a broken container running. `docker compose -p sd-moodswings logs` holds the reason, and
the likeliest reasons are the first-start scrape failing against moodiest.app or the `better-sqlite3`
native module.

**The last step is the owner's again:** add the public hostname in Cloudflare Zero Trust exactly as
that comment says. Nothing is reachable from outside until they do.

---

### 2. Set the values for any app that waits on them

`deployctl secrets <slug>` lists which names are set and which are missing, without printing a value.
`deployctl secrets <slug> NAME=value` sets one. An app with an unset secret is **not started** and
claims no port, so this is safe to leave until convenient — but `agentctl doctor` will keep reporting
it, which is the intent.

### 3. Controller-level memory — TODO item 1, still not built

`~/.local/share/remote-agents/state/<repo-slug>/notes.md`, written only by the controller from job
outcomes, hard-capped at ~100 lines with the oldest dropped, injected into every prompt for that
repository under a clear "previous runs" heading. Lowest priority: the repair loop already feeds the
reviewer's findings straight back into the author's live session, which was most of the point.

### 4. Smaller things worth doing

- **Rotate the cloudflared tunnel token** (TODO item 0).
- **A label for reviewing an existing pull request.** Today a review is queued automatically for a
  pull request the queue itself opened, or by hand with
  `agentctl enqueue REPO N --kind review --parent <job>`. There is no `agent-review` label.
- **`agentctl doctor` does not check the tunnel.** Whether `clicque.de` actually answers would need an
  external probe.
- **The review diff limit is still a hard failure.** `MAX_DIFF` is 180 000 characters and a pull
  request over it blocks its review. That was hit once by the old vendoring flow, which no longer
  exists; a genuinely large `agent-ready` pull request would still hit it. Narrowing the diff to a
  reviewable subset was designed and then dropped as unnecessary complexity once vendoring went away.

---

## Working agreements

- **Ask, do not assume.** Stated explicitly by the owner on 2026-09-19, and again when the publish
  design was reconsidered. Batch open questions into one round, do the independent work while
  waiting, and always ask before an action that is hard to reverse or touches a repository outside the
  one being worked on.
- **No agent signs its work.** Every task prompt forbids a `Co-Authored-By` trailer, a "Generated
  with" line, or any model or tool name in a commit, a pull request or a comment. Both CLIs add one by
  default, which is why it has to be said explicitly.
- Source of truth is the Windows repo. `PUBLISH.md`, `AGENTS.md` and `CLAUDE.md` are also committed on
  SurfaceDump `main`, where the agents read them; `deploy/templates/PUBLISH.md` here is the copy that
  gets pushed there.
- Never claim something works that has not been run. The distinction between "unit tested" and
  "proven on the real subscription" has mattered repeatedly, which is why this file keeps two lists.
