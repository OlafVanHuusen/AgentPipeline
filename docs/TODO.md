# TODO

Everything planned through 2026-09-20 is built. See [KNOWLEDGE.md](KNOWLEDGE.md) for what is proven
on the real subscriptions, what is unit-tested only, and the open bugs.

## Next

**Pull request preview deploys.** The deployer already picks a port, writes the Compose file,
health-checks and rolls back. Point it at *open pull requests* carrying a `deploy.json`, not only at
default branches, and each one gets its own stack at `pr-<n>-<slug>`, torn down when the pull
request is merged or closed. One wildcard hostname in Cloudflare Zero Trust, added once, replaces
the per-app click for previews — which is the whole point: a reviewer opens a URL instead of reading
a diff. Needs: a second source of manifests in `deployctl sync`, a stack lifetime tied to the pull
request's state, and a cap on how many previews may exist at once (this host has 7.6 GB of RAM).
Blocked on nothing, but `healthy()` (below) must be right first — a preview that reports healthy
while serving 500s is worse than no preview.

**Prod breakage becomes a ticket.** `deployctl` health-checks at deploy time and then stops looking.
A watchdog tick that notices an app that *was* healthy and now is not should file an issue in that
app's repository with the last container logs and the `agent-ready` label, so the runner picks it up
on the next poll. The alerting half is already proven — the rollback drill on `hello` posted the
first deploy alert this system ever sent — so this is the comment path plus `gh issue create` plus a
state bit so one outage files one ticket, never one every five minutes.

**Fix `healthy()` first.** `deployctl.py:618-621` returns `True` on any `HTTPError`, 5xx included,
so an app serving nothing but 500s is recorded healthy. Both items above lean on that function
telling the truth.

## Some day, not now

**A test gate before the review turn.** Run the repository's own test or build command in the
worktree when the author finishes, and make a failure a repair round rather than a review. One job
at a time means every review turn skipped is real throughput, and a reviewer spending a `NO-GO` on
something `npm test` already knew costs a turn on both subscriptions. Needs a per-repository command
in `repositories.json` (absent = no gate) and a decision about what a flaky test does to the repair
count.

**Scheduled tickets.** A second producer beside `agent-poll`: a `schedules.json` of recurring work —
dependency bumps weekly, a dead-link sweep monthly, "re-read AGENTS.md and correct it" quarterly —
that enqueues the same job rows the label intake does. The queue, the worker and the review loop
need no changes at all. Needs: a last-run timestamp per entry so a missed tick does not fire twice,
and a rule for what happens when the previous run of the same schedule is still open.
