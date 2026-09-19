# TODO

Everything planned through 2026-09-19 is built and proven; see
[KNOWLEDGE.md](KNOWLEDGE.md) for what that means and what it does not.

The command channel is now proven on real GitHub (`/status`, `/help`, `/retry --fresh` on
`wgenial#3`), so nothing is blocking. Carried over, none of it urgent:

- **`/redeploy` and `/rollback` as comment verbs** — deliberately left out. Neither exists in
  `deployctl` as a command at all, and a manual rollback verb should not be written before the
  automatic rollback below has run once.
- **Test the rollback path** (now two things to prove at once: the roll back itself, and that the
  failed digest is held back instead of redeployed every five minutes) — force an app unhealthy *after* a working digest, on `hello`, not on a
  real app. The last unproven branch of the deployer.
- **Rotate the cloudflared tunnel token** — it is readable in the process list by any local user.
- **Per-repository controller memory** — notes written from job outcomes, injected into prompts.
- **CI gating** — a PR is reported ready without any required check having passed.
- **Prompt fix:** require the author to search for remaining occurrences of a replaced string,
  including entity-escaped forms, and report zero. Both repair rounds so far were this miss.
