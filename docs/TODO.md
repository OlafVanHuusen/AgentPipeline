# TODO

Everything planned through 2026-09-20 is written. Written is not running: the last two items
below are both built and unit-tested, and neither has been installed on the Surface or proven
there. See [KNOWLEDGE.md](KNOWLEDGE.md) for what is proven on the real subscriptions, what is
unit-tested only, and the open bugs.

## Next

**The Surface is two commits behind, and the sync is owed.** Measured on 2026-09-20: the host runs
`agentctl.py` at `360842a` and `deployctl.py` at `c1308b8`. Both are missing `f91e983` (the deploy
watchdog) and `79deb2d` (previews). Ten files differ in all — both controllers, both test files,
`README.md`, the three docs, and both `deploy/templates/` files. Nothing here is urgent: the host
keeps reconciling the old way, and this is what an open pull request getting no preview URL means.
Everything in this repository is committed and pushed, so the sync is the only gap.

One correction to step 1 below before anyone follows it: **`git pull` on the host will not work.**
`~/.local/src/remote-agents` has no `.git` — it is a tarball extraction, with the running copies in
`~/.local/lib/remote-agents`. Use the `tar | ssh` route and the CRLF strip from "Syncing this
repository onto the Surface" in [OPERATIONS.md](OPERATIONS.md), then the two installer scripts. The
same fact is why the pipeline cannot be fixed by editing on the Surface: nothing there can be
committed, and the next sync overwrites it.

**Turn previews on, on the real host.** Written, unit-tested, committed and pushed as of
2026-09-20; **nothing of it is running yet**. The server has not been updated and Cloudflare has
not been touched. Three things, in this order, none of which can be done from a laptop checkout.

1. **Install it on the Surface.** Nothing about previews exists on the host until this runs, and
   the deployer keeps reconciling the old way in the meantime — so there is no hurry and no risk
   in leaving it a while.

   ```bash
   cd ~/.local/src/remote-agents
   git pull                                # CRLF quirk: see "Changing the code" in OPERATIONS.md
   python3 -m unittest discover -s tests   # 219 tests; these are the agentctl ones too
   bash scripts/install-deployer.sh        # deployctl + the deployer units
   bash scripts/install-user.sh            # agentctl: the 07:30 report counts previews separately
   ```

   Check `deployctl check` runs clean before letting the timer do it. With no `pull_request`
   images built anywhere yet (step 3), the honest expectation is that it lists the deployed apps
   and nothing else.

   **This pull brings two changes at once**, and only one of them is additive. Previews add
   stacks; the watchdog commit before it changed `healthy()` and the `served` gate inside
   `reconcile`, which is the path every *deployed* app goes through. So if something breaks after
   this sync, do not assume it is previews. `grep served ~/.local/share/surfacedump-deploy/state.json`
   before pulling says which of the two the host is already running. The preview half has its own
   off switch and does not need a revert — "If previews have to go" in
   [OPERATIONS.md](OPERATIONS.md).

2. **The wildcard hostname, once and never again.** Cloudflare Zero Trust → Networks → Tunnels →
   the tunnel → Public Hostname → Add: subdomain `*`, domain `clicque.de`, service `HTTP` →
   `localhost:8199`. Then drag it to the **bottom** of the list — public hostnames match in order,
   and above a named app it would swallow that app. When an app is added later, its entry goes
   *above* the wildcard.

   Safe to add before step 3: with no previews up, `sd-preview-router` is not running, so the
   wildcard resolves to nothing listening, which is what those names did before it existed. Once
   it is running, a name that is not a live preview answers `404 No preview is serving this
   hostname` — and seeing that on an app's own URL is the signal that the wildcard has drifted
   above it in the list.

   One level deep on purpose: Universal SSL covers `*.clicque.de` and nothing below it, so
   `pr-7-app.preview.clicque.de` would need Advanced Certificate Manager. If that ever gets paid
   for, it is a `PREVIEW_DOMAIN` constant used in `as_preview` and `retire_preview` — *not*
   `SURFACEDUMP_DOMAIN`, which would move every deployed app's hostname with it.

3. **The `pull_request` build, per repository.** A preview pulls the image tagged with the pull
   request's head commit, so that tag has to exist before the merge.
   `deploy/templates/publish.yml` is already updated for the monorepo — it needs copying into
   SurfaceDump's `.github/workflows/publish.yml` by pull request — and the publish prompt now asks
   for it in new repositories. An app whose workflow still builds only on `main` shows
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
