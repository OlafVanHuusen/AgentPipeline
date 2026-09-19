# Remote Claude Code Server

**Current setup:** [Shared Codex + Claude getting started guide](docs/GETTING-STARTED.md). The new user-level tools support multiple repositories and a manually dispatched ticket/review queue. The legacy setup below is retained for reference; use the new guide for current installation and status.

> **Isolation correction (2026-09-16):** This is the legacy host-based setup. It is not a sandbox for a server that also runs production websites: `setup.sh` grants access to the host Docker daemon, and the service bypasses Claude's permission checks. Do not use this setup unchanged on the production host. See [the development and deployment plan](docs/REMOTE-DEVELOPMENT-PLAN.md) for the proposed Codex + Claude environment and migration steps. No server migration has been performed.

Run Claude Code as an always-on remote server on a Linux machine. Control it from your phone via the Claude app, claude.ai/code, or SSH into it for the full CLI experience.

## Architecture

```
Phone (on vacation)
  ├─ Claude app → Anthropic API → Server (claude remote-control)
  ├─ Tailscale VPN → Server:3000, :5173, etc. (webapp previews)
  └─ SSH (Termux/Blink) → Server (full CLI Claude Code)

Server (Ubuntu)
  ├─ claudedev user (no sudo, but host Docker access)
  │   ├─ ~/workspace (all projects)
  │   ├─ nvm + Node.js 22 / pnpm
  │   ├─ SSH key for GitHub access
  │   └─ claude remote-control (systemd user service, auto-restarts)
  ├─ Admin user (used for SSH setup, has sudo)
  ├─ Docker (claudedev in docker group)
  └─ Tailscale (secure access from phone)
```

## What the setup script does

`setup.sh` automates:

- Creates a `claudedev` user with no sudo access
- Installs system packages (curl, git, build-essential, Docker, Tailscale)
- Adds `claudedev` to the docker group
- Installs nvm, Node.js 22, pnpm, and Claude Code CLI (user-level)
- Generates an SSH key for GitHub access
- Configures `remoteControlAtStartup` in Claude settings
- Installs and enables the systemd user service
- Enables `loginctl linger` so the service runs without an active login session

## Quick start

### 1. Clone and run setup

SSH into your server as an admin user, then:

```bash
git clone https://github.com/OlafVanHuusen/remoteClaudeCode.git
cd remoteClaudeCode
sudo bash setup.sh
```

### 2. Manual steps after setup

These require interactive input and can't be fully scripted:

**Add GitHub SSH key** — the setup script prints a public key. Add it at https://github.com/settings/keys.

**Set git email:**
```bash
sudo -iu claudedev git config --global user.email 'you@example.com'
```

**Login to Claude** (requires Pro/Team subscription):
```bash
sudo -iu claudedev bash -c 'source ~/.nvm/nvm.sh && claude login'
```

**Accept workspace trust** (one-time prompt):
```bash
sudo -iu claudedev bash -c 'source ~/.nvm/nvm.sh && cd ~/workspace && claude'
# Type /exit after accepting the trust prompt
```

**Start the service:**
```bash
DEVUID=$(id -u claudedev)
sudo -iu claudedev bash -c "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$DEVUID/bus systemctl --user start claude-remote"
```

**Set up Tailscale:**
```bash
sudo tailscale up
# Follow the auth URL printed in terminal
tailscale ip -4  # Note this IP for phone access
```

### 3. Phone setup

#### Claude app (quick, limited features)
Open the Claude app or claude.ai/code — your server should appear as "Surface Server".

#### SSH from phone (full CLI, recommended)

Install Termux (Android) or Blink/Prompt (iOS), then:

```bash
# Install SSH
pkg install openssh

# Generate a key
ssh-keygen -t ed25519 -f ~/.ssh/phone_key -N ""
cat ~/.ssh/phone_key.pub
# → Give this to the server admin to add to authorized_keys
```

On the server, add the phone's public key:
```bash
# For admin user access
echo 'PUBLIC_KEY_HERE' >> /home/ADMIN_USER/.ssh/authorized_keys

# For direct claudedev access (no sudo needed for Claude Code)
sudo -iu claudedev bash -c "mkdir -p ~/.ssh && echo 'PUBLIC_KEY_HERE' >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"
```

Back on the phone, configure SSH:
```bash
printf 'Host surface\n    HostName TAILSCALE_IP\n    User ADMIN_USER\n    IdentityFile ~/.ssh/phone_key\n\nHost dev\n    HostName TAILSCALE_IP\n    User claudedev\n    IdentityFile ~/.ssh/phone_key\n' > ~/.ssh/config
```

Add a shortcut to launch Claude Code:
```bash
echo "alias cc='ssh -t dev \"source ~/.nvm/nvm.sh && cd ~/workspace && claude\"'" >> ~/.bashrc
source ~/.bashrc
```

Now: `ssh surface` for admin access, `ssh dev` for claudedev, or `cc` for Claude Code directly.

## Service management

Check status:
```bash
DEVUID=$(id -u claudedev)
sudo -iu claudedev bash -c "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$DEVUID/bus systemctl --user status claude-remote"
```

View logs:
```bash
sudo -iu claudedev bash -c "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$DEVUID/bus journalctl --user -u claude-remote -n 50 --no-pager"
```

Restart:
```bash
sudo -iu claudedev bash -c "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$DEVUID/bus systemctl --user restart claude-remote"
```

The service auto-restarts on crash (10s delay). The `--permission-mode bypassPermissions` flag allows Claude to execute tools without manual approval. This user is not isolated from the host: its Docker access can provide host control. Restarting the service also does not guarantee an interrupted task resumes.

## Gotchas we hit during setup

- **`claude: command not found` via sudo**: nvm isn't sourced in non-interactive shells. Always use `bash -c 'source ~/.nvm/nvm.sh && claude ...'`.
- **systemd user bus "No medium found"**: Can't access the user bus via plain `sudo -iu`. Use `DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u claudedev)/bus` instead.
- **"Enable Remote Control?" prompt blocks service**: Setting `remoteControlAtStartup: true` only affects interactive sessions. The service uses `yes y |` piped into the command to auto-accept.
- **Docker package conflicts**: If Docker is already installed from the official repo, `apt install docker.io` will conflict. The setup script checks `command -v docker` first.
- **Node path changes**: Don't hardcode paths like `~/.nvm/versions/node/v22/bin/claude` — the minor version changes. Source `nvm.sh` instead.
- **Workspace trust**: Must be accepted interactively once before the service can work.

## Security model

- `claudedev` has **no sudo access**, but ordinary Unix permissions alone do not restrict it to its home directory.
- Docker group membership permits control of the host Docker daemon, including containers that mount and modify host files. See [Docker's security documentation](https://docs.docker.com/engine/security/).
- `--permission-mode bypassPermissions` disables agent approval checks; it does not create an OS sandbox.
- Tailscale provides encrypted remote connectivity. Access policies and host firewall rules are still needed; binding previews to `0.0.0.0` can expose them on other interfaces.
- SSH key auth (no passwords over the wire)

## Files

| File | Purpose |
|------|---------|
| `setup.sh` | Main setup script (run as admin with sudo) |
| `claude-remote.service` | systemd user service for remote-control |
| `CLAUDE.md` | Workspace instructions for the remote Claude instance |
| `.gitignore` | Standard ignores |
