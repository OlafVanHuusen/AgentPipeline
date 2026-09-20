# Remote agents on the Surface

A labelled GitHub issue becomes a pull request written by one agent, reviewed by the other, and —
once the owner merges — an app running on the home server behind Cloudflare. It works across every
repository on the account, on two $20/month subscriptions, with no API billing.

```
issue labelled agent-ready       Claude implements → PR → Codex reviews → GO/NO-GO
   + agent-priority              that ticket goes first; the worker runs one job at a time
issue labelled agent-publish     PR making that repository deployable (Dockerfile, workflow, manifest)
                                 ↓ owner merges
                                 GitHub Action builds the image → the Surface deploys it in ~2 min
                                 ↓ owner adds one Cloudflare hostname, once per app
                                 https://<slug>.clicque.de

a ticket that stops                → comment /retry <your decision> on the issue
                                 ↓ within 2 min, the decision goes back in ahead of the ticket

a deployed app that breaks       → the deployer files an agent-ready issue in that app's own
                                   repository, with its container log, and the loop above repairs it

any open pull request            → its own stack at https://pr-<n>-<slug>.clicque.de, following
  carrying a manifest              the branch, gone when the pull request is merged or closed
```

Proven end to end on 2026-09-19: issue to public URL in about ten minutes, including one automatic
`NO-GO`, a repair round on the same branch, and a `GO`.

## Where things are

| | |
| --- | --- |
| [docs/KNOWLEDGE.md](docs/KNOWLEDGE.md) | host facts, architecture, the invariants, the quirks, what is and is not proven. **Read this first.** |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | every command — daily checks, timers, pause switch, the queue, deployed apps, troubleshooting |
| [docs/TICKET-TEMPLATE.md](docs/TICKET-TEMPLATE.md) | how to write an issue an agent can act on |
| [docs/TODO.md](docs/TODO.md) | what is next |
| [deploy/templates/](deploy/templates/) | `PUBLISH.md` and the image workflow that go to app repositories |
| `agentctl.py` | the controller: registry, intake, SQLite queue, worker, review and repair loop, and the comment command channel |
| `deployctl.py` | the deployer: manifests, ports, volumes, Compose, health checks, rollback, pull request previews, and the watchdog that turns a broken app back into a ticket |
| `scripts/`, `services/` | user-level installers and the systemd units |
| `tests/` | 219 tests; the agentctl ones need Linux (`fcntl`) |

The controller runs as `claudedev` on an Ubuntu Surface with no sudo. This repository is the source
of truth; the server is installed from it.

## Getting oriented on a live system

```bash
agentctl doctor      # is everything healthy
agentctl jobs        # what has run
deployctl status     # what is deployed
```

Nothing above needs a shell once it is running: labelling an issue starts work, merging deploys it,
and a comment starting with `/retry`, `/status`, `/cancel` or `/pause` drives the queue from a
phone. `/help` on any tracked issue lists them.

`setup.sh` and `claude-remote.service` in the repository root are the **legacy** single-session
remote-control setup. They are superseded by `agentctl`/`deployctl` and are kept only for reference —
do not run them on the production host.
