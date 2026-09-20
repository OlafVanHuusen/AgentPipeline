# TODO

Everything planned through 2026-09-20 is built. See [KNOWLEDGE.md](KNOWLEDGE.md) for what is proven
on the real subscriptions, what is unit-tested only, and the open bugs.

## Next

**Turn previews on, on the real host.** The code is written and unit-tested; two things have to
be done by hand before a single preview can come up, and neither can be done from here.

1. **The wildcard hostname.** Cloudflare Zero Trust → Networks → Tunnels → the tunnel → Public
   Hostname → Add: subdomain `*`, domain `clicque.de`, service `HTTP` → `localhost:8199`. Then drag
   it to the **bottom** of the list — public hostnames match in order, and above a named app it
   would swallow that app. Nothing else in Cloudflare changes, now or per preview.
2. **The `pull_request` build, per repository.** A preview pulls the image tagged with the pull
   request's head commit, so that tag has to exist before the merge. `deploy/templates/publish.yml`
   is already updated for the monorepo — it needs copying into SurfaceDump — and the publish prompt
   now asks for it in new repositories. An app whose workflow still builds only on `main` shows
   `no image for <sha>` and nothing else happens, which is the safe way for this to be incomplete.

Then the drill, on `hello` with the worker timer off: open a pull request that changes something
visible, wait for the image, and check that one `sd-pr-<n>-hello` comes up, that the deployer
comments the URL on the pull request exactly once, that the URL serves the branch and the app's own
URL still serves `main`, that a second push moves the preview to the new commit, and that merging
takes the stack and its data directory away and says so on the pull request. Worth checking as part
of it that a fourth open pull request is refused by the cap rather than started, and that
`deployctl status` shows the preview and its URL.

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
