# Next steps — execution detail

Rewritten 2026-09-19, and updated the same evening after **the first real deploy**: the ghcr token
went in, MoodSwings#4 was merged, and `moodswings` came up on the Surface. Everything here is either
verified on the Surface or explicitly marked as unverified.

Read [TODO.md](TODO.md) first for *why* each piece exists. This file is *how*, and what is left.

**Picking this up in a fresh session?** The owner's queue and the deployer are both running. The one
thing waiting on a human is the Cloudflare hostname in **What is left**, item 1. Two bugs that only
a real deploy could expose were found and fixed in the same sitting; see **The first deploy** below
before changing anything in `deployctl.py`.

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
python3 -m unittest discover -s tests   # 120 tests, all passing as of 2026-09-19
bash scripts/install-user.sh            # agentctl + worker, poll and doctor units
bash scripts/install-deployer.sh        # deployctl + deployer units
```

The agentctl tests import `fcntl`, so they only run on the server; the deployctl tests run anywhere.
The source of truth is `OlafVanHuusen/remoteClaudeCode` on `main`. The server was last synced from
it on 2026-09-19 at 13:40 CEST, with **120 tests passing there**.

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
systemctl --user enable --now surfacedump-deployer.timer   # app reconcile, 5 min      ENABLED
```

All four are on. The deployer timer was the last one, enabled 2026-09-19 once the token existed and
the first app was healthy; before that it would have retried a known-failing pull every five minutes.
A reconcile that finds nothing to do costs about 1.4 s of CPU.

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
| **The first real deploy** | MoodSwings#4 merged 11:25 UTC → its Action built `ghcr.io/olafvanhuusen/moodswings` in 1 min → `deployctl sync` pulled it, assigned **8101**, created both volumes, wrote the Compose file, and it answered its health check. `sha256:4b59a26a7d91`, `HTTP 200`, 0 restarts, 30 MiB of its 512 MiB limit |
| The first-start volume seed | the entrypoint scraped 134 cards (8 MB) and wrote `cards.json` and `app.db` into `~/.local/share/surfacedump-data/moodswings/`, well inside the `health_timeout: 600` the agent chose for itself |
| The rollback path is still unproven, but the ownership handover is not | the container drops to `node` (uid 1000) and chowns its mounts, so on the host the volumes belong to `neo`; the deployer now tolerates that (see below) |
| The "it is up" comment | one comment on [MoodSwings#3](https://github.com/OlafVanHuusen/MoodSwings/issues/3), with port 8101 and the exact Cloudflare click-path, posted once and not repeated on later reconciles |
| `agentctl doctor` fully green | all ten checks `ok` after the deploy, including the deployer timer and all three apps |
| The ghcr token | `docker pull` of a private package works as `claudedev`; agent jobs still cannot reach it |
| The schema migrations | ran on the live queue; historical jobs survived intact |

### Not proven

- **The rollback path.** A healthy deploy and a hard failure (`hello`, whose image did not exist) both
  ran, but no app has ever gone *unhealthy after a previously working digest*, which is the branch that
  re-ups the old image. Still unit-tested only.
- **A second push to a deployed app.** `moodswings` has been deployed once. The "new digest → recreate
  the stack, keep the volumes" path has not run against Docker, and it is the path that matters for
  every later change to a published app. Worth testing deliberately: item 2 below.
- **Nothing is publicly reachable.** No Cloudflare hostname has been added, so no managed app has ever
  been served through the tunnel.
- The three-round cap and the ping have unit coverage; a real third `NO-GO` has not happened.
- The usage-limit resume path has unit coverage on both agents but has never met a real rate limit.
- No CI gating: a pull request is reported ready without any required check having passed.

---

## The first deploy, 2026-09-19 — and the two bugs it exposed

Sequence, all of it on the Surface: `docker login` confirmed, MoodSwings#4 merged at 11:25 UTC, the
repository's own Action built the image in one minute, `deployctl check` listed `moodswings` from
`OlafVanHuusen/MoodSwings`, and `deployctl sync` deployed it — port 8101, both volumes created, health
check answered, one comment on the issue. Then the deployer timer went on.

**Neither of the two bugs below could have been found without a real deploy.** Both are fixed,
installed on the Surface, and covered by tests.

**1. The deployer could not see `gh` under systemd.** `~/.local/bin/agentctl` execs through
`agent-env.sh`, which prepends `~/.local/bin` to `PATH`; the `deployctl` wrapper called `python3`
directly. The systemd user manager's `PATH` has no `~/.local/bin`, so every timer-driven reconcile
answered `skipped OlafVanHuusen/MoodSwings: could not read surfacedump.json on main ([Errno 2] No such
file or directory: 'gh')` and left the stack alone. Manual runs worked, because a login shell has the
right `PATH` — so the failure was invisible from the command line and total from the timer: **no app
declared by its own repository could ever have been updated.** The wrapper now exports `PATH` itself,
in `scripts/install-deployer.sh`.

**2. Every reconcile after a successful first start crashed.** `ensure_volumes` chmodded each volume
to `0777` unconditionally. MoodSwings' entrypoint chowns its mounts to the uid it drops to, so from the
second reconcile on the directory belonged to another account and `chmod` was `EPERM` — an uncaught
`PermissionError`, thrown before any other app was even looked at. The loop was dead for every app.
`set_mode` now skips a directory whose mode is already right, leaves a directory another uid has taken
over alone, and raises `RuntimeError` only for a mode this account could have fixed and did not; `sync`
also catches `OSError` now, so no filesystem surprise in one app can end the reconcile.

**`hello` was never the token.** Its pull failed with `not found`, not `denied`:
`ghcr.io/olafvanhuusen/sd-hello` had never been pushed. SurfaceDump's `publish` workflow had run
exactly once, on the push that created `main`, where `github.event.before` is all zeros; `git diff`
answered `fatal: bad object 0000000`, a `|| true` swallowed it, and the run went green having built
nothing. `gh workflow run publish.yml` built it in 38 s and the next reconcile brought it up on 8100.
`deploy/templates/publish.yml` here now handles the branch-creating push explicitly — but **the live
copy in SurfaceDump has diverged** from this template (it grew a Dockerfile filter and the `|| true`)
and still has the defect. See item 4.

---

## What is left, in priority order

### 1. Add the Cloudflare hostname — only the owner can do this

Everything else in the publish chain now runs by itself. `moodswings` is up and answering on the
Surface, and the last step is one entry in the dashboard, exactly as the deployer's comment on
[MoodSwings#3](https://github.com/OlafVanHuusen/MoodSwings/issues/3) says:

> Cloudflare Zero Trust → Networks → Tunnels → your tunnel → Public Hostname → Add
> Subdomain `moodswings`, Domain `clicque.de`, Service `HTTP` → `localhost:8101`

Until that exists the app is reachable only on the Surface itself, at `http://127.0.0.1:8101`. That
click is the real exposure gate, which is why an agent bringing a container up on loopback is
acceptable.

**Done, 2026-09-19 (was the two blocking owner steps):**

- the classic PAT with `read:packages` only is in `~/.docker/config.json` for `claudedev`, and a
  private pull works;
- [MoodSwings#4](https://github.com/OlafVanHuusen/MoodSwings/pull/4) is merged, its Action built the
  image, and the deployer picked it up.

---

### 2. Test an update to a deployed app

The one deploy path nobody has watched, and the one that matters for every later change to a published
app. A first deploy and a hard pull failure have both run; **redeploying over a running stack has
not.** Doing it on purpose, while there is attention to spare, beats finding out during the three weeks
away.

It needs a real content change on `OlafVanHuusen/MoodSwings` `main` — a rebuild of identical sources
gives the same digest, and the deployer would correctly answer `already current` without exercising
anything. A one-line change is enough. That is a commit in a different repository, so it waits on the
owner's word; the tidiest version is an `agent-ready` issue, which tests the queue and the deployer in
one go.

Then watch, in order:

1. The repository's own Action pushes a **new digest** to `ghcr.io/olafvanhuusen/moodswings:latest`.
2. Within five minutes `deployctl status` reports the new digest and `HTTP 200`, and the journal line
   is `moodswings: deployed <digest>`, not `already current`.
3. **The volumes survived.** `~/.local/share/surfacedump-data/moodswings/data/app.db` and the 134 card
   files are still there, with the same mtimes — the container must not re-scrape. This is the point of
   the whole exercise: a redeploy that quietly wipes state would be the worst kind of bug to discover
   in three weeks' time.
4. **The port did not move** (8101), so the Cloudflare hostname keeps working.
5. **No second comment** on MoodSwings#3. The `announced` flag in `state.json` should suppress it.
6. `docker inspect` shows a fresh container, `restarts=0`, and the old one gone
   (`--remove-orphans`).

The rollback branch is still untested after that, and testing it honestly means deploying an image that
fails its health check on purpose. Worth doing in the same sitting on a throwaway app rather than on
`moodswings`: with a previous working digest recorded, the deployer should re-up the old image and say
so, and `hello` is the natural candidate.

### 3. Set the values for any app that waits on them

`deployctl secrets <slug>` lists which names are set and which are missing, without printing a value.
`deployctl secrets <slug> NAME=value` sets one. An app with an unset secret is **not started** and
claims no port, so this is safe to leave until convenient — but `agentctl doctor` will keep reporting
it, which is the intent.

### 4. Controller-level memory — TODO item 1, still not built

`~/.local/share/remote-agents/state/<repo-slug>/notes.md`, written only by the controller from job
outcomes, hard-capped at ~100 lines with the oldest dropped, injected into every prompt for that
repository under a clear "previous runs" heading. Lowest priority: the repair loop already feeds the
reviewer's findings straight back into the author's live session, which was most of the point.

### 5. Smaller things worth doing

- **`agent-doctor.timer` is installed but disabled,** so the daily 07:30 health report is not being
  posted. It is the owner's only passive signal while away — a day with no comment is itself the
  signal — and enabling it is `systemctl --user enable --now agent-doctor.timer`. It starts commenting
  daily on the health issue in SurfaceDump, so it is the owner's call rather than something to switch
  on quietly.
- **Rotate the cloudflared tunnel token** (TODO item 0).
- **A label for reviewing an existing pull request.** Today a review is queued automatically for a
  pull request the queue itself opened, or by hand with
  `agentctl enqueue REPO N --kind review --parent <job>`. There is no `agent-review` label.
- **`agentctl doctor` does not check the tunnel.** Whether `clicque.de` actually answers would need an
  external probe.
- **SurfaceDump's live `publish.yml` has diverged from `deploy/templates/publish.yml`,** and its copy
  still treats a failed `git diff` as "nothing to build" (`|| true`). It only misfires on a push that
  creates the branch, which has already happened once and cost `hello` its image, so this is cleanup
  rather than a live risk. The fix is in the template here; copying it over means a commit in
  SurfaceDump, which is a different repository and so needs the owner's word first.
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
