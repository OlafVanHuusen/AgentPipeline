#!/usr/bin/env python3
"""Reconcile the apps declared in the SurfaceDump monorepo onto this host.

Runs as the owner's automation, never inside an agent job: agents write the
manifest and compose file in a pull request, the owner merges, and this brings
the result up. An OPEN pull request carrying a manifest gets a preview stack of
its own, so the merge decision can be made against a URL. Structurally bounded -
it only ever touches Compose projects it named itself, only from a manifest in a
source it was told about, and only ports inside the reserved range - so it
cannot reach the production website stacks.

Standard library only.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

# SurfaceDump holds mini projects that have no repository of their own. Every
# other app is declared by a manifest in its own repository, listed in registry.json.
REPOSITORY = os.environ.get('SURFACEDUMP_REPO', 'OlafVanHuusen/SurfaceDump')
# Who to mention when a deploy needs a person. Derived, so there is one place
# the account name is written down.
OWNER = REPOSITORY.split('/')[0]
BRANCH = os.environ.get('SURFACEDUMP_BRANCH', 'main')
MANIFEST = 'deploy.json'
# An app published before the manifest was renamed still carries the old name.
# A deployed app must never need a commit just to keep being deployed, so both
# names are read and only the new one is ever asked for.
MANIFEST_NAMES = (MANIFEST, 'surfacedump.json')
DOMAIN = os.environ.get('SURFACEDUMP_DOMAIN', 'clicque.de')
REPO_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$')
# Every managed stack is named sd-<slug>; nothing outside that prefix is ever
# inspected, stopped or removed.
PREFIX = 'sd-'
PORT_RANGE = (8100, 8199)
SLUG = re.compile(r'^[a-z0-9][a-z0-9-]{0,31}$')
HEALTH_TIMEOUT = 90
HEALTH_INTERVAL = 3
# The watchdog's own patience, spent between deploys rather than during one. Short
# on purpose: every app already up is probed on every tick, and a deploy-length
# wait per app would push one reconcile past the five minutes until the next.
# Still long enough for a few retries, so one bad response is not an outage.
WATCH_TIMEOUT = 15
# What a watchdog ticket is labelled with, so the runner's poll picks it up like
# any other ticket. The intake label belongs to agentctl, not to this file; a
# second name for the same thing is how the two would drift apart.
TICKET_LABEL = 'agent-ready'
TICKET_LOG_LINES = 60
# One stack per open pull request that carries a manifest, so a reviewer opens a
# URL instead of reading a diff. Capped because this host has 7.6 GB of RAM and a
# preview is a whole container; the cap only ever refuses a NEW preview, so one
# already serving is never torn down to make room for a newer branch.
PREVIEWS = os.environ.get('SURFACEDUMP_PREVIEWS', '1').lower() not in ('0', 'no', 'off', 'false')
PREVIEW_MAX = int(os.environ.get('SURFACEDUMP_PREVIEW_MAX', '3'))
# Previews share ONE Cloudflare hostname - a wildcard, added once - and this
# reverse proxy is what turns that one hostname back into the right port. It is a
# managed stack like any other, so the sd- boundary still holds.
ROUTER_SLUG = 'preview-router'
ROUTER_IMAGE = os.environ.get('SURFACEDUMP_ROUTER_IMAGE', 'nginx:1.27-alpine')
# The top of the reserved range, kept out of the pool so no app is ever given it.
ROUTER_PORT = PORT_RANGE[1]
# An app may raise its own deadline: a first start that seeds a volume or fetches
# data legitimately takes longer than a restart. Capped so one slow app cannot eat
# the deployer unit's own TimeoutStartSec and stall every other app behind it.
HEALTH_TIMEOUT_MAX = 900
# An app may declare the names of the values it needs; the values themselves live
# only here, on the host, outside the repository and outside every agent job.
SECRET_NAME = re.compile(r'^[A-Z][A-Z0-9_]{0,63}$')
# An app may also declare names of directories it needs to keep between
# deployments. The directories live on the host, never in the repository.
VOLUME_NAME = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
SECRET_HEADER = ('# Values for one SurfaceDump app, read by the deployer only.\n'
                 '# One NAME=value per line, no quotes needed, no line breaks in a value.\n'
                 '# Written by: deployctl secrets <slug> NAME=value\n')


def root():
    return Path(os.environ.get('SURFACEDUMP_HOME',
                               '~/.local/share/surfacedump-deploy')).expanduser()


def run(argv, cwd=None, timeout=600, env=None, check=True):
    result = subprocess.run(argv, cwd=cwd, text=True, timeout=timeout,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env={**os.environ, **(env or {})})
    if check and result.returncode:
        raise RuntimeError(f'{argv[0]} {argv[1] if len(argv) > 1 else ""} failed '
                           f'(exit {result.returncode}): {result.stdout.strip()[-400:]}')
    return result.stdout.strip()


def secrets_home():
    return Path(os.environ.get('SURFACEDUMP_SECRETS', '~/.config/surfacedump')).expanduser()


def env_file(slug):
    return secrets_home() / (slug + '.env')


def is_preview(app):
    """Whether this app is a pull request preview rather than the app itself."""
    return bool(app.get('preview'))


def secrets_slug(app):
    """Whose values this stack runs with: a preview borrows the app's own.

    A preview with an env file of its own would sit waiting for values the owner
    has already set once, which is the same as having no previews. The trade is
    deliberate and written down: a preview runs unreviewed code with the real
    values, and an app that cannot accept that says `"preview": false` in its
    manifest. Its *data* is never shared - the preview gets its own empty
    directories, so nothing it does can reach what production keeps.
    """
    return app.get('secrets_slug') or app['slug']


def ensure_env_file(slug):
    """The app's env file, created empty and private if it does not exist yet.

    It always exists because compose resolves `env_file` before it starts, and a
    missing file is a hard error there rather than an empty environment.
    """
    home = secrets_home()
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    path = env_file(slug)
    if not path.exists():
        path.write_text(SECRET_HEADER)
    path.chmod(0o600)
    return path


def load_secrets(path):
    """Names and values in an env file. Never printed, only compared against."""
    values = {}
    if not path.exists():
        return values
    for line in path.read_text(errors='replace').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        name, _, value = line.partition('=')
        name = name.strip()
        if name.startswith('export '):
            name = name[len('export '):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        values[name] = value
    return values


def save_secrets(path, values):
    temp = path.parent / (path.name + '.tmp')
    temp.write_text(SECRET_HEADER + ''.join(f'{name}={values[name]}\n'
                                            for name in sorted(values)))
    temp.chmod(0o600)
    temp.replace(path)
    path.chmod(0o600)


def missing_secrets(app):
    """Declared names with no value on this host. Deploying before that flaps."""
    declared = app.get('secrets') or []
    if not declared:
        return []
    values = load_secrets(env_file(secrets_slug(app)))
    return [name for name in declared if not values.get(name, '').strip()]


def announce(app):
    """Tell the issue that asked for this app that it is up, and what is left to do."""
    issue = app.get('issue')
    if not issue:
        return ''
    body = ('`' + app['slug'] + '` is deployed and answering its health check.\n\n'
            '**One step left, and it is yours:** Cloudflare Zero Trust -> Networks -> Tunnels -> '
            'your tunnel -> Public Hostname -> Add\n'
            f'- Subdomain: `{app["slug"]}`\n'
            f'- Domain: `{DOMAIN}`\n'
            f'- Service: `HTTP` -> `localhost:{app["port"]}`\n\n'
            f'Until you do that it is reachable only on the host itself, at '
            f'`http://127.0.0.1:{app["port"]}`.\n'
            'It keeps itself current: every push to the default branch rebuilds the image and the '
            'next reconcile pulls it.')
    react(issue, 'done')
    return say(issue, body)


# The agent runner marks a ticket with a reaction as it moves; a deploy is the
# last step of that same ticket, so it speaks the same eight-reaction language
# rather than inventing a second one.
REACTIONS = {'done': 'hooray', 'blocked': 'confused'}
REACTION_MARKS = ('eyes', 'rocket', 'hooray', 'confused', '+1', '-1')


def issue_ref(issue):
    """(repository, number) from the issue URL an app was published from."""
    parts = (issue or '').rstrip('/').split('/')
    if len(parts) < 4 or parts[-2] != 'issues' or not parts[-1].isdigit():
        return '', ''
    return parts[-4] + '/' + parts[-3], parts[-1]


def react(issue, mark):
    """Leave one lifecycle reaction on the issue that asked for this app."""
    repo, number = issue_ref(issue)
    if not repo:
        return
    want = REACTIONS.get(mark or '', '')
    path = '/repos/%s/issues/%s/reactions' % (repo, number)
    try:
        mine = json.loads(quiet(['api', path]) or '[]')
    except ValueError:
        return
    for found in mine:
        if ((found.get('user') or {}).get('login') != OWNER
                or found.get('content') not in REACTION_MARKS):
            continue
        if found.get('content') == want:
            want = ''
        else:
            quiet(['api', '--method', 'DELETE', '%s/%s' % (path, found['id'])])
    if want:
        quiet(['api', '--method', 'POST', path, '-f', 'content=' + want])


def quiet(argv):
    """A gh call whose failure changes nothing. Returns its output, never raises."""
    try:
        result = subprocess.run(['gh'] + argv, capture_output=True, text=True, timeout=30)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ''
    return result.stdout if not result.returncode else ''


def say(issue, body):
    """Comment on the issue that asked for an app. Best effort, never raises."""
    try:
        result = subprocess.run(['gh', 'issue', 'comment', issue, '--body', body],
                                text=True, capture_output=True, timeout=60)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return f' (could not comment on {issue}: {error})'
    return '' if result.returncode == 0 else f' (could not comment on {issue})'


def say_pr(url, body):
    """Comment on a pull request. Same contract as say(): best effort, never raises.

    A separate gh noun rather than a flag on say(): `gh issue comment` refuses a
    pull request URL, and a preview only ever speaks on the pull request it
    belongs to - never on the issue that asked for the app.
    """
    try:
        result = subprocess.run(['gh', 'pr', 'comment', url, '--body', body],
                                text=True, capture_output=True, timeout=60)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return f' (could not comment on {url}: {error})'
    return '' if result.returncode == 0 else f' (could not comment on {url})'


def announce_preview(app):
    """Say on the pull request where its preview is. Once, like announce()."""
    pull = app['preview']
    return say_pr(pull['url'], (
        f'Preview of `{pull["base"]}` from this pull request: https://{app["hostname"]}\n\n'
        'It follows the head of this branch - every push builds a new image and the preview '
        'picks it up within about five minutes - and it is taken down when this pull request '
        f'is merged or closed. On the host it is `localhost:{app["port"]}`.\n\n'
        'It runs with the values the owner has set for this app on the server, and with its own '
        'empty data directories, so nothing it does touches what the deployed app keeps.'))


# A deploy that succeeds says so on the issue the owner is already watching. A
# deploy that fails used to say nothing at all, which made a broken deploy look
# exactly like a slow one - and the only thing that ever mentioned it was the
# 07:30 health report, the next morning.
TROUBLE = {
    'failed': ('could not be deployed',
               'The reconcile runs again in five minutes, so a temporary cause clears by itself. '
               'On a **first** deploy the usual cause is that the image was never built - check '
               'the Actions tab of the repository. Nothing is serving for it in the meantime.'),
    'rolled-back': ('went unhealthy on its new image and was rolled back',
                    'The previous image is serving again, so the app is up - but the latest '
                    'commit is **not** live. The failed image is held back until a new one is '
                    'pushed, so nothing flaps. Push a fix and it deploys itself.'),
    'down': ('never answered its health check, and its stack was stopped',
             'There was no earlier working image to fall back to, so nothing is serving. Push a '
             'fix and the next reconcile brings it up.'),
}


def alert(app, entry, kind, detail):
    """Tell the issue an app is in trouble - once per change of kind, not per tick."""
    issue = app.get('issue')
    was = entry.get('alerted', '')
    entry['alerted'] = kind
    if was == kind:
        return ''
    headline, guidance = TROUBLE[kind]
    if is_preview(app):
        # Never @ the owner and never the app's own issue: a preview that will
        # not come up is the pull request's problem, and the pull request is
        # where the person who can fix it is already looking.
        return say_pr(app['preview']['url'],
                      f'The preview for this pull request {headline}.\n\n**{detail}**\n\n'
                      'The deployed app is untouched - a preview is its own stack, its own port '
                      'and its own data. Push a fix and the next reconcile tries again, within '
                      'about five minutes.')
    if not issue:
        return ''
    react(issue, 'blocked')
    return say(issue, f'@{OWNER} `{app["slug"]}` {headline}.\n\n'
                      f'**{detail}**\n\n{guidance}\n\n'
                      f'`deployctl status` on the runner shows it, and the daily health report '
                      f'keeps listing it until it is healthy again.')


def recovered(app, entry):
    """Close the loop on an alert, so silence never has to be interpreted."""
    issue = app.get('issue')
    if not entry.get('alerted'):
        return ''
    if is_preview(app):
        return say_pr(app['preview']['url'],
                      f'The preview is up again: https://{app["hostname"]}')
    if not issue:
        return ''
    react(issue, 'done')
    return say(issue, f'`{app["slug"]}` is healthy again and serving on '
                      f'`localhost:{app["port"]}`. Nothing further is needed.')


# A lookup answered once per run. A repository this cannot read counts as public,
# because that is the guess that cannot leak a log line.
_VISIBILITY = {}


def public_repo(name):
    """Whether a repository is public. Anything unknown, unreachable or odd is."""
    if name not in _VISIBILITY:
        try:
            found = json.loads(quiet(['repo', 'view', name, '--json', 'visibility']) or '{}')
            _VISIBILITY[name] = str(found.get('visibility') or '').upper() != 'PRIVATE'
        except (ValueError, AttributeError):
            _VISIBILITY[name] = True
    return _VISIBILITY[name]


def ticket_repo(app):
    """The repository a breakage ticket belongs in: the one that declares the app.

    An app from the monorepo carries `<owner>/<repo> apps/<slug>` as its origin,
    an app with a repository of its own carries just the name; both answer here.
    """
    name = (app.get('origin') or '').split(' ')[0]
    return name if REPO_NAME.match(name) else ''


def redact(slug, text):
    """Blank out any value this host holds for the app before the text leaves it.

    A container log is written by code nobody here reviewed, and an app that logs
    its own configuration on startup is not unusual. Values shorter than four
    characters are left alone: replacing those would shred the log without
    protecting anything worth protecting.
    """
    for name, value in load_secrets(env_file(slug)).items():
        if len(value.strip()) >= 4:
            text = text.replace(value.strip(), f'<{name} redacted>')
    return text


def container_logs(app, image):
    """The tail of this app's own log, so a ticket carries its evidence with it."""
    try:
        text = run(['docker', 'compose', '-p', PREFIX + app['slug'], '-f', str(app['compose']),
                    'logs', '--no-color', '--timestamps', '--tail', str(TICKET_LOG_LINES)],
                   cwd=app['directory'], timeout=120, check=False,
                   env={'SD_IMAGE': image, 'SD_PORT': str(app['port']),
                        'SD_ENV_FILE': str(env_file(app['slug'])),
                        'SD_DATA': str(data_dir(app['slug']))})
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return f'(the container log could not be read: {error})'
    return redact(secrets_slug(app), text)[-4000:] or '(the container has printed nothing)'


def file_ticket(app, entry, detail):
    """File one ticket for one outage, in the repository that owns the app.

    Deliberately one per outage and not one per tick: the repair is a pull request
    written by the runner, and a second ticket while the first is open would put a
    second agent on the same fault. Cleared when the app answers again, so a later
    outage is a new ticket rather than silence.
    """
    repo = ticket_repo(app)
    if not repo or entry.get('ticket'):
        return ''
    digest = (entry.get('digest') or app['image']).split('@')[-1][:19]
    evidence = ('The container log is not attached: this repository is public, and the log is '
                'written by code nobody vetted for what it prints. It is on the host, under '
                '`docker compose -p ' + PREFIX + app['slug'] + ' logs`.'
                if public_repo(repo) else
                'Last lines of the container log:\n\n```\n'
                + container_logs(app, entry.get('digest') or app['image']) + '\n```')
    body = (f'`{app["slug"]}` was deployed and answering its health check, and now is not. '
            'Found between two deploys rather than at deploy time, so the image did not '
            'change - something the running app depends on did.\n\n'
            f'- Health check: `GET http://127.0.0.1:{app["port"]}{app.get("health", "/")}`\n'
            f'- What it answers now: **{detail}**\n'
            f'- Running image: `{digest}`\n'
            f'- First noticed: {time.strftime("%Y-%m-%d %H:%M", time.localtime())}\n\n'
            + evidence + '\n\n'
            'Find the cause and open a pull request here. Nothing needs deploying by hand: the '
            "merged image is built by this repository's own workflow and picked up within five "
            'minutes. The stack was left running, so if it recovers by itself a comment here will '
            'say so - that is a fact about the symptom, not a reason to close this.')
    quiet(['label', 'create', TICKET_LABEL, '--repo', repo, '--color', 'd93f0b',
           '--description', 'Queued for the agent runner'])
    # A refused connection arrives as a whole `urlopen` error; a title is a line.
    headline = ' '.join(str(detail).split())[:80]
    url = quiet(['issue', 'create', '--repo', repo, '--label', TICKET_LABEL,
                 '--title', f'{app["slug"]} is not serving: {headline}', '--body', body]).strip()
    if not url:
        # Nothing was filed, so nothing is recorded as filed and the next tick
        # tries again. A ticket that failed to be written must never read as sent.
        return f' (could not file a ticket in {repo})'
    entry['ticket'] = url
    return ' (filed ' + url + ')'


def mend(app, entry, deployed=False):
    """Say on the breakage ticket that the app came back, and stop tracking it.

    Never closes it. A ticket the runner may already be working is not this
    function's to resolve, and an outage that ended by itself is the part of the
    report a person most wants to read.
    """
    url = entry.get('ticket', '')
    entry['ticket'] = ''
    if not url:
        return ''
    why = ('A new image was deployed and answers the health check, so this may already be fixed - '
           'say so here and close it if that was the cause.' if deployed else
           'This is on the same image, with nothing deployed in between, which makes the fault '
           'intermittent rather than gone. The cause is still open.')
    return say(url, f'`{app["slug"]}` is answering its health check again. ' + why)


def watch(app, known):
    """One probe of an app already running its current image. Returns a report note.

    The deploy-time check used to be the only look this system ever took: between
    two deploys an app could serve 500s for a week and the state file would still
    say healthy. The stack is deliberately left alone here - the container's own
    restart policy is the recovery path, and an app that has been up for a month
    must not be torn down over one bad tick.

    A preview is never watched. It is a branch, not production: filing a ticket
    would put a second agent on code that is already in review, and the pull
    request is the place that breakage belongs.
    """
    if is_preview(app):
        return ''
    entry = known.setdefault(app['slug'], {})
    ok, detail = healthy(app, WATCH_TIMEOUT)
    if ok and entry.get('healthy', True):
        # The ordinary tick. `updated` is left where it is on purpose: it is when
        # this app was last deployed, and overwriting it every five minutes would
        # take that answer away from `deployctl status`.
        return ''
    entry['updated'] = time.time()
    if ok:
        entry['healthy'] = True
        entry['detail'] = f'healthy again ({detail})'
        return '; healthy again' + mend(app, entry)
    entry['healthy'] = False
    entry['detail'] = f'UNHEALTHY between deploys: {detail}'
    return f'; UNHEALTHY ({detail})' + file_ticket(app, entry, detail)


def data_home():
    return Path(os.environ.get('SURFACEDUMP_DATA',
                               '~/.local/share/surfacedump-data')).expanduser()


def data_dir(slug):
    return data_home() / slug


def ensure_volumes(app):
    """Create this app's persistent directories and return their parent.

    The tree above them is traverse-only (0711) so no other account on the host
    can list what apps exist or read a filename, while the leaf directories are
    world-writable because a container may run as any uid and Docker would
    otherwise create the bind mount itself, owned by root.
    """
    parent = data_dir(app['slug'])
    for path, mode in ((data_home(), 0o711), (parent, 0o711)):
        path.mkdir(parents=True, exist_ok=True)
        set_mode(path, mode)
    for name in app.get('volume_names') or []:
        volume = parent / name
        volume.mkdir(exist_ok=True)
        set_mode(volume, 0o777)
    return parent


def set_mode(path, mode):
    """Give `path` `mode`, unless a container has already taken it over.

    An entrypoint that chowns its mount to the uid it drops to leaves the
    directory owned by another account, and chmod is then EPERM on every later
    reconcile even though nothing is wrong: the container owns the directory it
    writes. Only a mode this account could fix and did not is an error, and it is
    a RuntimeError so one volume cannot end the whole reconcile.
    """
    info = path.stat()
    if stat.S_IMODE(info.st_mode) == mode:
        return
    try:
        path.chmod(mode)
    except OSError as error:
        if os.name == 'posix' and info.st_uid != os.getuid():
            return
        raise RuntimeError(f'cannot set mode {mode:o} on {path}: {error}')


def registry_path():
    return root() / 'registry.json'


def registry():
    """Repositories that declare an app of their own: {repo: {branch, issue, added}}."""
    try:
        data = json.loads(registry_path().read_text()) if registry_path().exists() else {}
    except (OSError, ValueError):
        print('registry.json is unreadable; treating it as empty', file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def save_registry(data):
    temp = root() / 'registry.json.tmp'
    temp.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')
    temp.replace(registry_path())


def register(repo, branch, issue):
    """Start looking for a manifest in `repo`. Deploys nothing by itself.

    The manifest is read from the default branch, so a repository can be
    registered the moment its publish pull request is opened: nothing happens
    until that pull request is merged, and the merge needs no second step.
    """
    if not REPO_NAME.match(repo or ''):
        raise ValueError('Use a GitHub owner/repository name: ' + str(repo))
    data = registry()
    entry = dict(data.get(repo) or {})
    entry['branch'] = branch or entry.get('branch') or BRANCH
    if issue:
        entry['issue'] = issue
    entry.setdefault('added', time.time())
    data[repo] = entry
    save_registry(data)
    print(f'Registered {repo}: reading {MANIFEST} from {entry["branch"]}')
    return 0


def forget(repo):
    data = registry()
    if data.pop(repo, None) is None:
        raise RuntimeError('Not registered: ' + str(repo))
    save_registry(data)
    print(f'Forgot {repo}. Its stack comes down on the next sync.')
    return 0


def remote_file(repo, path, ref):
    """(text, error) for one file at one ref. text is None when it is not there.

    One unreachable repository must never stop the reconcile, so even gh being
    absent from PATH comes back as an error string rather than an exception. A
    ref is a branch name or a commit sha alike, which is what lets a pull
    request's head be read exactly the way a default branch is.
    """
    try:
        result = subprocess.run(['gh', 'api', '-H', 'Accept: application/vnd.github.raw',
                                 f'/repos/{repo}/contents/{path}?ref={ref}'],
                                text=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        return None, str(error)[:200]
    if not result.returncode:
        return result.stdout, ''
    output = ' '.join((result.stdout + result.stderr).split())
    if '404' in output or 'Not Found' in output:
        return None, ''
    return None, output[:200]


def remote_manifest(repo, ref):
    """(text, error) for a repository's own manifest, under either of its names."""
    for name in MANIFEST_NAMES:
        text, error = remote_file(repo, name, ref)
        if text is not None or error:
            return text, error
    return None, ''


def state_path():
    return root() / 'state.json' 


def state():
    path = state_path()
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(data):
    temp = root() / 'state.json.tmp'
    temp.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')
    temp.replace(state_path())


def checkout():
    """A clean checkout of the tracked branch. Local edits are never preserved."""
    work = root() / 'repo'
    root().mkdir(parents=True, exist_ok=True)
    if not (work / '.git').exists():
        shutil.rmtree(work, ignore_errors=True)
        run(['git', 'clone', '--branch', BRANCH, '--single-branch',
             f'https://github.com/{REPOSITORY}.git', str(work)], timeout=900)
    else:
        run(['git', 'fetch', 'origin', BRANCH], cwd=work, timeout=300)
        run(['git', 'reset', '--hard', 'FETCH_HEAD'], cwd=work)
        run(['git', 'clean', '-fdx'], cwd=work)
    return work


def validate(slug, data, origin):
    """(app, problem) for one manifest. Exactly one of the two is ever set."""
    if not isinstance(data, dict):
        return None, f'{origin}: the manifest is not a JSON object'
    app = dict(data, slug=slug, origin=origin)
    if slug == ROUTER_SLUG:
        return None, f'{origin}: {ROUTER_SLUG} is the deployer\'s own stack; pick another slug'
    if not SLUG.match(slug or '') or data.get('slug', slug) != slug:
        return None, (f'{origin}: slug must be lowercase letters, digits and dashes, at most 32 '
                      'characters, and match where the manifest lives')
    port = data.get('port')
    if port is not None and (isinstance(port, bool) or not isinstance(port, int)
                             or not PORT_RANGE[0] <= port <= PORT_RANGE[1]):
        return None, (f'{slug}: port is assigned by the deployer; when pinned by hand it must be '
                      f'an integer in {PORT_RANGE[0]}-{PORT_RANGE[1]}')
    if not isinstance(data.get('image'), str) or not data['image'].strip():
        return None, f'{slug}: no image in the manifest'
    patience = data.get('health_timeout', HEALTH_TIMEOUT)
    if (isinstance(patience, bool) or not isinstance(patience, (int, float))
            or not 10 <= patience <= HEALTH_TIMEOUT_MAX):
        return None, f'{slug}: health_timeout must be seconds between 10 and {HEALTH_TIMEOUT_MAX}'
    secrets = data.get('secrets', [])
    if not isinstance(secrets, list) or not all(
            isinstance(name, str) and SECRET_NAME.match(name) for name in secrets):
        return None, f'{slug}: secrets must be a list of UPPER_SNAKE_CASE variable names'
    env = data.get('env', {})
    if not isinstance(env, dict) or not all(isinstance(name, str) and SECRET_NAME.match(name)
                                            for name in env):
        return None, f'{slug}: env must be UPPER_SNAKE_CASE names mapped to values'
    app['env'] = {name: str(value) for name, value in env.items()}
    volumes = data.get('volumes', [])
    if isinstance(volumes, dict):
        if not all(isinstance(name, str) and VOLUME_NAME.match(name) and isinstance(path, str)
                   and path.startswith('/') for name, path in volumes.items()):
            return None, (f'{slug}: volumes must be lowercase names mapped to absolute paths '
                          'inside the container, for example {"data": "/app/data"}')
        app['mounts'] = dict(volumes)
    elif isinstance(volumes, list):
        # Names only: valid for an app that mounts them in its own compose.yml.
        if not all(isinstance(name, str) and VOLUME_NAME.match(name) for name in volumes):
            return None, f'{slug}: volumes must be lowercase directory names'
        app['mounts'] = {}
    else:
        return None, f'{slug}: volumes must be a list of names or a name-to-path mapping'
    app['volume_names'] = sorted(app['mounts']) or sorted(volumes)
    app['hostname'] = data.get('hostname') or f'{slug}.{DOMAIN}'
    # Normalised out of the manifest rather than left in it: `preview` in the
    # app dict means "this IS a preview", and a manifest must not be able to
    # claim that about the deployed app by writing the key itself.
    app['previewable'] = data.get('preview', True) is not False
    app.pop('preview', None)
    return app, None


def app_directory(app):
    return root() / 'generated' / app['slug']


def compose_text(app):
    """The Compose file the deployer writes from a manifest.

    Generating it is what keeps the loopback binding, the project name, the log
    caps and the mount layout the deployer's promise rather than a prompt's.
    """
    lines = [f'# Generated by deployctl from the manifest in {app["origin"]}.',
             '# Rewritten on every run: edit the manifest, not this file.',
             'services:',
             '  app:',
             '    image: "${SD_IMAGE}"',
             f'    container_name: "{PREFIX}{app["slug"]}"',
             '    restart: unless-stopped',
             '    ports:',
             '      # Loopback only: the tunnel reaches it locally, the LAN cannot.',
             '      - "127.0.0.1:${SD_PORT}:8080"',
             '    environment:',
             '      PORT: "8080"']
    lines += [f'      {name}: {json.dumps(app["env"][name])}' for name in sorted(app['env'])]
    lines += ['    env_file:',
              '      # Values the owner set on the host; never in any repository.',
              '      - "${SD_ENV_FILE}"']
    if app['mounts']:
        lines.append('    volumes:')
        lines += [f'      - "${{SD_DATA}}/{name}:{app["mounts"][name]}"'
                  for name in sorted(app['mounts'])]
    lines += ['    logging:', '      driver: json-file', '      options:',
              '        max-size: "10m"', '        max-file: "3"',
              '    deploy:', '      resources:', '        limits:',
              f'          memory: {json.dumps(str(app.get("memory") or "512M"))}']
    return '\n'.join(lines) + '\n'


def write_compose(app):
    directory = app_directory(app)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'compose.yml'
    text = compose_text(app)
    if not path.exists() or path.read_text() != text:
        path.write_text(text)
    return path


def assign_ports(apps, known):
    """Give every app a stable host port. A running app is never moved."""
    # The preview router is not an app and never appears in this list, so its
    # port is claimed here rather than discovered: an app given 8199 would take
    # the one hostname every preview is reached through off the air.
    taken, keep, problems = {ROUTER_PORT: 'the preview router'}, [], []
    for app in apps:
        pinned = app.get('port') or known.get(app['slug'], {}).get('port')
        if not pinned:
            continue
        if pinned in taken:
            # Reassigning a port somebody pinned on purpose would be a guess, and
            # two apps on one port is the one thing this range exists to prevent.
            problems.append(f'{app["slug"]}: port {pinned} is already claimed by {taken[pinned]}')
            app['dropped'] = True
            continue
        taken[pinned] = app['slug']
        app['port'] = pinned
    free = (port for port in range(PORT_RANGE[0], PORT_RANGE[1] + 1) if port not in taken)
    for app in apps:
        if app.get('dropped'):
            continue
        if app.get('port'):
            keep.append(app)
            continue
        port = next(free, None)
        if port is None:
            problems.append(f'{app["slug"]}: no free port left in '
                            f'{PORT_RANGE[0]}-{PORT_RANGE[1]}')
            continue
        taken[port] = app['slug']
        app['port'] = port
        keep.append(app)
    return keep, problems


# Repositories whose open pull requests were read successfully this run. A
# preview is torn down only when its repository ANSWERED and the pull request
# was not in the list: one gh hiccup must never take every preview down and
# bring it back five minutes later.
_LISTED = set()
# `repo#number` for every open pull request seen this run, and the slugs the cap
# refused. Together they are the only two reasons a preview is ever taken down:
# a manifest that could not be read this once is neither, so a transient error
# leaves a running preview exactly where it is.
_OPEN = set()
_CAPPED = set()


def open_pulls(repo):
    """([pull, ...], error) - the open pull requests worth previewing.

    Drafts are left out: the point of a preview is a reviewer opening a URL, and
    a draft is the author saying there is nothing to review yet. So are pull
    requests from a fork - their images cannot be built by the repository's own
    workflow, and running a stranger's branch on this host is a different
    decision than previewing one's own.
    """
    found = quiet(['pr', 'list', '--repo', repo, '--state', 'open', '--limit', '30', '--json',
                   'number,headRefOid,headRefName,title,url,isDraft,isCrossRepository'])
    if not found:
        # quiet() cannot tell an empty list from a failure, and `gh` prints `[]`
        # for the empty one. Nothing at all means the call did not work.
        return [], 'could not list the open pull requests'
    try:
        pulls = json.loads(found)
    except ValueError as error:
        return [], f'unreadable pull request list ({error})'
    if not isinstance(pulls, list):
        return [], 'unreadable pull request list'
    _LISTED.add(repo)
    wanted = [pull for pull in pulls
              if isinstance(pull, dict) and pull.get('number') and pull.get('headRefOid')
              and not pull.get('isDraft') and not pull.get('isCrossRepository')]
    _OPEN.update(f'{repo}#{pull["number"]}' for pull in wanted)
    return wanted, ''


def changed_apps(repo, number):
    """Monorepo slugs a pull request touches, read from the files it changes."""
    found = quiet(['pr', 'view', str(number), '--repo', repo, '--json', 'files'])
    try:
        files = json.loads(found or '{}').get('files') or []
    except ValueError:
        return []
    slugs = set()
    for item in files:
        parts = str((item or {}).get('path') or '').split('/')
        if len(parts) > 2 and parts[0] == 'apps' and SLUG.match(parts[1]):
            slugs.add(parts[1])
    return sorted(slugs)


def preview_slug(number, base):
    """`pr-<n>-<slug>`, trimmed to what a slug is allowed to be.

    The number comes first so the name reads as one pull request at a glance in
    `docker ps`; the base slug is what gets cut when the two together are too
    long, because the number is the part that has to stay exact.
    """
    return f'pr-{number}-{base}'[:32].rstrip('-')


def untagged(image):
    """An image reference without its tag, so a preview can pin its own commit."""
    head, sep, tail = image.rpartition(':')
    return head if sep and '/' not in tail else image


def as_preview(repo, pull, base_slug, text, origin):
    """(app, problem) for one manifest read at a pull request's head.

    At most one of the two is ever set, and both may be empty: an app that opts
    out of previews is neither a preview nor a problem.
    """
    try:
        data = json.loads(text)
    except ValueError as error:
        return None, f'{origin}: the manifest is not valid JSON ({error})'
    base = str((data or {}).get('slug') or base_slug)
    app, problem = validate(base, data, origin)
    if problem:
        return None, problem
    if not app['previewable'] or not app.get('enabled', True):
        return None, ''
    slug = preview_slug(pull['number'], base)
    if not SLUG.match(slug):
        return None, f'{origin}: {slug} is not a usable name for a preview stack'
    # The port is the deployer's to assign, always. A manifest that pins one pins
    # it for the app itself, and two stacks of one app cannot share a port.
    app.pop('port', None)
    app.update(slug=slug, secrets_slug=base, hostname=f'{slug}.{DOMAIN}',
               image=untagged(app['image']) + ':' + pull['headRefOid'],
               directory=None, compose=None, issue='',
               preview={'repo': repo, 'number': pull['number'], 'url': pull.get('url', ''),
                        'sha': pull['headRefOid'], 'base': base,
                        'branch': pull.get('headRefName', '')})
    return app, None


def pull_previews(repo, pull, monorepo):
    """([app, ...], [problem, ...]) for one open pull request."""
    sha, number = pull['headRefOid'], pull['number']
    origin = f'{repo}#{number}'
    if not monorepo:
        text, error = remote_manifest(repo, sha)
        if error:
            return [], [f'{origin}: could not read {MANIFEST} at {sha[:7]} ({error})']
        if text is None:
            # A pull request in a repository whose publish manifest is not merged
            # yet, or a branch that deletes it. Nothing to preview either way.
            return [], []
        app, problem = as_preview(repo, pull, '', text, origin)
        return ([app] if app else []), ([problem] if problem else [])
    found, problems = [], []
    for slug in changed_apps(repo, number):
        text, error = remote_file(repo, f'apps/{slug}/app.json', sha)
        if error:
            problems.append(f'{origin}: could not read apps/{slug}/app.json ({error})')
            continue
        if text is None:
            # The pull request touches that directory without declaring an app: a
            # README, or a deletion. Both are silence, not a problem.
            continue
        local, _ = remote_file(repo, f'apps/{slug}/compose.yml', sha)
        if local is not None:
            problems.append(f'{origin}: {slug} brings its own compose.yml, which a preview '
                            'cannot run; only generated Compose files are previewed')
            continue
        app, problem = as_preview(repo, pull, slug, text, origin)
        if problem:
            problems.append(problem)
        elif app:
            found.append(app)
    return found, problems


def preview_apps(known):
    """([app, ...], [problem, ...]) - one candidate per open pull request, capped."""
    _LISTED.clear()
    _OPEN.clear()
    _CAPPED.clear()
    if not PREVIEWS:
        # Off means off, including for the ones already up: leaving them running
        # with nothing watching their pull requests is the worst of both.
        _CAPPED.update(slug for slug, info in known.items() if info.get('preview'))
        return [], []
    found, problems = [], []
    for repo in sorted({REPOSITORY} | set(registry())):
        pulls, error = open_pulls(repo)
        if error:
            problems.append(f'{repo}: {error}')
            continue
        for pull in pulls:
            apps, trouble = pull_previews(repo, pull, repo == REPOSITORY)
            found += apps
            problems += trouble
    keep, refused = cap_previews(found, known)
    _CAPPED.update(one['slug'] for one in refused)
    if refused:
        problems.append('over the preview cap of %d, so not deployed: %s'
                        % (PREVIEW_MAX, ', '.join(one['origin'] for one in refused)))
    return keep, problems


def cap_previews(previews, known):
    """(keep, refused) - at most PREVIEW_MAX previews may run at once.

    Ordered so a preview already serving keeps its place and the cap only ever
    refuses a new one. A reviewer's URL going dead because somebody opened
    another pull request would make previews a thing you cannot rely on.
    """
    previews.sort(key=lambda one: (one['slug'] not in known,
                                   one['preview']['repo'], one['preview']['number']))
    edge = max(PREVIEW_MAX, 0)
    return previews[:edge], previews[edge:]


def load_apps(work, previews=False):
    """Validated manifests from every source. An invalid app is reported, not guessed at.

    `previews` is opt-in at the call site because it is the one source that
    costs a round trip per open pull request: the two callers that reconcile or
    report the whole host ask for it, and nothing else pays for it.
    """
    found, problems = [], []
    for manifest in sorted((work / 'apps').glob('*/app.json')) if (work / 'apps').exists() else []:
        slug = manifest.parent.name
        try:
            data = json.loads(manifest.read_text())
        except ValueError as error:
            problems.append(f'{slug}: unreadable app.json ({error})')
            continue
        app, problem = validate(slug, data, f'{REPOSITORY} apps/{slug}')
        if problem:
            problems.append(problem)
            continue
        local = manifest.parent / 'compose.yml'
        app['directory'] = manifest.parent
        app['compose'] = local if local.exists() else None
        found.append(app)
    for repo, entry in sorted(registry().items()):
        branch = entry.get('branch') or BRANCH
        text, error = remote_manifest(repo, branch)
        if error:
            problems.append(f'{repo}: could not read {MANIFEST} on {branch} ({error})')
            continue
        if text is None:
            print(f'{repo}: no {MANIFEST} on {branch} yet, so nothing to deploy; waiting for the '
                  'publish pull request to be merged', file=sys.stderr)
            continue
        try:
            data = json.loads(text)
        except ValueError as error:
            problems.append(f'{repo}: {MANIFEST} is not valid JSON ({error})')
            continue
        app, problem = validate(str((data or {}).get('slug') or ''), data, repo)
        if problem:
            problems.append(problem)
            continue
        app['directory'] = None
        app['compose'] = None
        app['issue'] = entry.get('issue', '')
        found.append(app)
    known = state()
    from_pulls, pull_problems = preview_apps(known) if previews else ([], [])
    # Previews last: a slug collision between a preview and a real app is the
    # preview's to lose, and `pr-` in front of every one of them makes it a
    # collision between two pull requests or nothing at all.
    found += from_pulls
    problems += pull_problems
    claimed, apps = {}, []
    for app in found:
        if app['slug'] in claimed:
            problems.append(f'{app["slug"]}: declared twice, by {claimed[app["slug"]]} '
                            f'and {app["origin"]}')
            continue
        claimed[app['slug']] = app['origin']
        apps.append(app)
    apps, port_problems = assign_ports(apps, known)
    for app in apps:
        # An app that brought no Compose file gets one written for it.
        if app['compose'] is None:
            app['compose'] = write_compose(app)
            app['directory'] = app_directory(app)
    return apps, problems + port_problems


def digest_of(image):
    """The local digest reference for an image, so a deploy is pinned and reversible."""
    listed = run(['docker', 'image', 'inspect', image, '--format', '{{json .RepoDigests}}'])
    for reference in json.loads(listed):
        if reference.startswith(image.split(':')[0] + '@'):
            return reference
    return image


def compose(app, image, *action):
    return run(['docker', 'compose', '-p', PREFIX + app['slug'],
                '-f', str(app['compose']), *action],
               cwd=app['directory'], env={'SD_IMAGE': image, 'SD_PORT': str(app['port']),
                                          'SD_ENV_FILE': str(ensure_env_file(secrets_slug(app))),
                                          'SD_DATA': str(ensure_volumes(app))})


def healthy(app, timeout=None):
    """(ok, detail) for one app's health path, retried until its deadline.

    A 4xx still proves something is listening and serving its own routing. A 5xx
    does not: it is the app failing, which is the one thing this check exists to
    notice, so it is retried like a refused connection and fails the deadline.
    `urlopen` raises for both codes alike, which is how a 5xx used to be read as
    proof of life and an app serving nothing but 500s was recorded healthy.
    """
    url = f'http://127.0.0.1:{app["port"]}{app.get("health", "/")}'
    patience = app.get('health_timeout', HEALTH_TIMEOUT) if timeout is None else timeout
    deadline = time.monotonic() + patience
    last = 'no attempt'
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                status = response.status
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
        except (urllib.error.URLError, OSError, ValueError) as error:
            status, last = None, str(error)
        if status is not None:
            if status < 500:
                return True, f'HTTP {status}'
            last = f'HTTP {status}'
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(HEALTH_INTERVAL)


def reconcile(app, known):
    """Bring one app to the state its manifest asks for. Returns a report line."""
    slug = app['slug']
    entry = known.get(slug, {})
    previous = entry.get('digest', '')
    # Carried through every exit below. Losing `announced` re-announces an app on
    # recovery; losing `origin` makes an unreadable manifest look like a deleted
    # one and takes the stack down; losing `alerted` repeats the alert every tick;
    # losing `ticket` files a second one for an outage already filed.
    carried = {'origin': app['origin'], 'announced': bool(entry.get('announced')),
               'alerted': entry.get('alerted', ''), 'ticket': entry.get('ticket', ''),
               'served': bool(entry.get('served'))}
    if is_preview(app):
        # Kept in the state file because it is what `sync` needs after the pull
        # request is gone: which pull request to say the preview came down on,
        # and which repository has to have answered before it may be taken down.
        carried['preview'] = app['preview']
        carried['url'] = 'https://' + app['hostname']
    if not app.get('enabled', True):
        if previous:
            compose(app, previous or app['image'], 'down')
        known.pop(slug, None)
        return f'{slug}: disabled, stack down'
    ensure_env_file(secrets_slug(app))
    waiting = missing_secrets(app)
    if waiting:
        # Publishable, not yet configured. Nothing is started, so no port is
        # claimed and no container flaps; the next run brings it up by itself
        # once the owner has filled the file in. An already running stack keeps
        # running: a half-edited env file must not take a working app down.
        known[slug] = {**known.get(slug, {}), **carried, 'port': app['port'],
                       'waiting': waiting, 'updated': time.time(),
                       'detail': 'waiting for secrets: ' + ', '.join(waiting)}
        return (f'{slug}: waiting for secrets: ' + ', '.join(waiting)
                + f' (run: deployctl secrets {slug} {waiting[0]}=...)')
    entry.pop('waiting', None)
    ensure_volumes(app)
    try:
        run(['docker', 'pull', app['image']], timeout=1800)
    except RuntimeError as error:
        if not is_preview(app):
            raise
        # A preview pins the pull request's head commit, and the image for a
        # commit pushed two minutes ago is usually still being built. That is a
        # wait, not a failure: whatever this preview is already serving keeps
        # serving until the new image exists.
        known[slug] = {**entry, **carried, 'port': app['port'], 'updated': time.time(),
                       'detail': f'waiting for the image of {app["preview"]["sha"][:7]}'}
        return f'{slug}: no image for {app["preview"]["sha"][:7]} yet ({error})'
    wanted = digest_of(app['image'])
    # `served` rather than `healthy`: the watchdog below writes `healthy` now, and
    # gating on it would make one bad probe redeploy - and, with no earlier digest
    # to fall back to, stop - an app that has been serving for a month. An entry
    # written before `served` existed answers through `healthy`, once.
    running = entry.get('served') or entry.get('healthy')
    if wanted == previous and running:
        return f'{slug}: already current' + watch(app, known)
    if wanted == entry.get('refused') and running:
        # This exact image already failed its health check and was rolled back.
        # Without this the reconcile would redeploy it, fail, and roll back again
        # every five minutes - an app flapping down and up until someone looked.
        return (f'{slug}: holding {previous.split("@")[-1][:19]}; the current image failed already'
                + watch(app, known))
    compose(app, wanted, 'up', '-d', '--remove-orphans')
    ok, detail = healthy(app)
    if ok:
        known[slug] = {**carried, 'digest': wanted, 'port': app['port'], 'healthy': True,
                       'announced': True, 'served': True, 'updated': time.time(),
                       'detail': detail}
        announcing = announce_preview if is_preview(app) else announce
        note = '' if carried['announced'] else announcing(app)
        note += recovered(app, carried)
        note += mend(app, known[slug], deployed=True)
        known[slug]['alerted'] = ''
        return f'{slug}: deployed {wanted.split("@")[-1][:19]} ({detail}){note}'
    # Unhealthy: go back to the last digest that worked, or stop the stack.
    if previous and previous != wanted:
        compose(app, previous, 'up', '-d')
        back, back_detail = healthy(app)
        known[slug] = {**carried, 'digest': previous, 'port': app['port'], 'healthy': back,
                       'served': carried['served'] or back, 'refused': wanted,
                       'updated': time.time(), 'detail': f'rolled back: {back_detail}'}
        note = alert(app, known[slug], 'rolled-back', detail)
        return f'{slug}: UNHEALTHY ({detail}); rolled back to the previous image{note}'
    compose(app, wanted, 'down')
    known[slug] = {**carried, 'digest': wanted, 'port': app['port'], 'healthy': False,
                   'updated': time.time(), 'detail': detail}
    note = alert(app, known[slug], 'down', detail)
    return f'{slug}: UNHEALTHY ({detail}); stack stopped, nothing to roll back to{note}'


def router_conf_text(routes):
    """The nginx config behind the one wildcard hostname all previews share.

    Anything that is not a live preview gets a 404 rather than a guess: the
    wildcard catches every name the tunnel has no explicit entry for, including
    an app whose own hostname has not been added yet and every typo, and
    forwarding those somewhere arbitrary would be worse than saying no.
    """
    lines = ['# Generated by deployctl. Rewritten whenever the set of previews changes.',
             '# Reached through one wildcard Cloudflare hostname; see OPERATIONS.md.',
             'map $http_upgrade $sd_upgrade {', '    default upgrade;', "    ''      close;", '}',
             '', 'server {', f'    listen 127.0.0.1:{ROUTER_PORT} default_server;',
             '    server_name _;', '    return 404 "No preview is serving this hostname.\\n";',
             '}']
    for hostname, port in routes:
        lines += ['', 'server {', f'    listen 127.0.0.1:{ROUTER_PORT};',
                  f'    server_name {hostname};',
                  '    client_max_body_size 32m;',
                  '    location / {',
                  f'        proxy_pass http://127.0.0.1:{port};',
                  '        proxy_http_version 1.1;',
                  '        proxy_set_header Host $host;',
                  '        proxy_set_header X-Real-IP $remote_addr;',
                  '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;',
                  '        proxy_set_header X-Forwarded-Proto https;',
                  '        proxy_set_header Upgrade $http_upgrade;',
                  '        proxy_set_header Connection $sd_upgrade;',
                  '        proxy_read_timeout 300s;',
                  '    }', '}']
    return '\n'.join(lines) + '\n'


def router_compose_text():
    return '\n'.join([
        '# Generated by deployctl: the reverse proxy every pull request preview',
        '# is reached through. Rewritten on every run; edit nothing here.',
        'services:',
        '  router:',
        f'    image: {json.dumps(ROUTER_IMAGE)}',
        f'    container_name: "{PREFIX}{ROUTER_SLUG}"',
        '    restart: unless-stopped',
        '    # Host networking, because every preview binds 127.0.0.1 only and a',
        '    # bridged container cannot reach a loopback-only port on the host.',
        '    # The config listens on 127.0.0.1 alone, so the LAN still cannot.',
        '    network_mode: host',
        '    volumes:',
        '      - "${SD_ROUTER_CONF}:/etc/nginx/conf.d/default.conf:ro"',
        '    logging:', '      driver: json-file', '      options:',
        '        max-size: "10m"', '        max-file: "3"',
        '    deploy:', '      resources:', '        limits:', '          memory: "64M"',
    ]) + '\n'


def route_previews(routes):
    """Bring the router in line with the previews that are up. Returns a note.

    Taken down when there is nothing to route: an idle proxy for a feature
    nobody is using is 10 MB of this host's 7.6 GB, and a 404 from the tunnel
    says the same thing as no listener at all.
    """
    directory = root() / 'generated' / ROUTER_SLUG
    directory.mkdir(parents=True, exist_ok=True)
    compose_path, conf_path = directory / 'compose.yml', directory / 'nginx.conf'
    project, env = PREFIX + ROUTER_SLUG, {'SD_ROUTER_CONF': str(conf_path)}
    if not routes:
        if compose_path.exists():
            run(['docker', 'compose', '-p', project, '-f', str(compose_path), 'down'],
                cwd=directory, env=env, check=False)
        return ''
    text = router_conf_text(routes)
    changed = not conf_path.exists() or conf_path.read_text() != text
    if changed:
        conf_path.write_text(text)
    if not compose_path.exists() or compose_path.read_text() != router_compose_text():
        compose_path.write_text(router_compose_text())
    run(['docker', 'compose', '-p', project, '-f', str(compose_path), 'up', '-d'],
        cwd=directory, env=env)
    if changed:
        # A reload rather than a restart, so the previews already being looked at
        # keep their connections; nginx refuses a config it cannot parse and goes
        # on serving the last one, which is the failure mode worth having.
        run(['docker', 'exec', project, 'nginx', '-s', 'reload'], check=False)
    return f'{ROUTER_SLUG}: {len(routes)} preview(s) routed on :{ROUTER_PORT}'


def retire_preview(slug, info, reason):
    """Take one preview down and forget everything it kept. Returns a report line."""
    run(['docker', 'compose', '-p', PREFIX + slug, 'down'], check=False)
    directory = data_dir(slug)
    # Only ever a preview's own directory, and only ever one level under the data
    # root: a deployed app's data is the one thing on this host that is not
    # reproducible from a repository.
    if info.get('preview') and directory.parent == data_home():
        shutil.rmtree(directory, ignore_errors=True)
    note = ''
    pull = (info.get('preview') or {}).get('url')
    if info.get('announced') and pull:
        note = say_pr(pull, f'The preview at https://{slug}.{DOMAIN} has been taken down '
                            f'({reason}). Its container, its port and its data are gone.')
    return f'{slug}: {reason}, preview down{note}'


def sync():
    work = checkout()
    apps, problems = load_apps(work, previews=True)
    known = state()
    lines = []
    for app in apps:
        try:
            lines.append(reconcile(app, known))
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            # Keep any known-good digest so a later run can still roll back to it,
            # and keep the reason where `status` will show it.
            detail = ' '.join(str(error).split())[:200]
            known[app['slug']] = {**known.get(app['slug'], {}), 'origin': app['origin'],
                                  'port': app['port'], 'healthy': False,
                                  'updated': time.time(), 'detail': detail}
            note = alert(app, known[app['slug']], 'failed', detail)
            lines.append(f'{app["slug"]}: FAILED {error}{note}')
    # An app that is no longer declared has its stack taken down - but only when its
    # source is really gone, not when one manifest read came back empty.
    registered = set(registry())
    for slug in [s for s in known if s not in {a['slug'] for a in apps}]:
        info = known[slug]
        pull = info.get('preview') or {}
        if pull:
            key = f'{pull.get("repo")}#{pull.get("number")}'
            if slug in _CAPPED:
                reason = ('previews are switched off' if not PREVIEWS
                          else f'over the preview cap of {PREVIEW_MAX}')
            elif pull.get('repo') in _LISTED and key not in _OPEN:
                reason = f'{key} is closed'
            else:
                lines.append(f'{slug}: {pull.get("repo")} did not answer this run; leaving the '
                             'preview alone')
                continue
            lines.append(retire_preview(slug, info, reason))
            known.pop(slug, None)
            continue
        origin = info.get('origin', '')
        if origin in registered:
            lines.append(f'{slug}: no manifest on {origin} right now; leaving its stack alone')
            continue
        run(['docker', 'compose', '-p', PREFIX + slug, 'down'], check=False)
        known.pop(slug, None)
        lines.append(f'{slug}: no longer declared, stack down')
    routes = sorted((one['hostname'], one['port']) for one in apps
                    if is_preview(one) and known.get(one['slug'], {}).get('digest'))
    try:
        note = route_previews(routes)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        # Every preview is still running on its own port; only the one hostname
        # that reaches them is not. That is a line in the report, not a reason
        # to touch an app.
        note = f'{ROUTER_SLUG}: FAILED {" ".join(str(error).split())[:200]}'
    if note:
        lines.append(note)
    save_state(known)
    for problem in problems:
        print('skipped ' + problem, file=sys.stderr)
    print('\n'.join(lines) if lines else 'No apps declared')
    return 1 if problems or any('UNHEALTHY' in l or 'FAILED' in l for l in lines) else 0


def status():
    known = state()
    pending = sorted(repo for repo in registry() if not any(
        info.get('origin') == repo for info in known.values()))
    for repo in pending:
        print(f'wait   {repo:<20} registered; no {MANIFEST} on its default branch yet')
    if not known:
        print('No apps deployed' if not pending else '')
        return 0
    for slug, info in sorted(known.items()):
        mark = ('WAIT  ' if info.get('waiting') else 'ok    ' if info.get('healthy') else 'BROKEN')
        when = time.strftime('%Y-%m-%d %H:%M', time.localtime(info.get('updated', 0)))
        print(f'{mark} {slug:<20} :{info.get("port")}  {when}  '
              f'{info.get("digest", "").split("@")[-1][:19]}  {info.get("detail", "")}'
              + (f'  -> {info["ticket"]}' if info.get('ticket') else '')
              + (f'  -> {info["url"]}' if info.get('url') else ''))
    return 0


def declared_secrets(slug):
    """Names this app asks for, read from the checkout already on disk.

    Deliberately offline: setting a value must work from a phone on a bad link,
    with no git fetch and no Docker.
    """
    manifest = root() / 'repo' / 'apps' / slug / 'app.json'
    if not manifest.exists():
        return None
    try:
        declared = json.loads(manifest.read_text()).get('secrets') or []
    except ValueError:
        return None
    return [name for name in declared if isinstance(name, str)]


def secrets(slug, assignments, remove):
    """Show or set one app's values. Prints names and never a value."""
    if not SLUG.match(slug):
        raise ValueError('Not an app slug: ' + slug)
    path = ensure_env_file(slug)
    values = load_secrets(path)
    changed = []
    for item in assignments:
        name, sep, value = item.partition('=')
        name = name.strip()
        if not sep or not SECRET_NAME.match(name):
            raise ValueError(f'Use NAME=value with an UPPER_SNAKE_CASE name: {item.split("=")[0]}')
        if '\n' in value or '\r' in value:
            raise ValueError(f'{name}: a value cannot contain a line break')
        values[name] = value
        changed.append(name)
    for name in remove:
        if values.pop(name, None) is not None:
            changed.append(name)
    if changed:
        save_secrets(path, values)
        print('Wrote ' + ', '.join(sorted(set(changed))) + ' to ' + str(path))
    declared = declared_secrets(slug)
    if declared is None:
        print('No manifest for this app in the local checkout, so nothing to compare against.')
        print('Set now: ' + (', '.join(sorted(values)) or 'nothing'))
        return 0
    filled = [name for name in declared if values.get(name, '').strip()]
    waiting = [name for name in declared if not values.get(name, '').strip()]
    extra = sorted(set(values) - set(declared))
    print(f'{slug}: {len(filled)} of {len(declared)} value(s) set')
    for name in declared:
        print(('  set     ' if name in filled else '  MISSING ') + name)
    for name in extra:
        print('  extra   ' + name + ' (not asked for by the manifest)')
    if waiting:
        print('The app stays down until every name is set; the deployer retries every 5 minutes.')
    return 1 if waiting else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('sync', help='reconcile every declared app (used by the timer)')
    sub.add_parser('status', help='what is deployed right now')
    sub.add_parser('check', help='validate the manifests without touching Docker')
    add = sub.add_parser('register', help='start reading a repository own manifest')
    add.add_argument('repo', help='owner/repository')
    add.add_argument('--branch', default='', help='branch to read the manifest from')
    add.add_argument('--issue', default='', help='issue to answer once the app is up')
    drop = sub.add_parser('forget', help='stop reading a repository, and take its stack down')
    drop.add_argument('repo')
    keys = sub.add_parser('secrets', help='show or set one app\'s values on this host')
    keys.add_argument('slug')
    keys.add_argument('assignment', nargs='*', help='NAME=value; repeat for several')
    keys.add_argument('--remove', action='append', default=[], metavar='NAME',
                      help='delete a value instead of setting one')
    args = parser.parse_args()
    root().mkdir(parents=True, exist_ok=True)
    if args.action == 'sync':
        return sync()
    if args.action == 'status':
        return status()
    if args.action == 'secrets':
        return secrets(args.slug, args.assignment, args.remove)
    if args.action == 'register':
        return register(args.repo, args.branch, args.issue)
    if args.action == 'forget':
        return forget(args.repo)
    apps, problems = load_apps(checkout(), previews=True)
    for app in apps:
        needs = ([f'secrets: {len(app["secrets"])}'] if app.get('secrets') else []) + \
                ([f'volumes: {",".join(app["volume_names"])}'] if app.get('volume_names') else [])
        print(f'ok      {app["slug"]:<20} :{app["port"]}  {app["image"]}  [{app["origin"]}]'
              + ('  (' + '; '.join(needs) + ')' if needs else ''))
    for problem in problems:
        print('invalid ' + problem)
    return 1 if problems else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
