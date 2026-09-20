# Operations — the commands

What to run. Why any of it exists is in [KNOWLEDGE.md](KNOWLEDGE.md). Everything here runs as
`claudedev` on the Surface with `~/.local/bin` on `PATH`.

## Day to day

```bash
agentctl doctor        # ten checks: both logins, gh scopes, disk, timers, pause switch, queue, apps
agentctl jobs          # one JSON row per job — status, phase, review count, PR, detail
agentctl status        # switch state, provider cooldowns, queue counts, timer state
deployctl status       # every managed app: port, deploy time, digest, HTTP code
```

`agentctl doctor` is also what `agent-doctor.timer` posts once a day at 07:30 to a single health
issue in SurfaceDump, **whether or not anything is wrong** — so a day with no comment is itself the
signal. It mentions the owner only when something is actually broken.

## Normal flow — no commands needed

Label an issue `agent-ready` (implement it here) or `agent-publish` (make this repository
deployable). Within ten minutes the poll queues it, the worker runs it, the other provider reviews
it, and the result is a PR waiting for your merge. For an app, merging triggers the image build and
the deployer picks it up within five minutes.

Add `agent-priority` alongside either one and that ticket goes to the front of the queue. The worker
runs **one job at a time**, so with three tickets waiting this is the difference between next and in
half an hour. It is a modifier, never an intake label by itself: on an issue with neither
`agent-ready` nor `agent-publish` it does nothing at all.

- It works **after the fact**. Label a ticket that is already queued and the next poll, within ten
  minutes, moves it up; take the label off and it drops back into the ordinary order.
- A job that is already **running** is not touched — its place in the queue is no longer a question.
- The review of a marked ticket is marked too, so an urgent ticket does not stall waiting for a
  reviewer stuck behind ordinary work.
- `/status` on the issue says so, which is how you confirm the label took.
- The first time the poll queues anything in a repository it creates the label there, so it is
  offered in the GitHub picker on your phone.

Marked or not, nothing about the job changes: the same agent, the same review, the same merge
decision. Priority buys a place in the line and nothing else.

## Answering a stopped ticket from your phone

When a ticket stops — a refused publish, three NO-GO rounds, a crash — the comment you get names
what happened and what it needs from you. Reply to it **on the issue**, with a comment that starts
with the verb:

| Comment | What it does |
| --- | --- |
| `/retry` | rebuild the worktree from the base branch and run the ticket again |
| `/retry <decision>` | the same, with your sentence carried into the prompt as the decision that wins |
| `/retry --fresh` | also close the open PR and delete its branch first |
| `/retry --agent codex` | hand it to the other provider |
| `/cancel` | drop a queued ticket |
| `/status` | where this ticket stands |
| `/review` | review the PR again at its current head |
| `/pause`, `/pause 90m`, `/resume` | the same switch as `agentctl pause` |
| `/help` | the list, posted back as a comment |

`/again` is the same verb as `/retry`. Within two minutes you get a 👀 reaction, then a reply
saying what happened. **Editing the issue body is no longer part of this** — the follow-up text
goes in last, after the ticket, and outranks it where they disagree.

## What a reaction on the issue means

A ticket wears exactly one reaction at a time, replaced as it moves and taken off when nothing
is pending. It is the progress signal that costs no notification, so silence on a labelled
issue now means something went wrong rather than that nobody looked.

| On the issue | | On its pull request | |
| --- | --- | --- | --- |
| 👀 | queued, waiting for the worker | 👀 | a review is queued for it |
| 🚀 | an agent is working on it now | 👍 | the reviewer said GO |
| 🎉 | finished; the merge decision is yours | 👎 | NO-GO, a repair round is coming |
| 😕 | stopped and needs you, or a deploy broke | | |
| *nothing* | cancelled, dropped, or the label came off | | |

The deployer speaks the same language on the issue that asked for an app: 🎉 when it is
healthy, 😕 when a deploy fails or is rolled back. Only the reactions this account leaves
are ever removed, so anything you or anyone else adds stays put.

## What a public repository is told

Every comment the runner writes can land on a public repository, so it looks the repository up
before it writes, and a repository it cannot read counts as public. On a public one:

- `/status` gives the state, the agent and the pull request link, without the run detail.
- `/help` leaves out `/pause` and `/resume`, which are about the queue rather than the ticket.
- the daily health report is **not posted at all** if its thread ever becomes public.

Regardless of the repository: no comment carries a filesystem path, job ids are the first
eight characters (`agentctl retry` and `publish` take that short form), and nothing the agent
commits into another repository names the host, the domain or the tunnel.

Rules worth knowing:

- Only comments **written by the owner** and **starting with** a known verb do anything. Everything
  else on those issues is ordinary conversation, and an unknown verb is silence rather than an error.
- A comment runs **once**. Editing it afterwards does not re-run it — you would have no way to tell
  whether it had.
- If the worker is mid-job, `/retry` answers "as soon as the worker is free" and then runs by itself.
  Your text is already saved at that point.
- Secrets are deliberately not here. `deployctl secrets` stays on the host: a value typed into a
  comment is already out in the notification email before anything could delete it.

## Syncing this repository onto the Surface

The Windows repository is the source of truth; the server is installed from it. Run these from the
repository root, in Git Bash. Each is one line — the ssh options are fixed by the key, not optional.

```bash
SURFACE="ssh -o BatchMode=yes -o IdentityAgent=none -o IdentitiesOnly=yes -i C:/Users/lclic/.ssh/id_ed25519_surface_dev claudedev@192.168.2.148"

tar czf - --exclude=.git --exclude=__pycache__ --exclude='*.pyc' . | $SURFACE 'mkdir -p ~/.local/src/remote-agents && tar xzf - -C ~/.local/src/remote-agents'

# Every text file arrives with CRLF (see KNOWLEDGE.md). Strip it before installing.
$SURFACE 'cd ~/.local/src/remote-agents && find . -type f -regex ".*\.\(py\|sh\|md\|json\|yml\|service\|timer\)" -exec sed -i "s/\r$//" {} +'

$SURFACE 'cd ~/.local/src/remote-agents && python3 -m unittest discover -s tests'
$SURFACE 'export XDG_RUNTIME_DIR=/run/user/$(id -u); export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"; bash ~/.local/src/remote-agents/scripts/install-user.sh'
```

Installing only replaces `agentctl.py`, `deployctl.py`, the wrappers and the unit files; the queue,
the registry and the run directories are untouched. A schema change migrates on the next command
that opens the database, so take a copy of `~/.local/share/remote-agents/queue.sqlite3` first if the
release adds a column. Finish with `agentctl doctor`.

**To exercise something without spending a subscription**, turn the worker timer off rather than
using `agentctl pause` — a pause holds *intake* too, so the poll queues nothing and there is
nothing to observe:

```bash
systemctl --user disable --now agent-worker.timer    # intake runs, nothing executes
# ... try it out, then drop whatever is queued before ...
systemctl --user enable --now agent-worker.timer
```

## The timers

```bash
systemctl --user list-timers --all
systemctl --user {enable --now|disable --now} agent-poll.timer           # intake, 10 min
systemctl --user {enable --now|disable --now} agent-worker.timer         # one job at a time
systemctl --user {enable --now|disable --now} agent-doctor.timer         # daily 07:30 report
systemctl --user {enable --now|disable --now} agent-commands.timer       # owner comments, 2 min
systemctl --user {enable --now|disable --now} surfacedump-deployer.timer # reconcile, 5 min
```

All five are on. To make something happen *now* instead of waiting for a tick:

```bash
systemctl --user start agent-poll.service              # pick up a label immediately
systemctl --user start --no-block agent-worker.service # run the next queued job immediately
systemctl --user start agent-commands.service          # read the comments immediately
systemctl --user start surfacedump-deployer.service    # reconcile immediately
```

Do not judge a job by the unit: a running `oneshot` reports exit 3. Read `agentctl jobs`.

## Logs

```bash
journalctl --user -u agent-worker -u agent-poll -u agent-commands -u surfacedump-deployer \
  --since "-30min" --no-pager
```

Per job, under `~/.local/share/remote-agents/runs/<jobid>/`: `result.md` (the report), `agent.log`
(stdout), `agent.err` (stderr, separate on purpose — one nvm warning on stderr used to fail every
Claude job), and `prompt.txt`.

## The on/off switch

```bash
agentctl pause                 # stop the queue; the subscriptions are yours again
agentctl pause --minutes 180   # for a fixed window
agentctl pause --agent claude  # one provider only
agentctl pause --stop          # also stop the job running right now (it becomes blocked)
agentctl resume
```

Pause blocks new jobs; queued work waits and nothing is lost. Interactive tmux sessions are
deliberately unaffected.

## Repositories

```bash
agentctl repos
agentctl register OWNER/REPO --base main --author claude --reviewer codex
agentctl session OWNER/REPO claude        # named tmux session; Ctrl-b d detaches
```

Per-repository settings live in `~/.local/share/remote-agents/repositories.json` and can be edited
there. `_defaults` overrides what a newly discovered repository is registered with, without touching
code.

| Flag | Default | Meaning |
| --- | --- | --- |
| `--claude-model` | `opus` | the strongest model runs the session; it delegates to a `scout` (haiku) and a `worker` (sonnet) subagent |
| `--codex-model` | `gpt-6-astra` | the slug behind `/model astra` |
| `--codex-effort` | `medium` | `gpt-6-astra` defaults to `low`, which is too thin for implementation. There is no equivalent dial on the Claude side |
| `--codex-sandbox` | `danger-full-access` | the only bwrap-free mode; this host blocks the rest |
| `--allow-docker` | off | whether this repository may reach the Docker daemon at all |

## Driving a job by hand

```bash
agentctl enqueue OWNER/REPO 12                          # an issue
agentctl enqueue OWNER/REPO 12 --priority               # ...ahead of the unmarked queued jobs
agentctl enqueue OWNER/REPO 34 --kind review            # an existing PR at its current head
agentctl enqueue OWNER/REPO 34 --kind review --parent <jobid>
agentctl retry <jobid> [--agent claude]                 # fresh worktree, reset attempts, maybe swap agent
agentctl retry <jobid> --fresh                          # ...and close the PR it opened, deleting that branch
agentctl commands [--dry-run]                           # read owner comments once, in the foreground
agentctl publish <jobid>                                # retry a failed review-comment publish
agentctl poll                                           # intake once, in the foreground
```

There is no `agent-review` label yet; queueing a review for a PR the system did not open is the
`enqueue --kind review` line above.

`retry` deletes the local worktree, run directory and local branch, and clears the repair phase,
the NO-GO count and the `agent-blocked` label with them, and marks the issue 👀 again. Anything already pushed stays on GitHub — which is why a retry of a job
that already opened a PR needs `--fresh`, or the rebuilt branch cannot fast-forward the remote one
and the next `git push` fails. It refuses a job that is running.

## Deployed apps

```bash
deployctl check                       # validate every manifest without touching Docker
deployctl sync                        # reconcile now (what the timer runs)
deployctl register OWNER/REPO         # start reading that repository's own deploy.json
deployctl forget OWNER/REPO           # stop reading it, and take its stack down
deployctl secrets <slug>              # which names are set and which are missing — never a value
deployctl secrets <slug> NAME=value   # set one
```

An app with a missing secret is not started and claims no port, so it is safe to leave until
convenient — `doctor` keeps reporting it, which is the intent.

A deploy that fails is now as loud as one that succeeds: the deployer comments on the same issue,
`@`-mentioning you, when a first deploy fails, when a new image is rolled back, and once more when
the app is healthy again. It comments on a *change*, not every five minutes — so a thread that has
gone quiet means the situation has not changed. `deployctl status` and the 07:30 report still carry
the same facts.

**An app that breaks after it was deployed files its own ticket.** On every tick the deployer also
probes each app that is already up, on the image it is already running. One that was healthy and now
is not gets an `agent-ready` issue in **its own repository**, carrying the health-check result, the
running digest and the last 60 lines of its container log — so the poll picks it up like any other
ticket and the repair arrives as a pull request. What is worth knowing:

- **One outage, one ticket.** The next four ticks add nothing. The state file keeps the issue URL,
  `deployctl status` prints it beside the app, and the 07:30 report says `(ticket filed)`.
- **The stack is left running.** The watchdog reports; it never restarts, rolls back or stops an
  app. `restart: unless-stopped` is the recovery path.
- **If it recovers by itself**, a comment says so on that ticket and the ticket stays **open** — an
  app that broke and fixed itself still has a cause. A later outage is then a new ticket.
- **Values never travel.** Anything `deployctl secrets` holds for that app is blanked out of the log
  before it is written, and on a **public** repository the log is not attached at all.
- Nothing is filed for an app waiting on a secret, or one that never came up in the first place —
  that is what the comment on the originating issue is for. A watchdog ticket always means "this
  used to work".

**Every open pull request gets its own URL.** On the same tick the deployer also reads the *open
pull requests* of the monorepo and of every registered repository. One that carries a manifest — a
`deploy.json` at the root, or an `apps/<slug>/app.json` it touches — is deployed as a stack of its
own at `https://pr-<number>-<slug>.clicque.de`, pinned to that branch's head commit. It follows the
branch: every push builds a new image and the preview picks it up within five minutes. The deployer
comments the URL on the pull request the first time it comes up.

```bash
deployctl status                      # previews appear alongside the apps, with their URL
docker ps --filter name=sd-pr-        # the preview containers
docker logs sd-preview-router         # the proxy every preview is reached through
```

What is worth knowing:

- **A preview is capped at three** (`SURFACEDUMP_PREVIEW_MAX`) because this host has 7.6 GB of RAM.
  The cap only ever refuses a **new** preview; one already serving keeps its URL.
- **It shares the app's values, never its data.** The preview reads the same
  `~/.config/surfacedump/<slug>.env` the deployed app reads, so it works without a second round of
  `deployctl secrets` — and it runs unreviewed code with those values. An app for which that is not
  acceptable says `"preview": false` in its manifest and is never previewed.
  Its volumes are its own and start empty, and they are **deleted** with the preview.
- **Merged or closed is the end of it.** The next tick takes the stack down, removes its data
  directory and says so on the pull request. A draft is never previewed, nor is a pull request from
  a fork.
- **It is quiet when it breaks.** A preview that will not come up is reported on its own pull
  request, never on the app's issue and never `@`-mentioning you; it files no watchdog ticket, and
  it does not fail the 07:30 report. A branch is not an outage.
- **A commit whose image is still building is a wait, not a failure.** The preview keeps serving
  the previous commit until the new image exists.
- Turn the whole thing off with `SURFACEDUMP_PREVIEWS=0`; the running previews come down on the
  next tick. See below — it is a drop-in, and it is the switch to reach for first.

**If previews have to go.** Two levels, and the order matters: the kill switch lets the new code
clean up after itself, which a revert cannot do because the reverted code has never heard of a
preview.

```bash
mkdir -p ~/.config/systemd/user/surfacedump-deployer.service.d
cat > ~/.config/systemd/user/surfacedump-deployer.service.d/previews.conf <<'CONF'
[Service]
Environment=SURFACEDUMP_PREVIEWS=0
CONF
systemctl --user daemon-reload
deployctl sync                     # or wait five minutes for the timer
```

That takes every preview stack down, deletes its data directory, comments on each pull request,
and stops `sd-preview-router`. Deployed apps are not touched. The drop-in lives beside the unit
rather than in it, so re-running `install-deployer.sh` does not undo it — delete the file and
`daemon-reload` to turn previews back on.

If the code itself has to come out, `git revert` the commit and re-run the installers — but do the
kill switch **first** and let one sync finish. Reverting with previews still up leaves two things
behind, because the old code does not know they exist:

```bash
docker rm -f sd-preview-router                       # nothing else will ever stop it
rm -rf ~/.local/share/surfacedump-data/pr-*          # preview data the old teardown does not clear
```

The old teardown does stop the `sd-pr-*` containers by itself, since it takes down any stack whose
source is no longer declared. Left-over `preview` keys in `state.json` are ignored by it and do no
harm.

**The one Cloudflare step, done once.** Previews do not get a hostname each. They sit behind
`sd-preview-router`, an nginx on `localhost:8199` that reads the `Host` header and forwards to the
right preview, so **one wildcard public hostname** covers all of them for good:

Cloudflare Zero Trust → Networks → Tunnels → your tunnel → Public Hostname → Add
- Subdomain: `*`  ·  Domain: `clicque.de`  ·  Service: `HTTP` → `localhost:8199`

Two things about that entry:

- **It must be last in the list.** Public hostnames are matched in order, so every named app above
  it keeps winning; the wildcard only catches what nothing else claimed. Drag it to the bottom, and
  when you add an app later, add it *above* the wildcard.
- **It changes nothing for a name that is not a live preview** — the router answers those with a
  404. Before it existed they failed at the tunnel instead, which looked the same from outside.

Port 8199 is reserved for the router and is never assigned to an app.

After a deploy, the last manual step is one entry in Cloudflare Zero Trust → Networks → Tunnels →
your tunnel → Public Hostname → Add: subdomain `<slug>`, domain `clicque.de`, service `HTTP` →
`localhost:<port>`. The deployer comments the exact click-path on the originating issue.

## Changing the code

The Windows repo is the source of truth. Sync, including the CRLF strip that otherwise breaks
shebangs and heredocs:

```bash
tar czf - agentctl.py deployctl.py scripts services tests deploy \
  | ssh <surface> 'tar xzf - -C ~/.local/src/remote-agents && cd ~/.local/src/remote-agents \
      && find . -type f -exec sed -i "s/\r$//" {} +'
```

Then, on the server, both of these for every change — both are idempotent:

```bash
cd ~/.local/src/remote-agents
python3 -m unittest discover -s tests   # 219 tests
bash scripts/install-user.sh            # agentctl + worker, poll and doctor units
bash scripts/install-deployer.sh        # deployctl + deployer units
```

The agentctl tests import `fcntl` and so only run on the server; the deployctl tests run anywhere.

## Verifying a redeploy kept its state

Take the fingerprint **before** merging, compare after. This is what turned "the volumes look fine"
into a byte-level answer:

```bash
cd ~/.local/share/surfacedump-data/<slug>
find . -type f -printf "%s %T@ %p\n" | sort | md5sum
find . -type f | wc -l
```

A live SQLite database will legitimately differ afterwards — `app.db`, `-shm` and `-wal` change on a
clean restart as the WAL is checkpointed *into* the database. Everything the entrypoint would
re-create on a first start must be byte-identical.

## When something is stuck

| Symptom | Look at |
| --- | --- |
| A job sits in `queued` | is the worker timer on, is `agentctl status` paused, is another job running |
| A `/command` got no reaction | `journalctl --user -u agent-commands`; the cursor for a repository is `comments:since:<repo>` in the settings table |
| A `/retry` said it was waiting | it is; `agentctl status` counts the deferred ones, and the next free worker tick runs them |
| A job is `blocked` | `runs/<jobid>/result.md`, then `agentctl retry` |
| The poll queued nothing | `journalctl` for `search failed` — a transient `gh` error leaves jobs alone by design and recovers next tick |
| An app says `already current` when it should not | the image digest genuinely did not change; a change outside the Dockerfile's `COPY` paths rebuilds identically |
| An app went red but no ticket appeared | `journalctl --user -u surfacedump-deployer` for `could not file a ticket` — a `gh` failure is retried next tick, never recorded as sent |
| A ticket says an app is down but the page loads | the watchdog only ever probes `http://127.0.0.1:<port><health>`; a working page and a failing health path are both facts |
| A preview never appeared | the image for that head commit is not built: the app's workflow has to run on `pull_request` and push the `head.sha` tag. `deployctl status` says `no image for <sha>` |
| A preview URL 404s with "No preview is serving this hostname" | the router is up and that name is not a live preview — check the spelling, and check `deployctl status` |
| An app's own URL started 404ing like a preview | the wildcard public hostname is above that app's entry in Cloudflare; drag the wildcard back to the bottom |
| The deployer skipped an app | it could not read `deploy.json` (nor the older `surfacedump.json`) on the default branch — check `gh` is reachable from the unit's PATH |
