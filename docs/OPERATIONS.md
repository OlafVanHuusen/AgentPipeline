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

## The timers

```bash
systemctl --user list-timers --all
systemctl --user {enable --now|disable --now} agent-poll.timer           # intake, 10 min
systemctl --user {enable --now|disable --now} agent-worker.timer         # one job at a time
systemctl --user {enable --now|disable --now} agent-doctor.timer         # daily 07:30 report
systemctl --user {enable --now|disable --now} surfacedump-deployer.timer # reconcile, 5 min
```

All four are on. To make something happen *now* instead of waiting for a tick:

```bash
systemctl --user start agent-poll.service              # pick up a label immediately
systemctl --user start --no-block agent-worker.service # run the next queued job immediately
systemctl --user start surfacedump-deployer.service    # reconcile immediately
```

Do not judge a job by the unit: a running `oneshot` reports exit 3. Read `agentctl jobs`.

## Logs

```bash
journalctl --user -u agent-worker -u agent-poll -u surfacedump-deployer --since "-30min" --no-pager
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
agentctl enqueue OWNER/REPO 34 --kind review            # an existing PR at its current head
agentctl enqueue OWNER/REPO 34 --kind review --parent <jobid>
agentctl retry <jobid> [--agent claude]                 # fresh worktree, reset attempts, maybe swap agent
agentctl publish <jobid>                                # retry a failed review-comment publish
agentctl poll                                           # intake once, in the foreground
```

There is no `agent-review` label yet; queueing a review for a PR the system did not open is the
`enqueue --kind review` line above.

`retry` deletes the local worktree, run directory and local branch. Anything already pushed stays on
GitHub. It refuses a job that is running.

## Deployed apps

```bash
deployctl check                       # validate every manifest without touching Docker
deployctl sync                        # reconcile now (what the timer runs)
deployctl register OWNER/REPO         # start reading that repository's own surfacedump.json
deployctl forget OWNER/REPO           # stop reading it, and take its stack down
deployctl secrets <slug>              # which names are set and which are missing — never a value
deployctl secrets <slug> NAME=value   # set one
```

An app with a missing secret is not started and claims no port, so it is safe to leave until
convenient — `doctor` keeps reporting it, which is the intent.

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
python3 -m unittest discover -s tests   # 120 tests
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
| A job is `blocked` | `runs/<jobid>/result.md`, then `agentctl retry` |
| The poll queued nothing | `journalctl` for `search failed` — a transient `gh` error leaves jobs alone by design and recovers next tick |
| An app says `already current` when it should not | the image digest genuinely did not change; a change outside the Dockerfile's `COPY` paths rebuilds identically |
| The deployer skipped an app | it could not read `surfacedump.json` on the default branch — check `gh` is reachable from the unit's PATH |
