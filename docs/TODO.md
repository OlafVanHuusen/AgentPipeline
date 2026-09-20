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
What used to block it is done: `healthy()` no longer calls a 5xx healthy, so a preview can no longer
come up green while serving nothing but errors.

**Prove the watchdog on the real host.** The watchdog and the ticket it files are unit-tested only.
The drill has the same shape as the rollback one: break a deployed app *without* deploying anything
— stop its container, or make it answer 503 — wait one five-minute tick, and check that exactly one
`agent-ready` issue appears in its repository with the container log in it, that the four ticks
after it add nothing, and that bringing the app back posts the recovery comment and leaves the
ticket open. Worth doing on `hello`, with the worker timer off so the ticket does not immediately
spend an agent turn.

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

**A browser for the agents.** An agent that can open the app it just changed could check its own
work — click through the page, read the console, screenshot the regression — instead of arguing
about it in a diff. Claude in Chrome is the wrong shape for this: it is an extension that pairs with
an *interactive* session and wants a signed-in desktop Chrome with per-site permissions clicked in
its own UI, and the worker runs `claude -p` on a host with no `DISPLAY`. The right shape is an MCP
browser server — `@playwright/mcp --headless`, or `chrome-devtools-mcp` if the console and network
panes matter more than driving the page. Verified on the host 2026-09-20: every shared library
Chromium needs (`libnss3`, `libatk`, `libgbm`, `libasound`, `libxkbcommon`) is already present, so it
installs its own browser under `~/.cache/ms-playwright` with no sudo; the `mcr.microsoft.com/playwright`
image is the fallback if that ever stops being true. Wiring is two edits in `agent_args`
(`agentctl.py:931-935`): `--mcp-config` on the argv, and `mcp__playwright__*` added to the
implementation tool string only — a review turn stays read-only. Needs: a reaper for the Chromium a
crashed job leaves behind, the way worktrees are already cleaned, and a decision about what the
agent is allowed to point the browser at. Logged-in sites mean stored session state on the server,
which is a different conversation. Pairs naturally with preview deploys above — a preview URL is
exactly the thing worth opening.
