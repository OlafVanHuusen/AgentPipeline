# TODO — roaming ideas, with assessments

Working list. Each item has the idea, what I think of it, and what is still open.
Status: `idea` (not agreed), `agreed` (decided, not built), `building`, `done`.

System state and the full execution detail: [NEXT-STEPS.md](NEXT-STEPS.md). History and live-trial
results: [HANDOFF.md](HANDOFF.md).

**Hard deadline: owner leaves Monday 2026-09-21 for three weeks, with remote access to the server.**
Items 2, 3 and 6 are built and proven on real work. What is left is item 7: the owner creates one
ghcr token and merges one pull request, and an assistant session can do the rest from SSH.

---

## 0. Security note — rotate the cloudflared tunnel token — `open`

The tunnel runs as `cloudflared tunnel run --token <token>`, so the token is visible in the process
list to **any** user on the host, including `claudedev` and therefore every agent job. It also passed
through an assistant session transcript on 2026-09-17. That token is enough to run the tunnel and
serve traffic for those hostnames.

Not dramatic, nothing suggests misuse, and it predates the agent setup — but rotating it in the Zero
Trust dashboard is a two-minute job worth doing. Longer term the token belongs in an
`EnvironmentFile` read by the unit, not on the command line.

---

## 1. Persistent context / memory per repository — `agreed`, not built

One merged `.md` conflates two things that want opposite storage:

- **Durable project knowledge** — build/test commands, conventions, architecture decisions, what not
  to touch. Lives **in the repo on the base branch** as `AGENTS.md` (Codex reads it automatically)
  and `CLAUDE.md` (Claude reads it automatically). Changes go through a normal pull request, so the
  thing that steers every future run is reviewed like code.
- **Operational memory** — what happened on past jobs, which approach the reviewer rejected, why a
  ticket is blocked. Lives in the **controller**
  (`~/.local/share/remote-agents/state/<repo>/notes.md`), size-capped, written only by the controller
  from job outcomes, injected into each prompt. Keeping it out of the repo avoids merge conflicts
  between parallel agent branches, unbounded growth, and stale entries that quietly mislead.

Third source, already there and now actually used: **GitHub itself**. The issue, the pull request
body and the review comment are durable and per-ticket, and the repair loop (item 3) feeds the review
comment straight back into the author's live session — which turned out to be most of the value
"memory" was for. That is why this item is still last.

---

## 2. Intake across all repositories, opt-in by label — `done`, proven live

Two labels, because a publish request is about a *different* repository than the issue may live in:

| Label | Job runs in | Produces |
| --- | --- | --- |
| `agent-ready` | the repository holding the issue | a pull request in that repository |
| `agent-publish` | **the repository being published** | a pull request there adding a Dockerfile, an image workflow and a manifest |

`agent-publish` on an issue in any repository means "publish *this* repository". The same label on an
issue in SurfaceDump means "publish the repository linked in the body" — take the first
`github.com/<owner>/<repo>` URL found there.

Built: `agentctl poll`, `agent-poll.timer` every ten minutes, one `gh search issues --owner` call per
label across all 37 repositories, automatic registration of an unknown repository on its **detected**
default branch, dedupe keyed on the issue itself, and a queued job dropped when its label goes away.

Decided: **labels only.** The `@agent` body marker was considered and deliberately not built — one
tap on mobile is enough, and quoting `@agent` in a discussion must not be able to spend subscription
usage.

Proven on 2026-09-19: `SurfaceDump`, `aoc_utils` (default branch `master`, detected not guessed) and
`MoodSwings` were all discovered, registered and queued by the poll with no human step.

---

## 3. Claude writes, Codex reviews, three tries then block and ping — `done`, proven live

Supported by the live trial, then proven by it: Codex's review of the aoc_utils README pull request
found two real problems with file and line references, the controller published them as a pull
request comment, requeued the ticket as repair round 1, and the author resumed **its own session**,
fixed them in the same worktree and pushed to the same branch. One pull request, two commits, the
stale review marked stale and a fresh review queued against the new head.

- A pull request the queue opened is reviewed automatically by the *other* provider
  (`auto_review`, on by default, per repository).
- `NO-GO` → the findings go back to the author, whose session is resumed rather than restarted.
- Count reviews, not commits. `MAX_REVIEWS = 3`; the third `NO-GO` blocks the ticket and pings.
- **Ping** = a comment mentioning `@OlafVanHuusen` plus an `agent-blocked` label, so GitHub's own
  notifications do the work. Every other dead end pings too: an auth failure, a stall, a deadline.

Deliberately **not** built: the "block early if two rounds produce the same findings" heuristic. The
owner chose to always allow the full three rounds rather than risk a heuristic blocking a ticket that
was about to be fixed.

Cost to keep in mind: three rounds is up to three author turns and three reviewer turns for one
ticket across a Pro and a Plus subscription. A handful of stubborn tickets can consume a day.

---

## 4. Login persistence — `done` for the parts that can be automated

All three credentials refresh **when used**, so a steady queue keeps them warm; the owner is content
to re-login manually if something expires during the three weeks.

- `gh`: OAuth token in `~/.config/gh/hosts.yml`, long-lived, the sturdiest of the three.
- Codex: `~/.codex/auth.json`, refreshed on use.
- Claude: OAuth credentials refreshed on use. `claude setup-token` would be more durable but
  surfaces as `CLAUDE_CODE_OAUTH_TOKEN`, which `agent_environment()` deliberately strips to prevent
  accidental API billing — that exception is not worth carving without first confirming it bills the
  subscription.

Built: `agentctl doctor` checks both subscription logins, the GitHub token and its scopes, disk,
every timer, the owner's pause switch, the queue and the deployer's app state, never printing a
credential. `agent-doctor.timer` posts one comment a day to a single health issue **whether or not
anything is wrong**, so that a day with no comment is itself the signal. It mentions the owner only
when something is actually wrong, which keeps the mention meaning "act now".

---

## 5. Where a deployed app lives — `done`, rewritten 2026-09-19

The first design vendored the whole source repository into `SurfaceDump/apps/<slug>/`. That was
wrong, for three reasons that only showed up once it ran:

- it duplicated code that already had a home, and made SurfaceDump the source of truth for it;
- the pull request was about a megabyte of copied code, which the reviewer could not even hold — the
  first real publish review died on the diff size limit;
- the interesting change (a Dockerfile, a workflow, a manifest) was buried in it.

**It now works the other way round.** An `agent-publish` ticket makes the repository itself
deployable: a pull request *in that repository* adds a `Dockerfile`, a `.github/workflows/`
job that builds and pushes `ghcr.io/<owner>/<repo>`, a `surfacedump.json` manifest at its root, and a
`CLOUDFLARE.md`. The Surface keeps a registry of such repositories and reads the manifest from each
one's default branch. Building the image on GitHub also preserves a property worth keeping: agent
jobs still have no Docker access at all.

**SurfaceDump keeps two jobs**: mini projects too small to deserve a repository of their own (the
`probe` canary lives there), and being the playground for the whole
issue → author → reviewer → merge pipeline.

The manifest declares intent, not mechanism. The deployer **writes the Compose file itself** and
**assigns the host port**, so the two things an agent was most likely to get wrong — a port collision
and a wrong host binding — stopped being its job. The agent declares: the image, a health path and
how long the first start needs, plain `env` values, `secrets` by name only, and `volumes` as names
mapped to container paths.

---

## 6. Publish-and-deploy pipeline — `done` except the token

### The use case that defines it

> Old private repo lying around → write an issue → it gets published on the Surface → I am told
> exactly what to click in Cloudflare. As hands-off as possible.

### The flow as it now stands

1. Owner labels an issue `agent-publish` (in the repo itself, or in SurfaceDump linking it).
2. The poll registers the repository and queues the job; the agent opens **one pull request in that
   repository** with a Dockerfile, an image workflow and `surfacedump.json`. The controller registers
   the repository with the deployer and comments on the issue with the pull request link.
3. Owner merges from their phone. **Merge is the deploy trigger**: the workflow builds the image, and
   the manifest appears on the default branch where the deployer reads it.
4. The deployer pulls the image, assigns a port in 8100–8199, creates any volumes, writes the Compose
   file, brings up `sd-<slug>` bound to loopback, waits for the health path, and rolls back to the
   last working digest if it never answers.
5. It **comments on the original issue** with the assigned port and the exact Cloudflare click-path.
6. Owner adds one public hostname in the Zero Trust dashboard. Nothing is reachable from outside
   until they do — that click is the real exposure gate, which is why an agent starting a container
   by itself is acceptable.

Owner steps in total: write the issue, merge the pull request, add one hostname.

### Configuration and state, without secrets in git

- `secrets` in the manifest lists **names only**. Values live in `~/.config/surfacedump/<slug>.env`,
  mode 600, written only by the owner with `deployctl secrets <slug> NAME=value` — which never echoes
  a value. An app with an unset secret **is not started at all** and claims no port, so nothing
  flaps; the next five-minute tick brings it up once the file is filled.
- `volumes` maps names to container paths. The deployer creates
  `~/.local/share/surfacedump-data/<slug>/<name>/` — traverse-only above, world-writable at the leaf
  so a container may run as any uid — and mounts them. State survives every redeploy and image
  rebuild, and never enters git.

### Structural bounds, unchanged by any of this

Only Compose projects prefixed `sd-`, only ports 8100–8199, loopback only, and the deployer runs as
the owner's automation rather than inside an agent job — so `DOCKER_HOST` stays blocked for agents
and that safety property survives the feature.

### Watchtower

Left alone. It is defined in root-owned `/DATA/Stuff/docker-compose.prod.yml`, is label-scoped
(`WATCHTOWER_LABEL_ENABLE=true`) and watches only `unstable-unicorns`. Wiring it up for these apps
would need its own registry credentials and sudo. The deployer pulls for itself instead.

---

## 7. The last manual steps — `waiting on the owner`

Three things, in this order, and then publishing works end to end. Two of them are one line each.

### 7a. A token so the Surface can pull a private image

Images are private on ghcr because the repositories are. The Surface needs a classic PAT with
**`read:packages` and nothing else**:

1. github.com → Settings → Developer settings → **Personal access tokens → Tokens (classic)** →
   *Generate new token (classic)*.
2. Note: `surface ghcr read`. Expiration: whatever you are comfortable with — the Surface only ever
   reads with it.
3. Scopes: tick **`read:packages`** only. Nothing else; it does not need `repo`.
4. Generate, copy the value.
5. On the Surface, as `claudedev`:

   ```bash
   echo '<TOKEN>' | docker login ghcr.io -u OlafVanHuusen --password-stdin
   ```

   That writes `~/.docker/config.json` and persists across reboots. Nothing else on the host needs
   the token, and no agent job can read it — `docker login` stores it for `claudedev`, and agent jobs
   run with `DOCKER_HOST` pointed at a dead socket.

*Only if you would rather not have a token at all:* making each package public removes the need,
because a public image needs no credentials to pull. That also makes the image contents public, which
is wrong for a private repository, so the token is the better answer.

### 7b. Merge the publish pull request

[MoodSwings#4](https://github.com/OlafVanHuusen/MoodSwings/pull/4) is the first one. Merging it is
the deploy trigger: the repository's own Action builds `ghcr.io/olafvanhuusen/moodswings` and the
`surfacedump.json` manifest lands on `main`, which is where the deployer reads it.

### 7c. Turn the deployer on — **not yours to do**

This part is entirely on the Surface over SSH, so an assistant session can do it once 7a and 7b are
done. The full instruction, with what to verify and what the likely failures are, is the **pickup
point** in [NEXT-STEPS.md](NEXT-STEPS.md); a fresh chat saying *"the token is in and MoodSwings#4 is
merged, bring the deployer up"* picks it up from there.

In short: `deployctl check`, then `deployctl sync` once in the foreground — minutes, not seconds,
because MoodSwings' first start scrapes roughly 130 cards into its volume and its manifest sets
`health_timeout: 600` for exactly that — then
`systemctl --user enable --now surfacedump-deployer.timer`.

When it comes up, the deployer comments on MoodSwings#3 with the port it assigned and the exact
Cloudflare click-path. **Adding that public hostname is the last step and it is yours**; until then the
app is reachable only on the Surface itself.

Until 7a and 7c are done, nothing deploys, `apps/hello` stays unhealthy, and `agentctl doctor`
reports a problem every day — correctly.

---

## Where it stands, 2026-09-19

The controller lives in `OlafVanHuusen/remoteClaudeCode` on `main`, committed as `00a85fc`, with 118
tests.

Done and proven on real subscriptions: label intake across all repositories, automatic registration
on the detected default branch, the author→reviewer→repair loop with its cap and its ping, the publish
flow (a pull request in the repository being published), the refusal path for a repository that cannot
be one container, `agentctl doctor` and the daily report.

Not proven: **nothing has actually deployed yet**, because of item 7. The generated Compose file, the
port assignment, the volume creation and the "it is up" comment are unit-tested and have never run
against Docker. That is the first thing to watch once the token exists.

Still open: item 0 (rotate the tunnel token), item 1 (controller-level memory), and CI gating — a
pull request is still reported ready without any required check having passed.
