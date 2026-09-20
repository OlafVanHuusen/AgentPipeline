#!/usr/bin/env bash
set -euo pipefail
umask 077
source_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)
install_dir="$HOME/.local/lib/remote-agents"
mkdir -p "$install_dir" "$HOME/.local/bin" "$HOME/.config/systemd/user"
install -m 644 "$source_dir/agentctl.py" "$install_dir/agentctl.py"
install -m 755 "$source_dir/scripts/agent-env.sh" "$install_dir/agent-env.sh"
cat > "$HOME/.local/bin/agentctl" <<'EOF'
#!/usr/bin/env bash
exec "$HOME/.local/lib/remote-agents/agent-env.sh" python3 "$HOME/.local/lib/remote-agents/agentctl.py" "$@"
EOF
chmod 755 "$HOME/.local/bin/agentctl"
for agent in codex claude; do
  if [ ! -e "$HOME/.local/bin/$agent" ]; then
    cat > "$HOME/.local/bin/$agent" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
. "$HOME/.nvm/nvm.sh"
exec "$NVM_BIN/$(basename "$0")" "$@"
EOF
    chmod 755 "$HOME/.local/bin/$agent"
  fi
done
for unit in agent-worker.service agent-worker.timer agent-poll.service agent-poll.timer \
            agent-doctor.service agent-doctor.timer \
            agent-commands.service agent-commands.timer; do
  install -m 644 "$source_dir/services/$unit" "$HOME/.config/systemd/user/$unit"
done
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
systemctl --user daemon-reload
"$HOME/.local/bin/agentctl" repos
"$HOME/.local/bin/agentctl" status
cat <<'NOTE'
Installed. Both timers are installed but NOT enabled; nothing happens until you do:
  agentctl poll --dry-run                            # what the labels would queue, changes nothing
  systemctl --user enable --now agent-poll.timer     # intake: labelled issues -> queue, every 10 min
  systemctl --user enable --now agent-worker.timer   # execution: one queued job at a time
  systemctl --user enable --now agent-doctor.timer   # one health report a day, on GitHub
  systemctl --user enable --now agent-commands.timer # owner commands in GitHub comments, every 2 min
  agentctl doctor                                    # check the logins, disk, timers and queue now
  agentctl pause                                     # stop the queue, keep the usage for yourself
  agentctl resume                                    # hand it back to the agents

Intake is opt-in per issue, by label:
  agent-ready    implement this ticket in the repository holding the issue
  agent-publish  publish a repository as an app; the PR always lands in SurfaceDump
  agent-priority alongside either one: run this ticket before the others waiting.
                 Read on every poll, so it moves a ticket that is already queued,
                 and taking it off puts the ticket back in the ordinary order.
An unregistered repository is registered automatically, on its detected default
branch. Change what a new repository is registered with under "_defaults" in
~/.local/share/remote-agents/repositories.json.

Once agent-commands.timer is on, a comment by the owner that STARTS with a slash
verb runs it: /retry, /retry <decision>, /retry --fresh, /cancel, /status,
/review, /pause, /resume, /help. Nothing else in a comment is ever read. The
first pass over a repository starts its cursor at "now", so old comments are
never replayed.
NOTE
