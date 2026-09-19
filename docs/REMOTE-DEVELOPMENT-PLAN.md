# Remote development on the Surface

Superseded for immediate implementation by [CURRENT-PLAN.md](CURRENT-PLAN.md): the owner chose direct host execution until a dedicated development laptop is available. This document retains the longer-term isolation and deployment options.

Status: proposed architecture, 2026-09-16. Repository cloned and inspected at `c7aace2`. No server connection, provisioning, deployment, or credential changes performed.

## Objective

Run Codex and Claude Code on the home server, control them from a phone or laptop, let them implement prepared tickets while the owner is away, and deploy changes through GitHub. Protect the two existing game websites from development commands, dependency scripts, and resource exhaustion.

The repository describes Ubuntu, Tailscale, Docker, and a `claudedev` user. These are repository claims, not a verified inventory of the current server. Confirm OS, Surface model, RAM, disk space, virtualization support, remote access, and account subscriptions before provisioning.

## Findings in the current setup

- `setup.sh` adds `claudedev` to the host `docker` group. This permits host control through Docker, including host filesystem mounts and changes to production containers. Lack of sudo does not compensate. [Docker security](https://docs.docker.com/engine/security/)
- `claude-remote.service` bypasses permissions, pipes `yes y` into the process, and starts sessions in a shared directory. This is unsuitable as the production isolation boundary.
- There are no configured CPU, memory, storage, or network isolation limits for development.
- The generated GitHub key is intended as an account key, so it may reach more repositories than the agents need.
- Codex is not installed. There is no durable ticket queue, task recovery, or tested deployment/rollback contract.
- `CLAUDE.md` is guidance, not a security control. Its instruction to bind previews to all interfaces requires firewall restrictions. The setup script also does not copy this file to the workspace it creates.

If this setup is already running on the Surface, migrate the agent out of the production host account. Removing Docker group membership alone leaves existing sessions with their old supplementary groups; stop/restart those sessions as part of the migration. Preserve in-flight work first. Audit separately for production mounts, credentials, SSH access, and other privileges.

## Recommended architecture

```mermaid
flowchart TD
    Phone[Phone or laptop] -->|Private SSH / native remote UI| Dev
    subgraph Surface[Surface home server]
      Dev[Development VM: Codex + Claude + dev Docker]
      Deploy[Restricted production deployer]
      Sites[Existing website containers and data]
      Deploy --> Sites
    end
    Dev -->|Feature branches and PRs| GitHub[GitHub]
    GitHub --> CI[Hosted CI: tests and image builds]
    CI --> Registry[GHCR: immutable image digests]
    Registry -->|Approved release pulled| Deploy
    Visitors[Visitors] --> Cloudflare[Cloudflare]
    Cloudflare --> Sites
```

Use one dedicated Linux VM initially, with a Docker engine inside it for development Compose stacks. On a compatible Ubuntu host, KVM/libvirt is a candidate. Do not reinstall the Surface or migrate the websites just to start this project. A VM gives a separate kernel and a clearer boundary than ordinary containers on the production kernel, although it still shares hardware and requires maintenance.

Provisional sizing: start with one active agent task, 2 vCPUs and 4 GB RAM only if measured production headroom supports it. A 16 GB Surface is a much easier fit than a 4 GB model; on 8 GB, measure normal and peak usage first. Cap the VM's disk allocation and I/O as well as CPU/RAM. Leave capacity for the host and both websites. Hosted CI should do expensive release builds.

The VM must have no production directories, host Docker socket, production database credentials, deployment SSH keys, Cloudflare admin tokens, or broad GitHub credentials. Use separate development databases with synthetic data. Agents may control the VM's Docker engine; that permission still means the VM itself should be treated as disposable.

Give the VM its own Tailscale identity. Allow the owner's phone/laptop to reach its SSH and preview ports. Deny VM-initiated access to production management interfaces and other private networks at the host/hypervisor boundary, including IPv6 paths. NAT alone is not this firewall. Restrict Tailscale grants too; permissions on the tailnet do not cover a separate LAN route. [Tailscale access and SSH](https://tailscale.com/docs/features/tailscale-ssh)

Keep public website access through Cloudflare. A reverse proxy does not isolate local processes from Docker, files, or databases. Development previews should be private by default, with explicit interface binding or SSH forwarding.

If a VM cannot fit, consider a separate small development machine or hosted agent environments. Rootless containers on the Surface are a lower-overhead fallback, with weaker separation because they share the host kernel; do not substitute privileged containers or mount the production Docker socket. Running both agents in one VM also does not isolate their credentials from each other. Separate VMs or hardened per-job environments can come later if that becomes necessary.

## Remote use: first make the simple path reliable

| Agent | Laptop | Phone | Unattended work |
| --- | --- | --- | --- |
| Codex | CLI over SSH; desktop SSH project integration where available | SSH client over Tailscale as the baseline; native Remote requires a supported desktop relay | `codex exec` under a supervised job runner |
| Claude Code | CLI over SSH or supported desktop connection | Native Claude Remote Control; SSH fallback | `claude -p` under a supervised job runner |

Claude Remote Control keeps execution on the server and exposes the session through Claude web/mobile. It requires supported subscription authentication, not an API key. Complete login and workspace trust interactively, then run the service in the development VM. For multiple sessions, use per-repository worktrees and low capacity rather than sharing one checkout. Check installed CLI flags before replacing the old unit. [Claude Remote Control](https://code.claude.com/docs/en/remote-control)

Codex desktop supports SSH projects with Codex installed and authenticated on the remote host. Current phone Remote documentation describes a connected Mac/Windows desktop; an SSH development environment is reached through that desktop host. Do not assume a headless Linux CLI alone supplies the native phone interface. Use Tailscale + SSH + tmux when an always-on desktop relay is unavailable. [Codex SSH and Remote](https://learn.chatgpt.com/docs/remote-connections)

Use tmux for interactive CLI continuity across SSH disconnects. It does not recover tasks after a reboot. Run services/jobs under systemd, record state on disk, and explicitly implement recovery. Avoid automatically answering prompts with `yes`; finish initial authentication and trust setup deliberately. Keep normal agent permission controls during bring-up, then tune unattended permissions inside the verified isolation boundary.

## GitHub and deployment

Recommended flow: issue -> agent branch -> pull request -> independent CI -> merge/release authorization -> image build -> GHCR -> Surface pulls approved digests -> health checks -> record success or rollback.

Agents get repository-scoped credentials for the selected repositories and feature branches. Prefer a GitHub App with short-lived tokens for a future controller; a narrowly scoped credential is sufficient for initial interactive work. Enforce branch/ruleset restrictions outside the agent. The agent identity must not bypass main-branch protection, approve its own release, change the deployment repository, or administer the repository. Verify that the selected repository visibility/plan supports the intended enforcement.

The current workflow builds repository-controlled code directly on the production self-hosted runner. A runner with production Docker access is privileged infrastructure. Do not schedule PR builds or agent work there. [GitHub secure Actions use](https://docs.github.com/en/actions/reference/security/secure-use)

Near-term improvements while preserving the deployment approach:

1. Restrict deployment to the intended protected branch and trusted operators. `workflow_dispatch` alone is not a branch restriction. Serialize deployments per website and avoid canceling an in-progress deployment.
2. Stop interpolating secret contents into shell source. If keeping the env-file approach temporarily, pass the secret through a step environment variable and write it with `printf '%s' "$ENV_PROD_FILE"` under `umask 077`. Define its cleanup/lifetime explicitly, including whether Compose bind-mounts it. Prefer production-owned env files outside the checkout.
3. Move tests and image builds to GitHub-hosted runners. Deploy the tested image digest, using fixed production Compose definitions. Do not execute an arbitrary branch's Compose file on production; it can add host mounts and privileges.
4. Keep deploy authority in a separately controlled deployment repository or production-owned pull service. Permit only known applications and approved release digests. Labels on a self-hosted runner are routing controls, not sufficient authorization.
5. Add readiness checks and retain the previous release digests. Image rollback does not undo database migrations; use backups and backward-compatible migrations, and gate destructive migrations separately.
6. Replace blanket per-deploy pruning with bounded retention. The present `docker image prune -f` removes dangling images, which can include an untagged previous build needed for rollback.

Longer term, a small production-owned pull service avoids a general-purpose Actions runner on production. It polls a protected release manifest, validates application names and digests, and invokes a fixed deployment script. This can stay simple for two websites; Kubernetes is unnecessary here.

Initially, agents may prepare PRs autonomously and the owner approves production releases from the phone. Later, explicitly chosen low-risk changes can auto-merge/deploy when required checks pass. Neither the agent's claim that tests passed nor an agent-writable label should be the sole release gate.

## Hiking workflow

Prepare small issues with observable acceptance criteria, scope limits, test commands, and dependencies. See [ticket template](TICKET-TEMPLATE.md). Each issue should be doable without a mid-task product decision.

Start with a manually launched job for one prepared issue. Once reliable, add a trusted controller outside the agent's writable workspace that polls allowlisted repositories for an owner-applied `agent-ready` label. It verifies the actor/authorization, leases the issue, assigns a fresh branch and worktree, and dispatches one agent. Public issue text and comments are task data, not authority to execute commands or deploy.

Persist states such as queued, running, blocked, PR ready, and failed, with issue/repository IDs, branch, base commit, run ID, timestamps, exit status, and PR URL. Use durable leases and idempotent PR creation to prevent duplicate work after a restart. Stale runs should be reconciled, not blindly rerun. Keep the controller and its policy out of reach of generated code.

Enforce a wall-clock deadline, concurrency limit, retry limit, and available provider spending/usage controls. A prompt saying "stay under budget" is not enforcement. Start with one task at a time on the Surface. Save logs with restricted permissions and bounded retention; scrub secrets before publishing summaries. Notify only for a completed PR, a real blocker, or failure.

Codex supports scripted runs with `codex exec`, explicit sandbox configuration, JSONL events and a final-message file. Use a bounded worker process and keep credentials out of repository-controlled CI steps. [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)

Claude supports `claude -p`, structured output, and pre-approved tool lists. For unattended work, permission denials must become a recorded blocker rather than an infinite retry. Its current bare mode requires API authentication and skips subscription credentials, so choose the invocation based on the user's actual authentication. [Claude programmatic use](https://code.claude.com/docs/en/headless)

Give each project concise `AGENTS.md` and `CLAUDE.md` instructions: how to install dependencies, start services, run meaningful checks, and produce a reviewable PR. Independent CI verifies the result. Do not have two agents edit the same checkout. A second review pass can help, but tests and external permissions remain necessary.

## Implementation sequence and acceptance

1. **Inventory:** confirm OS, RAM, disk headroom, KVM availability, access method, existing runner privileges, website repositories, and auth preference. Suggested read-only Linux commands: `cat /etc/os-release`, `free -h`, `df -h /`, `lscpu`, `ls -l /dev/kvm`, and `id claudedev`. Do not collect `.env` files or tokens.
2. **Isolation:** provision the VM and external firewall/resource rules. Verify it cannot reach production management ports or access production mounts, credentials, or the host Docker daemon. Test host CPU/RAM pressure under a bounded development build while monitoring website health.
3. **Interactive milestone:** install/authenticate both CLIs in the VM, clone one test repository, make a change, run tests, and push a branch. Confirm phone/laptop access and reconnect after disconnect. Verify production is unaffected.
4. **Supervision:** replace the legacy remote service with per-project configuration. Test logout, network loss, reboot, expired auth, disk pressure, and recovery. Make session restart distinct from task resume.
5. **One autonomous ticket:** run a bounded job through to a PR with independent CI and persistent result state. Test failure and cancellation before adding polling.
6. **Deployment:** prepare one site's image-build workflow and fixed deploy/rollback script using its actual Compose file. Exercise on staging before production, then migrate the second site.

Next inputs: confirmed server inventory/access details, preferred phone interface, subscription versus API usage, and the two website repositories/Compose definitions. These determine executable provisioning and deployment configuration; this document does not claim those are implemented.
