#!/usr/bin/env bash
# Ubuntu user-level tools. Does not change Docker or system packages.
set -euo pipefail
umask 077
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/remote-agents/backups"
if systemctl --user cat claude-remote.service >/dev/null 2>&1; then
  cp -n "$HOME/.config/systemd/user/claude-remote.service" "$HOME/.local/share/remote-agents/backups/claude-remote.service.original"
  systemctl --user disable --now claude-remote.service
fi
if [ -s "$HOME/.nvm/nvm.sh" ]; then . "$HOME/.nvm/nvm.sh"; fi
export PATH="$HOME/.local/bin:$PATH"
command -v npm >/dev/null
if ! command -v codex >/dev/null; then npm install -g @openai/codex; fi

if ! command -v gh >/dev/null; then
  gh_tmp=$(mktemp -d)
  curl -fsSL https://api.github.com/repos/cli/cli/releases/latest > "$gh_tmp/release.json"
  gh_version=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tag_name"].removeprefix("v"))' "$gh_tmp/release.json")
  gh_arch=$(dpkg --print-architecture)
  gh_archive="gh_${gh_version}_linux_${gh_arch}.tar.gz"
  curl -fsSL "https://github.com/cli/cli/releases/download/v${gh_version}/${gh_archive}" -o "$gh_tmp/$gh_archive"
  curl -fsSL "https://github.com/cli/cli/releases/download/v${gh_version}/gh_${gh_version}_checksums.txt" -o "$gh_tmp/checksums"
  (cd "$gh_tmp"; grep " ${gh_archive}$" checksums | sha256sum -c -)
  tar -xzf "$gh_tmp/$gh_archive" -C "$gh_tmp"
  install -m 755 "$gh_tmp/gh_${gh_version}_linux_${gh_arch}/bin/gh" "$HOME/.local/bin/gh"
fi

if ! tmux -V >/dev/null 2>&1; then
  tmux_tmp=$(mktemp -d)
  tmux_prefix="$HOME/.local/opt/tmux"
  mkdir -p "$tmux_prefix"
  (cd "$tmux_tmp"; apt-get download tmux libutempter0 libevent-core-2.1-7t64)
  for deb in "$tmux_tmp"/*.deb; do dpkg-deb -x "$deb" "$tmux_prefix"; done
  cat > "$HOME/.local/bin/tmux" <<'EOF'
#!/usr/bin/env bash
export LD_LIBRARY_PATH="$HOME/.local/opt/tmux/usr/lib/$(gcc -dumpmachine)${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$HOME/.local/opt/tmux/usr/bin/tmux" "$@"
EOF
  chmod 755 "$HOME/.local/bin/tmux"
fi
codex --version
gh --version | head -1
tmux -V
