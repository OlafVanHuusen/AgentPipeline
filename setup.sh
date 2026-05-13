#!/usr/bin/env bash
set -euo pipefail

# Remote Claude Code Setup — run as admin user with sudo
# Usage: sudo bash setup.sh

if [ "$EUID" -ne 0 ]; then
  echo "Error: run with sudo"
  exit 1
fi

DEVUSER="claudedev"
WORKSPACE="/home/$DEVUSER/workspace"
NODE_MAJOR="22"

echo "=== Creating $DEVUSER user ==="
if id "$DEVUSER" &>/dev/null; then
  echo "$DEVUSER already exists, skipping"
else
  useradd -m -s /bin/bash "$DEVUSER"
  echo "Created $DEVUSER"
fi

echo "=== Installing system packages ==="
apt-get update
apt-get install -y curl git build-essential

if command -v docker &>/dev/null; then
  echo "Docker already installed, skipping"
else
  apt-get install -y docker.io docker-compose-v2
fi

echo "=== Adding $DEVUSER to docker group ==="
usermod -aG docker "$DEVUSER"

echo "=== Installing Tailscale ==="
if command -v tailscale &>/dev/null; then
  echo "Tailscale already installed, skipping"
else
  curl -fsSL https://tailscale.com/install.sh | sh
fi

echo "=== Setting up $DEVUSER environment ==="
sudo -iu "$DEVUSER" bash <<'USEREOF'
set -euo pipefail

# Install nvm
if [ ! -d "$HOME/.nvm" ]; then
  curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
fi

export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"

# Install Node
nvm install 22
nvm alias default 22

# Install pnpm
npm install -g pnpm

# Install Claude Code CLI
npm install -g @anthropic-ai/claude-code

# Create workspace
mkdir -p ~/workspace

# Generate SSH key for GitHub access
if [ ! -f ~/.ssh/id_ed25519 ]; then
  mkdir -p ~/.ssh && chmod 700 ~/.ssh
  ssh-keygen -t ed25519 -C "$USER@$(hostname)" -f ~/.ssh/id_ed25519 -N ""
  ssh-keyscan github.com >> ~/.ssh/known_hosts 2>/dev/null
  echo ""
  echo ">>> Add this public key to GitHub (https://github.com/settings/keys):"
  cat ~/.ssh/id_ed25519.pub
  echo ""
fi

# Configure git
git config --global user.name "$USER"
echo "Set git user.email with: git config --global user.email 'you@example.com'"

# Pre-enable remote control so it doesn't prompt interactively
mkdir -p ~/.claude
if [ -f ~/.claude/settings.json ]; then
  python3 -c "
import json
with open('$HOME/.claude/settings.json') as f:
    s = json.load(f)
s['remoteControlAtStartup'] = True
with open('$HOME/.claude/settings.json', 'w') as f:
    json.dump(s, f, indent=2)
"
else
  echo '{"remoteControlAtStartup": true}' > ~/.claude/settings.json
fi

USEREOF

echo "=== Installing systemd user service ==="
SERVICEDIR="/home/$DEVUSER/.config/systemd/user"
mkdir -p "$SERVICEDIR"
cp "$(dirname "$0")/claude-remote.service" "$SERVICEDIR/claude-remote.service"
chown -R "$DEVUSER:$DEVUSER" "/home/$DEVUSER/.config"

echo "=== Enabling linger for $DEVUSER ==="
loginctl enable-linger "$DEVUSER"

echo "=== Enabling and starting service ==="
sudo -iu "$DEVUSER" bash <<'SVCEOF'
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
systemctl --user daemon-reload
systemctl --user enable claude-remote.service
echo "Service enabled. Start it after running 'claude login'."
SVCEOF

echo ""
echo "========================================="
echo "  Setup complete!"
echo "========================================="
echo ""
echo "Manual steps remaining:"
echo ""
echo "  1. Add the SSH public key printed above to GitHub:"
echo "     https://github.com/settings/keys"
echo ""
echo "  2. Set git email for $DEVUSER:"
echo "     sudo -iu $DEVUSER git config --global user.email 'you@example.com'"
echo ""
echo "  3. Login to Claude (interactive — requires Pro/Team subscription):"
echo "     sudo -iu $DEVUSER bash -c 'source ~/.nvm/nvm.sh && claude login'"
echo ""
echo "  4. Accept workspace trust (interactive — run once):"
echo "     sudo -iu $DEVUSER bash -c 'source ~/.nvm/nvm.sh && cd ~/workspace && claude'"
echo "     (type /exit after the trust prompt)"
echo ""
echo "  5. Start the remote-control service:"
echo "     DEVUID=\$(id -u $DEVUSER)"
echo "     sudo -iu $DEVUSER bash -c \"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/\$DEVUID/bus systemctl --user start claude-remote\""
echo ""
echo "  6. Set up Tailscale (interactive auth):"
echo "     sudo tailscale up"
echo ""
echo "  7. Get Tailscale IP:"
echo "     tailscale ip -4"
echo ""
