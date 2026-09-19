# Shared agents: first working milestone

## Installed on the Surface

- Codex CLI 0.154.0, Claude Code 2.1.205, GitHub CLI 2.101.0, tmux 3.4.
- `~/.local/bin/agentctl`: repository registry, persistent queue, named interactive sessions, and one-shot implementation/review jobs.
- `~/.config/systemd/user/agent-worker.service`: one worker with a 35-minute ceiling, 3 GiB maximum memory, one-CPU quota, and 256-task limit.
- `~/.config/systemd/user/agent-worker.timer`: optional 10-minute poll that starts the worker and resumes jobs after a usage-limit cooldown. Installed disabled; enable it deliberately.
- The broken legacy Claude service is disabled. Its original configuration is backed up at `~/.local/share/remote-agents/backups/claude-remote.service.original`.

Codex (ChatGPT), Claude (claude.ai, Pro) and GitHub CLI are authenticated under `claudedev` as of 2026-09-17. No repositories are registered, the timer is disabled, and no job has run. Website containers have not been modified.

## Account login (already completed)

From the Surface terminal as `neo`, enter the development account:

```bash
sudo -iu claudedev
export PATH="$HOME/.local/bin:$PATH"
```

Then authenticate each tool, following its browser instructions. Enter any authorization code in the terminal that requested it, not in a GitHub issue or this repository.

```bash
codex login --device-auth
claude auth login --claudeai
gh auth login --hostname github.com --git-protocol https --web
gh auth setup-git
```

Use the existing ChatGPT and Claude subscriptions. Do not select API/Console billing. Codex device login may require enabling device-code login in ChatGPT security settings. If the earlier device login is still pending, complete that one instead of starting another.

Verify without printing credential files:

```bash
codex login status
claude auth status
gh auth status
```

## Register any selected repository

Replace the example repository and branch with the actual values:

```bash
agentctl register OWNER/REPOSITORY --base main --author codex --reviewer claude
agentctl repos
agentctl session OWNER/REPOSITORY codex
```

Model and cost settings, all per repository and all editable afterwards in `repositories.json`:

| Flag | Default | Meaning |
| --- | --- | --- |
| `--claude-model` | `opus` | Claude sessions and jobs run the strongest model. |
| `--codex-model` | `gpt-6-astra` | Codex top model, the slug behind `/model astra`. |
| `--codex-effort` | `medium` | Reasoning effort; `gpt-6-astra` defaults to `low`, which is too thin for implementation. `low` to `ultra`. |
| `--codex-sandbox` | `workspace-write` | Use `danger-full-access` on hosts that block unprivileged user namespaces (see below). |
| `--allow-docker` | off | Whether this repository may reach the host Docker daemon. |

The expensive model keeps the design decisions and delegates: every Claude run is launched with a `scout` subagent on **haiku** for lookups and a `worker` subagent on **sonnet** for contained, already-specified subtasks, plus a system-prompt instruction to use them. Interactive `agentctl session` launches get the same models and roster.

### Codex and the bubblewrap problem

Codex sandboxes itself with bubblewrap, which needs unprivileged user namespaces. Ubuntu 24.04 ships `kernel.apparmor_restrict_unprivileged_userns=1`, and on the Surface every bwrap-backed mode - including the read-only one used for reviews - fails with `bwrap: setting up uid map: Permission denied`, so Codex cannot run a single command. Two ways out:

- The owner runs, once, as `neo`: `echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/60-codex-userns.conf && sudo sysctl --system`. Codex keeps its own sandbox. Verify as `claudedev` with `unshare --user --map-root-user true`.
- Or register the repository with `--codex-sandbox danger-full-access`, which is the only bwrap-free mode. Codex then runs with the account's own access; what bounds it is the blocked `DOCKER_HOST`, the disposable worktree and the task prompt, not a sandbox. **TimeloopBus is currently registered this way, by the owner's decision.**

Registration clones into a separate managed checkout. It never reuses an existing website checkout. Each repository has its own settings in `~/.local/share/remote-agents/repositories.json`. Auth is shared by the user account; project files are separate but not security-isolated.

Named tmux sessions survive an SSH disconnect. Press Ctrl-b then d to detach; run the same `agentctl session` command to reconnect. Open Claude in a repository once and complete workspace trust before using remote-control or automated jobs. For native Claude phone access, start `claude --remote-control` in the selected repository and verify it interactively before configuring a persistent per-repository service.

On a laptop, use SSH with the dedicated Surface key. Away from home, connect Tailscale and use the Surface's Tailscale address `100.64.113.23`. The LAN address is `192.168.2.148`.

## Explicitly dispatch a first ticket or PR review

```bash
# Read issue 12 from the registered repo and save it to the durable queue.
agentctl enqueue OWNER/REPOSITORY 12

# Or queue an existing PR for review at its current head commit.
agentctl enqueue OWNER/REPOSITORY 34 --kind review

# Process one job with service resource/time limits.
systemctl --user start --no-block agent-worker.service
agentctl jobs
```

Use the systemd service for jobs; directly running `agentctl work-once` has its own timeout and lock but bypasses the service CPU/memory limits. The global worker lock prevents concurrent queued jobs. Interactive tmux sessions are not covered by that lock or service quota; avoid running a heavy interactive task alongside a job.

Jobs make unique worktrees and leave reports in `~/.local/share/remote-agents/runs/JOB_ID/result.md`. Agent stdout is `agent.log`, stderr is `agent.err`, and the prompt is `prompt.txt`, all private to the account.

Implementation jobs commit, push `agent/issue-N-JOBID`, and open a pull request themselves; `agentctl jobs` records the PR URL. They must never merge, deploy, or push to the base branch. Review jobs read a separate checkout pinned to the PR head; the controller (not the agent) posts the report as a PR comment, labelled as feedback rather than an approval. If the head changes before completion the review is marked stale and nothing is published. `agentctl publish JOB_ID` retries a failed publish.

Codex uses its configured sandbox; Claude uses explicit permitted tools with `dontAsk`, not blanket permission bypass. Claude implementation jobs may use `WebSearch`/`WebFetch`, because research tickets have to read current documentation. `DOCKER_HOST` points at a dead socket for agent processes, so a task cannot reach the production containers unless that repository was registered with `--allow-docker`.

Reviews end with a verdict line the reviewer must write: `VERDICT: GO` or `VERDICT: NO-GO`. It is carried into the PR comment headline and into `agentctl jobs`, and it is a recommendation only - **the owner is the only one who merges**, and no GitHub approval is ever submitted. `agentctl jobs` shows `GO <path>` or `NO-GO <path>` in the detail column.

`report-ready` means an agent produced a report, not that tests passed, the PR was approved, or anything was deployed. Inspect its actual result. A failure or interrupted worker becomes `blocked`; there is no automatic retry or paid fallback for those. Retain the worktree and logs for diagnosis.

## Usage limits and the on/off switch

A subscription usage limit is not a failure. The job goes back to `queued`, its worktree is kept, and that provider is put on cooldown until its reset time (the exact reset when the CLI reports one, otherwise one hour). The next worker run - usually the timer - **resumes the agent's own session**: `claude --resume <uuid>` against the session id assigned on the first turn, or `codex exec resume <id>` against the id found in the rollout file for that worktree. The continue prompt is three lines, so the model is not paying to re-read the ticket it already has in context. Without a session id it falls back to re-sending the task with a "build on what is in the worktree" note.

Death-loop guards: a progress fingerprint (`HEAD` plus `git status --porcelain`) decides whether a resumed attempt actually did anything. One that hit the limit having changed nothing is a stall, which doubles the cooldown (1h, 2h, 4h, capped at 8h), and two stalls send the job to `blocked` for you rather than burning the remaining attempts. A first interruption is never a stall. `MAX_ATTEMPTS` (6) still caps everything.

```bash
agentctl status                  # switch state, provider cooldowns, queue counts, timer
agentctl pause                   # stop the queue; the subscriptions are yours again
agentctl pause --minutes 180     # or for a fixed window
agentctl pause --agent claude    # only one provider
agentctl pause --stop            # also stop the job running right now (it becomes blocked)
agentctl resume                  # hand the queue back to the agents
```

Pause blocks new jobs only; queued work waits and nothing is lost. It does not touch interactive tmux sessions, which are yours to start and stop.

To run a finished or blocked job again from a clean worktree, optionally handing it to the other agent:

```bash
agentctl retry JOB_ID                 # same agent, fresh worktree and run directory
agentctl retry JOB_ID --agent claude  # hand it over
```

`retry` removes the local worktree, run directory and local branch, and resets the attempt counter. Anything already pushed to GitHub stays there. It refuses a job that is currently running.

## Remaining milestones

After both accounts authenticate and one real issue/review succeeds:

1. Add owner-authorized label polling across repositories, fair scheduling, cancellation/recovery commands and log retention.
2. Require the configured CI checks at the exact head SHA before a PR is reported ready.
3. Route blocking review findings back to the author for at most two repair rounds, and reject stale approvals after new commits.
4. Add completion/blocker notifications and per-repository Claude remote services after validating the installed CLI's login/trust behavior.
5. Validate a second repository.
6. Add the web-app publishing pipeline (see CURRENT-PLAN.md) so an agent can deploy a preview and hand the owner exact Cloudflare instructions.

Implemented since the first draft: PR creation by the agent, review publication as a PR comment, provider cooldowns, and the pause switch. Not implemented: unattended label polling, CI gating, repair loops, merge, and deployment.

## Reinstall and test

On Ubuntu, inside this source tree:

```bash
bash scripts/bootstrap-user.sh
python3 -m unittest discover -s tests -v
bash scripts/install-user.sh
```

The bootstrap only installs user-level tools and disables the legacy crashing service. It does not install or reconfigure Docker, modify websites, or grant sudo. It uses the Ubuntu package index for local tmux extraction and verifies the GitHub CLI release checksum. `install-user.sh` updates the worker tooling but does not start it. Source on the Surface lives at `~/.local/src/remote-agents`; the local Windows repository remains the editable source of truth until changes are committed/pushed.
