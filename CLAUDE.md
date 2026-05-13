# Remote Claude Code — Surface Server

## Environment

- You are running on an Ubuntu Surface home server as the `claudedev` user.
- Your workspace is `/home/claudedev/workspace`. All projects go here.
- You have no sudo access. Do not attempt sudo commands.
- You have Docker access — use it for containerized builds and services.
- Node.js 22 (via nvm), pnpm, and npm are available.

## Dev servers

When starting dev servers (Vite, Next.js, etc.), always bind to `0.0.0.0` so they're accessible via Tailscale from the user's phone. Example:

```bash
npm run dev -- --host 0.0.0.0
```

Common ports: 3000, 5173, 8080. The user accesses them at `http://<tailscale-ip>:<port>`.

## Constraints

- Do not modify system files or attempt to install system packages.
- Install tools at user level (npm -g, pip --user, cargo install, etc.).
- Keep projects isolated — one directory per project under ~/workspace.
