#!/usr/bin/env bash
# Installs the SurfaceDump deployer for the current user. Starts nothing.
set -euo pipefail
umask 077
source_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)
install_dir="$HOME/.local/lib/remote-agents"
mkdir -p "$install_dir" "$HOME/.local/bin" "$HOME/.config/systemd/user"
install -m 644 "$source_dir/deployctl.py" "$install_dir/deployctl.py"
cat > "$HOME/.local/bin/deployctl" <<'EOF'
#!/usr/bin/env bash
# gh must be found however this is invoked. The systemd user manager's PATH does
# not include ~/.local/bin, so without this every timer run skipped the manifest
# of every registered repository with "No such file or directory: 'gh'".
export PATH="$HOME/.local/bin:$PATH"
exec python3 "$HOME/.local/lib/remote-agents/deployctl.py" "$@"
EOF
chmod 755 "$HOME/.local/bin/deployctl"
install -m 644 "$source_dir/services/surfacedump-deployer.service" \
  "$HOME/.config/systemd/user/surfacedump-deployer.service"
install -m 644 "$source_dir/services/surfacedump-deployer.timer" \
  "$HOME/.config/systemd/user/surfacedump-deployer.timer"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
systemctl --user daemon-reload
if ! docker info >/dev/null 2>&1; then
  echo "WARNING: this account cannot reach Docker; the deployer will fail." >&2
fi
cat <<'NOTE'
Installed. Nothing is deployed and the timer is NOT enabled yet.

  deployctl check    # validate the manifests on the tracked branch
  deployctl sync     # reconcile once, in the foreground
  deployctl status   # what is running now

For private ghcr images, log in once as this user:
  echo '<TOKEN>' | docker login ghcr.io -u OlafVanHuusen --password-stdin
  (classic PAT, read:packages only)

Then enable the five-minute reconcile loop:
  systemctl --user enable --now surfacedump-deployer.timer
NOTE
