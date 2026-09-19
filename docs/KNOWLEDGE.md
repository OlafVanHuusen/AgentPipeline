# Knowledge — the Surface agent system

Everything worth knowing that is not obvious from the code. Commands live in
[OPERATIONS.md](OPERATIONS.md). Last verified 2026-09-19.

A labelled GitHub issue becomes a pull request written by one agent, reviewed by the other, merged by
the owner, and — for apps — built into an image and deployed on the Surface. The owner's only manual
steps are writing the issue, merging, and adding a Cloudflare hostname once per app.

## Hosts and accounts

| Thing | Value |
| --- | --- |
| Server | `surface`, Ubuntu 24.04.4, LAN `192.168.2.148`, Tailscale `100.64.113.23` |
| Agent account | `claudedev`, in `docker`, **no sudo**. Admin account is `neo`. |
| SSH from Windows | `ssh -o BatchMode=yes -o IdentityAgent=none -o IdentitiesOnly=yes -i C:/Users/lclic/.ssh/id_ed25519_surface_dev claudedev@192.168.2.148` |
| Claude login | claude.ai **Pro**, `<claude-account-email>` — deliberately a *different* account from the owner's own Claude Code login, so server jobs never eat their personal quota |
| Codex login | ChatGPT, model `gpt-6-astra` (= `/model astra`), reasoning effort `medium` |
| GitHub | `gh` as `OlafVanHuusen`; scopes `gist, read:org, repo, workflow` — `repo` already covers reading comments and writing reactions, so the command channel needed no new scope. A separate classic PAT with **only** `read:packages` sits in `~/.docker/config.json` for pulling private images |
| Domain | `clicque.de`; managed apps at `<slug>.clicque.de` |
| Resources | 7.6 GB RAM with swap in use, ~38 GB free. **One agent job at a time**, by design |

## Layout on the server

```
~/.local/src/remote-agents/      source, synced by tar over ssh from the Windows repo
~/.local/lib/remote-agents/      installed agentctl.py, deployctl.py, agent-env.sh
~/.local/bin/                    agentctl, deployctl, codex, claude, gh, tmux
~/.local/share/remote-agents/    queue.sqlite3, repositories.json, repos/, worktrees/, runs/
~/.local/share/surfacedump-deploy/   registry.json, state.json, generated Compose files
~/.local/share/surfacedump-data/     per-app volumes, <slug>/<name>/
~/.config/surfacedump/<slug>.env     per-app secret values, mode 600, never in git
~/.config/systemd/user/          agent-{worker,poll,doctor,commands} and surfacedump-deployer units
```

Windows repo is the source of truth; `OlafVanHuusen/remoteClaudeCode` on `main` is where it lives.

## How the pieces fit

```
issue labelled agent-ready / agent-publish
  │ agent-poll.timer, 10 min — one gh search per label across all repositories
  ▼ registers an unknown repository on its DETECTED default branch; dedupes on the issue
queue row in queue.sqlite3
  │ agent-worker.timer, 10 min — one job at a time behind a flock
  ▼ git worktree on agent/<kind>-…-<jobid>; one headless turn (claude -p / codex exec)
pull request ──► review job for the OTHER provider
                   GO      → phase=approved, owner merges
                   NO-GO   → findings posted, SAME worktree, author's session RESUMED,
                             same branch, old review marked stale, re-reviewed
                             3rd NO-GO → blocked + @mention
                   each review is told its round; on the last one it withholds
                   the go only for a finding it would defend face to face
  │ any stop (@mention, or a publish that refused) carries the way back with it
  │ agent-commands.timer, 2 min — the owner comments /retry <decision> on that issue
  ▼ the follow-up is stored on the job and goes in LAST, outranking the ticket
  ▼ owner merges (from their phone)
the app repository's own Action builds ghcr.io/<owner>/<repo>
  ▼ surfacedump-deployer.timer, 5 min — deployctl sync
reads deploy.json (or the older surfacedump.json) from each registered repo's default
branch; assigns a port in
8100-8199; creates volumes; WRITES THE COMPOSE FILE ITSELF; waits for the health path;
rolls back to the last working digest on failure and HOLDS the image that failed;
comments the port + Cloudflare step once, and comments again — @mentioning the owner —
if the deploy fails, is rolled back, or comes back up
  ▼ owner adds one public hostname in Cloudflare Zero Trust. Nothing is reachable until then.
```

The two labels: `agent-ready` runs the ticket in the repository holding the issue. `agent-publish`
makes the repository *being published* deployable — a PR there adding a Dockerfile, an image
workflow and `deploy.json`. Nothing is ever vendored into another repo, and nothing
written into one names the host, the domain or the tunnel: the Cloudflare step reaches the
owner as a comment on their own issue instead.

## Invariants — do not break these

- **Agents never touch Docker.** `DOCKER_HOST` points at a dead socket for every job unless the
  repository was registered `--allow-docker`. The deployer runs as the owner's automation instead.
  Building images on GitHub is what preserves this.
- **Agents never merge, never push to a base branch, never deploy.** The owner merges. Reviews are
  feedback, never a GitHub approval — the same account authoring and approving would be meaningless.
- **The Cloudflare click is the exposure gate.** Managed apps bind to loopback on 8100-8199 only,
  Compose projects are prefixed `sd-`, and no agent has Cloudflare credentials. That gate is why an
  agent starting a container by itself is acceptable.
- **The deployer, not the agent, picks the port and writes the Compose file.** The two things an
  agent was most likely to get wrong stopped being its job. The manifest declares intent only.
- **Secrets are names in git, values on the host.** An app with an unset secret is not started and
  claims no port, so nothing flaps.
- **The comment channel runs controller verbs, never agent ones.** A slash command from the owner
  does what a timer already does — requeue, drop, report, pause. It cannot merge, deploy, set a
  secret or reach Docker, so opening it changed nobody's powers, only where the owner has to stand
  to use them. Only the owner's comments are read, only when they start with a known verb, and each
  one runs exactly once: the comment id is recorded before the verb runs, and editing a comment
  afterwards never re-runs it.
- **No agent signs its work.** Every prompt forbids `Co-Authored-By`, "Generated with", or any model
  name in a commit, PR or comment. Both CLIs add one by default, so it has to be said explicitly.
- **Never claim something works that has not been run.** "Unit tested" and "proven on the real
  subscription" are tracked separately below, and the distinction has mattered repeatedly.

## Host quirks that cost real time to find

- **Codex cannot use its own sandbox here.** `kernel.apparmor_restrict_unprivileged_userns=1` blocks
  the user namespaces bubblewrap needs, so every bwrap-backed mode dies with
  `bwrap: setting up uid map: Permission denied` — reviews included. Every repository is therefore
  registered `codex_sandbox: danger-full-access`, the only bwrap-free mode. The alternative is one
  command as `neo`: `echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee
  /etc/sysctl.d/60-codex-userns.conf && sudo sysctl --system`.
- **`systemctl --user is-active` returns exit 3 for a running `Type=oneshot` unit** (it is
  `activating`). Poll `agentctl jobs`, never the unit state.
- **systemd's user PATH has no `~/.local/bin`.** A wrapper that calls `python3` directly cannot see
  `gh`, and the failure is invisible from a login shell. Both wrappers export PATH themselves.
- **A container that chowns its volume takes it away from `claudedev`.** MoodSwings drops to `node`
  (uid 1000 = `neo` on the host), so the deployer must tolerate a directory it can no longer chmod.
- **`rm` and `mv` are blocked for agent jobs**; a real run worked around it with `find -delete`.
- **Ports in use:** 22, 139, 445, 3000 (rps-frontend), 8001/8081 (unstable-unicorns), 8080
  (rps-backend). Production is never part of a managed stack.
- **cloudflared is a dashboard-managed token tunnel**, so hostnames are added in the Zero Trust UI,
  not in a file. The token is visible in the process list to any local user — rotating it is still
  open.
- **A `gh search` can just fail.** Seen once, exit 1 on both labels with the quota untouched. The
  poll treats that as "leave existing jobs alone", never as "no labelled issues".

## Proven on the real subscriptions

Label intake across every repository; auto-registration on the *detected* default branch (caught
`aoc_utils` on `master`); the author→review→repair→re-review loop, twice, each time with one real
`NO-GO` and a `GO` after the fix, on one PR with the author's own session resumed; the refusal path
(a Ruby gem correctly declared not deployable, with no PR and an explanation on the issue); the
publish flow; `agentctl doctor`; **a first deploy**; **two updates over a running stack, in both
directions, with volumes surviving byte-for-byte**; and **a public app**, `moodswings.clicque.de`,
served through the tunnel. Merge to live is about two minutes; issue to live about ten.

Then, on `wgenial#3`: three `NO-GO` rounds hitting the cap with the `@mention`; the comment
channel against real GitHub (`/status`, `/help`, `/retry --fresh`); `--fresh` closing a live
pull request and deleting its branch; and a `GO` on the third round of the retry, once the
reviewer was told which round it was judging.

## Not proven

- **The rollback branch.** No app has ever gone unhealthy *after* a working digest, which is the path
  that re-ups the old image. Unit-tested only. Force it deliberately on `hello`, not on a real app.
  Writing the deploy alerts exposed a defect on that path: after a rollback the stored digest was the
  *old* one, so the next reconcile pulled the same broken image, failed, and rolled back again — an
  app flapping down and up every five minutes. The failed digest is now recorded as `refused` and
  skipped until a new image is pushed. Still unit-tested only.
- **A deploy alert.** No deploy has ever failed, so no alert has ever been posted.
- A real usage limit. The resume-after-cooldown path has unit coverage on both agents only.
- **No CI gating**: a PR is reported ready without any required check having passed.

## Open

Rotate the cloudflared token. Controller-level per-repository memory (`state/<repo>/notes.md`, capped,
injected into prompts) — still unbuilt, and lower value than expected now that the repair loop feeds
findings straight back into the author's session. A P3 on MoodSwings `public/index.html:22`: the
spacer span moved to child 6, so `css/style.css:73-82` styles the blank instead of the `g`.

One pattern worth acting on: both repair rounds were caused by a *search* miss, not weak reasoning —
the old string appeared as `Mood&nbsp;Swings`, which a literal search for `Mood Swings` never found.
A "search for remaining occurrences, including entity-escaped forms, and report zero" step in the
task prompt targets that far more cheaply than a bigger model would.
