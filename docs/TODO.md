# TODO

Everything planned through 2026-09-19 is built and proven; see
[KNOWLEDGE.md](KNOWLEDGE.md) for what that means and what it does not.

Carried over, none of it urgent:

- **Test the rollback path** — force an app unhealthy *after* a working digest, on `hello`, not on a
  real app. The last unproven branch of the deployer.
- **Rotate the cloudflared tunnel token** — it is readable in the process list by any local user.
- **Per-repository controller memory** — notes written from job outcomes, injected into prompts.
- **CI gating** — a PR is reported ready without any required check having passed.
- **Prompt fix:** require the author to search for remaining occurrences of a replaced string,
  including entity-escaped forms, and report zero. Both repair rounds so far were this miss.
