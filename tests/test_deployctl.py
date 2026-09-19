import contextlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('deployctl', Path(__file__).parents[1] / 'deployctl.py')
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.work = Path(self.temp.name)
        (self.work / 'apps').mkdir()
        # load_apps reads the registry and writes generated Compose files under
        # root(), so a test that does not redirect it would read - and write - the
        # live deployer state on this host.
        self.env = patch.dict(os.environ, {'SURFACEDUMP_HOME': str(self.work / 'deploy'),
                                           'SURFACEDUMP_DATA': str(self.work / 'data'),
                                           'SURFACEDUMP_SECRETS': str(self.work / 'secrets')})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_nothing_here_can_reach_the_real_deployer_state(self):
        # The guard for the mistake above: if this fails, some test is one typo
        # away from rewriting the live registry.
        self.assertTrue(str(app.root()).startswith(str(self.work)))
        self.assertEqual(app.registry(), {})

    def declare(self, slug, compose=True, **overrides):
        directory = self.work / 'apps' / slug
        directory.mkdir(parents=True, exist_ok=True)
        # No port by default: the deployer assigns it, and a manifest pinning one
        # is the exception rather than the rule.
        data = {'slug': slug, 'image': f'ghcr.io/owner/sd-{slug}:latest'}
        data.update(overrides)
        (directory / 'app.json').write_text(json.dumps(data))
        if compose:
            (directory / 'compose.yml').write_text('services: {}\n')
        return directory

    def test_a_complete_manifest_loads(self):
        self.declare('tetris', port=8117, health='/healthz')
        apps, problems = app.load_apps(self.work)
        self.assertEqual(problems, [])
        self.assertEqual(apps[0]['slug'], 'tetris')
        self.assertEqual(apps[0]['port'], 8117)
        self.assertEqual(apps[0]['health'], '/healthz')
        self.assertTrue(apps[0]['compose'].exists())

    def test_a_pinned_port_must_sit_inside_the_reserved_range(self):
        # 8080 and 3000 belong to the production stacks; 80 is the host itself.
        for port in (80, 3000, 8080, 8099, 8200, 'nine', True):
            with self.subTest(port=port):
                self.declare('app', port=port)
                apps, problems = app.load_apps(self.work)
                self.assertEqual(apps, [])
                self.assertIn('an integer in 8100-8199', problems[0])

    def test_a_manifest_without_a_port_gets_one_assigned(self):
        # The agent writing the manifest cannot see what other repositories claim,
        # so choosing the port is the deployer's job and not a thing to get wrong.
        self.declare('first')
        self.declare('second')
        apps, problems = app.load_apps(self.work)
        self.assertEqual(problems, [])
        self.assertEqual([a['port'] for a in apps], [8100, 8101])

    def test_an_assigned_port_never_moves_once_it_is_running(self):
        self.declare('first')
        self.declare('second')
        with patch.object(app, 'state', return_value={'second': {'port': 8100, 'healthy': True}}):
            apps, problems = app.load_apps(self.work)
        self.assertEqual(problems, [])
        self.assertEqual({a['slug']: a['port'] for a in apps}, {'second': 8100, 'first': 8101})

    def test_two_apps_cannot_claim_one_pinned_port(self):
        self.declare('first', port=8100)
        self.declare('second', port=8100)
        apps, problems = app.load_apps(self.work)
        self.assertEqual([a['slug'] for a in apps], ['first'])
        self.assertIn('already claimed by first', problems[0])

    def test_slug_must_be_safe_and_match_its_directory(self):
        self.declare('Bad_Slug')
        mismatched = self.declare('mismatch')
        (mismatched / 'app.json').write_text(json.dumps(
            {'slug': 'other', 'port': 8101, 'image': 'ghcr.io/owner/sd-other:latest'}))
        apps, problems = app.load_apps(self.work)
        self.assertEqual(apps, [])
        self.assertEqual(len(problems), 2)
        self.assertTrue(all('slug must be' in p for p in problems))

    def test_incomplete_apps_are_reported_not_guessed_at(self):
        self.declare('noimage', image='')
        (self.work / 'apps' / 'broken').mkdir()
        (self.work / 'apps' / 'broken' / 'app.json').write_text('{not json')
        apps, problems = app.load_apps(self.work)
        self.assertEqual(apps, [])
        self.assertEqual(len(problems), 2)
        self.assertTrue(any('no image' in p for p in problems))
        self.assertTrue(any('unreadable app.json' in p for p in problems))

    def test_an_app_that_brings_no_compose_file_gets_one_written(self):
        self.declare('tetris', compose=False, volumes={'data': '/app/data'},
                     env={'MODE': 'fast'}, memory='256M')
        with patch.dict(os.environ, {'SURFACEDUMP_HOME': self.temp.name}):
            apps, problems = app.load_apps(self.work)
            self.assertEqual(problems, [])
            written = apps[0]['compose'].read_text()
        self.assertIn('container_name: "sd-tetris"', written)
        self.assertIn('"127.0.0.1:${SD_PORT}:8080"', written)
        self.assertIn('- "${SD_DATA}/data:/app/data"', written)
        self.assertIn('MODE: "fast"', written)
        self.assertIn('memory: "256M"', written)
        # The env file is always wired up, so values can arrive without a redeploy.
        self.assertIn('- "${SD_ENV_FILE}"', written)

    def test_a_compose_file_in_the_repository_wins_over_a_generated_one(self):
        # The `probe` canary and anything with unusual needs keep their own file.
        self.declare('probe', port=8199)
        apps, problems = app.load_apps(self.work)
        self.assertEqual(problems, [])
        self.assertEqual(apps[0]['compose'], self.work / 'apps' / 'probe' / 'compose.yml')

    def test_one_broken_app_does_not_hide_the_healthy_ones(self):
        self.declare('good', port=8100)
        self.declare('bad', port=99)
        apps, problems = app.load_apps(self.work)
        self.assertEqual([a['slug'] for a in apps], ['good'])
        self.assertEqual(len(problems), 1)

    def test_health_timeout_must_be_a_sane_number_of_seconds(self):
        for patience in (0, 9, 1801, 'soon', True, None):
            with self.subTest(patience=patience):
                self.declare('app', health_timeout=patience)
                apps, problems = app.load_apps(self.work)
                self.assertEqual(apps, [])
                self.assertIn('health_timeout must be seconds', problems[0])

    def test_an_app_that_seeds_on_first_start_may_wait_longer(self):
        # A first start that fetches data legitimately outlasts the 90s default,
        # and the deployer would otherwise tear down a container that was working.
        self.declare('app', health_timeout=600)
        apps, problems = app.load_apps(self.work)
        self.assertEqual(problems, [])
        self.assertEqual(apps[0]['health_timeout'], 600)

    def test_a_repository_without_apps_is_not_an_error(self):
        self.assertEqual(app.load_apps(self.work), ([], []))
        empty = Path(self.temp.name) / 'nothing'
        empty.mkdir()
        self.assertEqual(app.load_apps(empty), ([], []))


class HealthTests(unittest.TestCase):
    def serve(self, status):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b'hi')

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_a_serving_app_is_healthy(self):
        port = self.serve(200)
        ok, detail = app.healthy({'port': port, 'health': '/'})
        self.assertTrue(ok)
        self.assertIn('200', detail)

    def test_a_404_still_counts_as_listening(self):
        port = self.serve(404)
        ok, _ = app.healthy({'port': port, 'health': '/missing'})
        self.assertTrue(ok)

    def test_nothing_listening_fails_within_its_own_deadline(self):
        with patch.object(app, 'HEALTH_INTERVAL', 0.01):
            ok, detail = app.healthy({'port': 9, 'health': '/', 'health_timeout': 0.2})
        self.assertFalse(ok)
        self.assertTrue(detail)


class BoundaryTests(unittest.TestCase):
    def test_managed_stacks_are_namespaced_away_from_production(self):
        self.assertEqual(app.PREFIX, 'sd-')
        self.assertEqual(app.PORT_RANGE, (8100, 8199))
        for taken in (3000, 8001, 8080, 8081):
            self.assertFalse(app.PORT_RANGE[0] <= taken <= app.PORT_RANGE[1])

    def test_compose_is_invoked_with_a_pinned_digest_and_its_own_project(self):
        calls = []
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        with patch.dict(os.environ, {'SURFACEDUMP_SECRETS': home.name}), \
             patch.object(app, 'run', side_effect=lambda argv, **kw: calls.append((argv, kw)) or ''):
            app.compose({'slug': 'demo', 'compose': Path('/x/compose.yml'), 'directory': Path('/x'),
                         'port': 8100}, 'ghcr.io/o/sd-demo@sha256:abc', 'up', '-d')
        argv, keywords = calls[0]
        self.assertEqual(argv[:5], ['docker', 'compose', '-p', 'sd-demo', '-f'])
        self.assertEqual(argv[-2:], ['up', '-d'])
        self.assertEqual(keywords['env']['SD_IMAGE'], 'ghcr.io/o/sd-demo@sha256:abc')
        self.assertEqual(keywords['env']['SD_PORT'], '8100')
        # The env file always exists before compose reads it: a missing file is a
        # hard error there, not an empty environment.
        self.assertEqual(keywords['env']['SD_ENV_FILE'], str(Path(home.name) / 'demo.env'))
        self.assertTrue(Path(keywords['env']['SD_ENV_FILE']).exists())


class SecretTests(unittest.TestCase):
    """The third publish outcome: publishable, waiting for the owner's values."""

    @staticmethod
    def quietly(*args):
        """Run `secrets` without its report on stdout."""
        with contextlib.redirect_stdout(io.StringIO()):
            return app.secrets(*args)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name) / 'secrets'
        self.deploy = Path(self.temp.name) / 'deploy'
        (self.deploy / 'repo' / 'apps' / 'dash').mkdir(parents=True)
        self.env = patch.dict(os.environ, {'SURFACEDUMP_SECRETS': str(self.home),
                                           'SURFACEDUMP_HOME': str(self.deploy)})
        self.env.start()
        self.work = Path(self.temp.name) / 'work'
        (self.work / 'apps').mkdir(parents=True)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def declare(self, slug='dash', **overrides):
        directory = self.work / 'apps' / slug
        directory.mkdir(parents=True, exist_ok=True)
        data = {'slug': slug, 'port': 8100, 'image': f'ghcr.io/owner/sd-{slug}:latest'}
        data.update(overrides)
        (directory / 'app.json').write_text(json.dumps(data))
        (directory / 'compose.yml').write_text('services: {}\n')
        # The same manifest in the deployer's checkout, which `secrets` reads offline.
        checkout = self.deploy / 'repo' / 'apps' / slug
        checkout.mkdir(parents=True, exist_ok=True)
        (checkout / 'app.json').write_text(json.dumps(data))
        return directory

    def loaded(self, slug='dash'):
        apps, problems = app.load_apps(self.work)
        self.assertEqual(problems, [])
        return next(a for a in apps if a['slug'] == slug)

    def test_declared_names_must_be_environment_variable_names(self):
        for declared in ('TOKEN', ['lowercase'], ['WITH-DASH'], [3], {'TOKEN': 'x'}):
            with self.subTest(declared=declared):
                self.declare(secrets=declared)
                apps, problems = app.load_apps(self.work)
                self.assertEqual(apps, [])
                self.assertIn('UPPER_SNAKE_CASE', problems[0])

    def test_an_app_waiting_for_values_is_never_started(self):
        self.declare(secrets=['CARDMARKET_TOKEN', 'SESSION_SECRET'])
        known = {}
        with patch.object(app, 'run') as runner, patch.object(app, 'compose') as composer:
            line = app.reconcile(self.loaded(), known)
        # No pull, no compose: nothing is started and no port is claimed.
        runner.assert_not_called()
        composer.assert_not_called()
        self.assertIn('waiting for secrets: CARDMARKET_TOKEN, SESSION_SECRET', line)
        self.assertIn('deployctl secrets dash CARDMARKET_TOKEN=', line)
        self.assertEqual(known['dash']['waiting'], ['CARDMARKET_TOKEN', 'SESSION_SECRET'])

    def test_a_half_filled_file_still_waits(self):
        self.declare(secrets=['CARDMARKET_TOKEN', 'SESSION_SECRET'])
        self.quietly('dash', ['CARDMARKET_TOKEN=abc', 'SESSION_SECRET=   '], [])
        self.assertEqual(app.missing_secrets(self.loaded()), ['SESSION_SECRET'])

    def test_filling_every_value_lets_the_next_run_deploy(self):
        self.declare(secrets=['CARDMARKET_TOKEN'])
        self.quietly('dash', ['CARDMARKET_TOKEN=s3cret'], [])
        known = {}
        with patch.object(app, 'run', return_value=''), \
             patch.object(app, 'digest_of', return_value='img@sha256:abc'), \
             patch.object(app, 'compose') as composer, \
             patch.object(app, 'healthy', return_value=(True, 'HTTP 200')):
            line = app.reconcile(self.loaded(), known)
        self.assertIn('deployed', line)
        self.assertNotIn('waiting', known['dash'])
        self.assertTrue(known['dash']['healthy'])
        composer.assert_called()

    def test_a_running_app_is_not_taken_down_when_a_value_disappears(self):
        self.declare(secrets=['CARDMARKET_TOKEN'])
        known = {'dash': {'digest': 'img@sha256:abc', 'port': 8100, 'healthy': True}}
        with patch.object(app, 'run') as runner, patch.object(app, 'compose') as composer:
            line = app.reconcile(self.loaded(), known)
        composer.assert_not_called()
        runner.assert_not_called()
        self.assertIn('waiting for secrets', line)
        # The digest that is actually running is kept, so a later run can roll back.
        self.assertEqual(known['dash']['digest'], 'img@sha256:abc')

    def test_values_are_stored_private_and_never_printed(self):
        self.declare(secrets=['CARDMARKET_TOKEN'])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = app.secrets('dash', ['CARDMARKET_TOKEN=do-not-print-me'], [])
        self.assertEqual(code, 0)
        self.assertNotIn('do-not-print-me', out.getvalue())
        self.assertIn('CARDMARKET_TOKEN', out.getvalue())
        path = app.env_file('dash')
        if os.name == 'posix':          # the deployer's only real host
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.assertEqual(app.load_secrets(path)['CARDMARKET_TOKEN'], 'do-not-print-me')

    def test_listing_reports_what_is_missing_and_exits_non_zero(self):
        self.declare(secrets=['A_TOKEN', 'B_TOKEN'])
        self.quietly('dash', ['A_TOKEN=x', 'EXTRA_ONE=y'], [])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = app.secrets('dash', [], [])
        self.assertEqual(code, 1)
        report = out.getvalue()
        self.assertIn('1 of 2 value(s) set', report)
        self.assertIn('MISSING B_TOKEN', report)
        self.assertIn('extra   EXTRA_ONE', report)

    def test_a_removed_value_makes_the_app_wait_again(self):
        self.declare(secrets=['A_TOKEN'])
        self.quietly('dash', ['A_TOKEN=x'], [])
        self.assertEqual(app.missing_secrets(self.loaded()), [])
        self.quietly('dash', [], ['A_TOKEN'])
        self.assertEqual(app.missing_secrets(self.loaded()), ['A_TOKEN'])

    def test_bad_input_is_refused_rather_than_written(self):
        self.declare(secrets=['A_TOKEN'])
        for bad in ('lower=x', 'A TOKEN=x', 'A_TOKEN'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    app.secrets('dash', [bad], [])
        with self.assertRaises(ValueError):
            app.secrets('dash', ['A_TOKEN=one\ntwo'], [])
        with self.assertRaises(ValueError):
            app.secrets('../escape', ['A_TOKEN=x'], [])
        self.assertEqual(app.load_secrets(app.env_file('dash')), {})

    def test_a_hand_edited_file_is_read_back(self):
        self.declare(secrets=['A_TOKEN', 'B_TOKEN', 'C_TOKEN'])
        path = app.ensure_env_file('dash')
        path.write_text('# a comment\n\nA_TOKEN=plain\nexport B_TOKEN="quoted"\nC_TOKEN=\n')
        values = app.load_secrets(path)
        self.assertEqual(values['A_TOKEN'], 'plain')
        self.assertEqual(values['B_TOKEN'], 'quoted')
        self.assertEqual(app.missing_secrets(self.loaded()), ['C_TOKEN'])

    def test_an_app_without_declared_names_needs_no_file_content(self):
        self.declare()
        self.assertEqual(app.missing_secrets(self.loaded()), [])


class VolumeTests(unittest.TestCase):
    """State the app keeps between deployments: declared by name, owned by the host."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name) / 'data'
        self.env = patch.dict(os.environ, {
            'SURFACEDUMP_DATA': str(self.data),
            'SURFACEDUMP_SECRETS': str(Path(self.temp.name) / 'secrets'),
            'SURFACEDUMP_HOME': str(Path(self.temp.name) / 'deploy')})
        self.env.start()
        self.work = Path(self.temp.name) / 'work'
        (self.work / 'apps').mkdir(parents=True)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def declare(self, slug='dash', **overrides):
        directory = self.work / 'apps' / slug
        directory.mkdir(parents=True, exist_ok=True)
        data = {'slug': slug, 'port': 8100, 'image': f'ghcr.io/owner/sd-{slug}:latest'}
        data.update(overrides)
        (directory / 'app.json').write_text(json.dumps(data))
        (directory / 'compose.yml').write_text('services: {}\n')
        apps, problems = app.load_apps(self.work)
        return apps, problems

    def test_declared_names_must_be_safe_directory_names(self):
        for volumes in ('data', 7, ['../escape'], ['Upper'], ['with/slash'], [7],
                        {'data': 'relative'}, {'Upper': '/app'}, {'data': 3}):
            with self.subTest(volumes=volumes):
                apps, problems = self.declare(volumes=volumes)
                self.assertEqual(apps, [])
                self.assertIn('volumes must be', problems[0])

    def test_a_name_to_path_mapping_is_what_a_generated_compose_needs(self):
        apps, problems = self.declare(volumes={'data': '/app/data', 'cards': '/srv/cards'})
        self.assertEqual(problems, [])
        self.assertEqual(apps[0]['mounts'], {'data': '/app/data', 'cards': '/srv/cards'})
        self.assertEqual(apps[0]['volume_names'], ['cards', 'data'])

    def test_directories_are_created_before_compose_reads_the_file(self):
        apps, problems = self.declare(volumes=['data', 'cards'])
        self.assertEqual(problems, [])
        parent = app.ensure_volumes(apps[0])
        self.assertEqual(parent, self.data / 'dash')
        for name in ('data', 'cards'):
            self.assertTrue((parent / name).is_dir())
        if os.name == 'posix':
            # Traverse-only above, writable at the leaf: a container may run as
            # any uid, and no other account on the host can list the tree.
            self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o711)
            self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o711)
            self.assertEqual(stat.S_IMODE((parent / 'data').stat().st_mode), 0o777)

    @unittest.skipUnless(os.name == 'posix', 'uid and chmod semantics')
    def test_a_volume_the_container_took_over_is_left_alone(self):
        # The real failure: MoodSwings' entrypoint chowns its mount to the uid it
        # drops to, so from the second reconcile on this account no longer owns
        # the directory and chmod is EPERM. The mode is already right, so there is
        # nothing to do - and an exception here ended the whole reconcile, before
        # any other app was even looked at.
        apps, _ = self.declare(volumes=['data'])
        app.ensure_volumes(apps[0])
        with patch.object(Path, 'chmod', side_effect=PermissionError(1, 'Operation not permitted')):
            app.ensure_volumes(apps[0])
        self.assertEqual(stat.S_IMODE((self.data / 'dash' / 'data').stat().st_mode), 0o777)

    @unittest.skipUnless(os.name == 'posix', 'uid and chmod semantics')
    def test_a_mode_this_account_owns_and_cannot_fix_is_one_app_failing(self):
        # Not the case above: the directory is ours, the mode is wrong, and the
        # chmod failed anyway. That is worth reporting - as a RuntimeError, which
        # sync already turns into one app's failure line.
        apps, _ = self.declare(volumes=['data'])
        volume = app.ensure_volumes(apps[0]) / 'data'
        volume.chmod(0o755)
        with patch.object(Path, 'chmod', side_effect=PermissionError(1, 'Operation not permitted')):
            with self.assertRaises(RuntimeError) as caught:
                app.ensure_volumes(apps[0])
        self.assertIn('cannot set mode 777', str(caught.exception))

    def test_compose_is_given_the_data_directory(self):
        apps, _ = self.declare(volumes=['data'])
        calls = []
        with patch.object(app, 'run', side_effect=lambda argv, **kw: calls.append(kw) or ''):
            app.compose(apps[0], 'img@sha256:abc', 'up', '-d')
        self.assertEqual(calls[0]['env']['SD_DATA'], str(self.data / 'dash'))

    def test_existing_data_is_never_recreated_or_cleared(self):
        apps, _ = self.declare(volumes=['data'])
        keep = app.ensure_volumes(apps[0]) / 'data' / 'app.db'
        keep.write_text('rows')
        app.ensure_volumes(apps[0])
        self.assertEqual(keep.read_text(), 'rows')

    def test_an_app_without_volumes_still_gets_its_parent_directory(self):
        apps, _ = self.declare()
        parent = app.ensure_volumes(apps[0])
        self.assertTrue(parent.is_dir())
        self.assertEqual(sorted(p.name for p in parent.iterdir()), [])


class RegistryTests(unittest.TestCase):
    """An app declared by a manifest in its own repository."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'SURFACEDUMP_HOME': str(self.home),
                                           'SURFACEDUMP_DATA': str(self.home / 'data'),
                                           'SURFACEDUMP_SECRETS': str(self.home / 'secrets')})
        self.env.start()
        self.work = self.home / 'repo'
        (self.work / 'apps').mkdir(parents=True)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    @staticmethod
    def manifest(slug='oldgame', **overrides):
        data = {'slug': slug, 'image': f'ghcr.io/owner/{slug}'}
        data.update(overrides)
        return json.dumps(data)

    def test_registering_deploys_nothing_by_itself(self):
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'master', 'https://github.com/owner/OldGame/issues/4')
        entry = app.registry()['owner/OldGame']
        self.assertEqual(entry['branch'], 'master')
        self.assertEqual(entry['issue'], 'https://github.com/owner/OldGame/issues/4')
        with self.assertRaises(ValueError):
            app.register('not-a-repo', '', '')

    def test_an_unmerged_publish_pull_request_deploys_nothing(self):
        # The manifest is read from the default branch, so the merge is the trigger
        # and there is no second thing to remember.
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', '')
        with patch.object(app, 'remote_manifest', return_value=(None, '')), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            apps, problems = app.load_apps(self.work)
        self.assertEqual((apps, problems), ([], []))
        self.assertIn('waiting for the publish pull request', err.getvalue())

    def test_a_merged_manifest_becomes_an_app_with_a_generated_compose(self):
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', 'https://github.com/owner/OldGame/issues/4')
        text = self.manifest(volumes={'data': '/app/data'}, secrets=['SESSION_KEY'],
                             health='/healthz', health_timeout=600)
        with patch.object(app, 'remote_manifest', return_value=(text, '')):
            apps, problems = app.load_apps(self.work)
        self.assertEqual(problems, [])
        one = apps[0]
        self.assertEqual((one['slug'], one['port'], one['origin']),
                         ('oldgame', 8100, 'owner/OldGame'))
        self.assertEqual(one['issue'], 'https://github.com/owner/OldGame/issues/4')
        self.assertEqual(one['hostname'], 'oldgame.' + app.DOMAIN)
        self.assertIn('- "${SD_DATA}/data:/app/data"', one['compose'].read_text())

    def test_gh_missing_is_reported_rather_than_raised(self):
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', '')
        with patch.object(app.subprocess, 'run', side_effect=FileNotFoundError('gh')):
            text, error = app.remote_manifest('owner/OldGame', 'main')
        self.assertIsNone(text)
        self.assertIn('gh', error)
        # And it surfaces as a reported problem, not an aborted reconcile.
        with patch.object(app, 'remote_manifest', return_value=(None, 'gh')):
            apps, problems = app.load_apps(self.work)
        self.assertEqual(apps, [])
        self.assertIn('could not read', problems[0])

    def test_a_manifest_under_the_old_name_is_still_read(self):
        """An app deployed before the rename must not need a commit to survive."""
        asked = []

        def answer(argv, **kwargs):
            asked.append(argv[-1])
            if app.MANIFEST in argv[-1]:
                return subprocess.CompletedProcess(argv, 1, stdout='', stderr='HTTP 404: Not Found')
            return subprocess.CompletedProcess(argv, 0, stdout=self.manifest(), stderr='')

        with patch.object(app.subprocess, 'run', side_effect=answer):
            text, error = app.remote_manifest('owner/OldGame', 'main')
        self.assertEqual(error, '')
        self.assertIn('oldgame', text)
        # The new name is asked for first; the old one is only the fallback.
        self.assertIn(app.MANIFEST, asked[0])
        self.assertIn('surfacedump.json', asked[1])

    def test_neither_manifest_name_is_a_problem_only_an_absence(self):
        missing = subprocess.CompletedProcess([], 1, stdout='', stderr='HTTP 404: Not Found')
        with patch.object(app.subprocess, 'run', return_value=missing):
            text, error = app.remote_manifest('owner/OldGame', 'main')
        self.assertEqual((text, error), (None, ''))

    def test_an_issue_url_becomes_the_repository_and_number_to_react_on(self):
        self.assertEqual(app.issue_ref('https://github.com/owner/OldGame/issues/4'),
                         ('owner/OldGame', '4'))
        self.assertEqual(app.issue_ref('https://github.com/owner/OldGame/issues/4/'),
                         ('owner/OldGame', '4'))
        # Anything else marks nothing rather than guessing at a target.
        self.assertEqual(app.issue_ref('https://github.com/owner/OldGame/pull/4'), ('', ''))
        self.assertEqual(app.issue_ref(''), ('', ''))

    def test_a_healthy_first_deploy_marks_the_issue_that_asked_for_it(self):
        calls = []

        def answer(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout='[]', stderr='')

        with patch.object(app.subprocess, 'run', side_effect=answer):
            app.react('https://github.com/owner/OldGame/issues/4', 'done')
        posted = [argv for argv in calls if 'POST' in argv]
        self.assertEqual(len(posted), 1)
        self.assertIn('/repos/owner/OldGame/issues/4/reactions', posted[0])
        self.assertIn('content=hooray', posted[0])

    def test_an_unreadable_manifest_is_reported_not_guessed_at(self):
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', '')
        with patch.object(app, 'remote_manifest', return_value=('{not json', '')):
            apps, problems = app.load_apps(self.work)
        self.assertEqual(apps, [])
        self.assertIn('not valid JSON', problems[0])
        with patch.object(app, 'remote_manifest', return_value=(None, 'HTTP 503')):
            apps, problems = app.load_apps(self.work)
        self.assertEqual(apps, [])
        self.assertIn('HTTP 503', problems[0])

    def test_one_slug_cannot_be_claimed_by_two_sources(self):
        (self.work / 'apps' / 'oldgame').mkdir()
        (self.work / 'apps' / 'oldgame' / 'app.json').write_text(self.manifest())
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', '')
        with patch.object(app, 'remote_manifest', return_value=(self.manifest(), '')):
            apps, problems = app.load_apps(self.work)
        self.assertEqual(len(apps), 1)
        self.assertIn('declared twice', problems[0])

    def test_a_transient_read_failure_never_takes_a_running_app_down(self):
        # A 404 from a broken token must not look like "the owner deleted it".
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', '')
        app.save_state({'oldgame': {'digest': 'x@sha256:a', 'port': 8100, 'healthy': True,
                                    'origin': 'owner/OldGame', 'announced': True}})
        calls = []
        with patch.object(app, 'checkout', return_value=self.work), \
             patch.object(app, 'remote_manifest', return_value=(None, '')), \
             patch.object(app, 'run', side_effect=lambda argv, **kw: calls.append(argv) or ''), \
             contextlib.redirect_stdout(io.StringIO()) as out, \
             contextlib.redirect_stderr(io.StringIO()):
            app.sync()
        self.assertIn('leaving its stack alone', out.getvalue())
        self.assertEqual([c for c in calls if 'down' in c], [])
        self.assertIn('oldgame', app.state())

    def test_forgetting_a_repository_takes_its_stack_down(self):
        app.save_state({'oldgame': {'digest': 'x@sha256:a', 'port': 8100, 'healthy': True,
                                    'origin': 'owner/OldGame', 'announced': True}})
        calls = []
        with patch.object(app, 'checkout', return_value=self.work), \
             patch.object(app, 'run', side_effect=lambda argv, **kw: calls.append(argv) or ''), \
             contextlib.redirect_stdout(io.StringIO()) as out, \
             contextlib.redirect_stderr(io.StringIO()):
            app.sync()
        self.assertIn('no longer declared, stack down', out.getvalue())
        self.assertTrue(any(c[:4] == ['docker', 'compose', '-p', 'sd-oldgame'] for c in calls))
        self.assertEqual(app.state(), {})

    def test_the_owner_is_told_once_when_an_app_comes_up(self):
        one = {'slug': 'oldgame', 'port': 8117, 'origin': 'owner/OldGame',
               'issue': 'https://github.com/owner/OldGame/issues/4', 'image': 'ghcr.io/o/g',
               'compose': self.home / 'compose.yml', 'directory': self.home,
               'volume_names': [], 'mounts': {}, 'env': {}, 'secrets': []}
        known = {}
        with patch.object(app, 'run', return_value=''), \
             patch.object(app, 'digest_of', return_value='ghcr.io/o/g@sha256:abc'), \
             patch.object(app, 'compose'), \
             patch.object(app, 'healthy', return_value=(True, 'HTTP 200')), \
             patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            app.reconcile(one, known)
            body = fake.run.call_args.args[0]
            self.assertEqual(body[:3], ['gh', 'issue', 'comment'])
            told = body[body.index('--body') + 1]
            self.assertIn('localhost:8117', told)
            self.assertIn('Subdomain: `oldgame`', told)
            self.assertTrue(known['oldgame']['announced'])
            # A second reconcile of a healthy app says nothing further.
            fake.run.reset_mock()
            app.reconcile(one, known)
            fake.run.assert_not_called()

    # --- telling the owner when a deploy goes wrong -------------------------

    def one_app(self):
        return {'slug': 'oldgame', 'port': 8117, 'origin': 'owner/OldGame',
                'issue': 'https://github.com/owner/OldGame/issues/4', 'image': 'ghcr.io/o/g',
                'compose': self.home / 'compose.yml', 'directory': self.home,
                'volume_names': [], 'mounts': {}, 'env': {}, 'secrets': []}

    @staticmethod
    def bodies(fake):
        """Every issue comment body written through the patched subprocess."""
        written = []
        for call in fake.run.call_args_list:
            argv = call.args[0]
            if argv[:3] == ['gh', 'issue', 'comment']:
                written.append(argv[argv.index('--body') + 1])
        return written

    def deploying(self, healthy, digest='ghcr.io/o/g@sha256:new'):
        """reconcile() with Docker stubbed and `healthy` deciding the outcome."""
        return (patch.object(app, 'run', return_value=''),
                patch.object(app, 'digest_of', return_value=digest),
                patch.object(app, 'compose'),
                patch.object(app, 'healthy', return_value=healthy))

    def test_a_first_deploy_that_never_comes_up_says_so_on_the_issue(self):
        known = {}
        runs, digest, composer, health = self.deploying((False, 'HTTP 502'))
        with runs, digest, composer, health, patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            line = app.reconcile(self.one_app(), known)
        self.assertIn('stack stopped, nothing to roll back to', line)
        told = self.bodies(fake)
        self.assertEqual(len(told), 1)
        self.assertIn('@' + app.OWNER, told[0])
        self.assertIn('never answered its health check', told[0])
        self.assertIn('HTTP 502', told[0])
        self.assertEqual(known['oldgame']['alerted'], 'down')

    def failing_run(self, known):
        """One reconcile of a permanently broken app; returns what it commented."""
        runs, digest, composer, health = self.deploying((False, 'HTTP 502'))
        with runs, digest, composer, health, patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            app.reconcile(self.one_app(), known)
            return self.bodies(fake)

    def test_the_same_failure_is_reported_once_not_every_five_minutes(self):
        known = {}
        self.assertEqual(len(self.failing_run(known)), 1)
        # Still broken, still the same reason: the owner has been told, and a
        # comment every five minutes would train them to ignore the thread.
        self.assertEqual(self.failing_run(known), [])
        self.assertEqual(self.failing_run(known), [])
        self.assertEqual(known['oldgame']['alerted'], 'down')

    def test_a_bad_image_is_rolled_back_reported_and_not_tried_again(self):
        known = {'oldgame': {'digest': 'ghcr.io/o/g@sha256:old', 'port': 8117, 'healthy': True,
                             'origin': 'owner/OldGame', 'announced': True}}
        runs, digest, composer, _ = self.deploying((False, 'HTTP 500'))
        with runs, digest, composer, \
             patch.object(app, 'healthy', side_effect=[(False, 'HTTP 500'), (True, 'HTTP 200')]), \
             patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            line = app.reconcile(self.one_app(), known)
            told = self.bodies(fake)
        self.assertIn('rolled back to the previous image', line)
        self.assertIn('latest commit is **not** live', told[0])
        self.assertEqual(known['oldgame']['digest'], 'ghcr.io/o/g@sha256:old')
        # Announced once already: a rollback must not re-post the Cloudflare step.
        self.assertTrue(known['oldgame']['announced'])
        self.assertEqual(known['oldgame']['origin'], 'owner/OldGame')
        # The next tick must NOT redeploy the image that just failed, or the app
        # flaps down and up every five minutes until somebody notices.
        runs, digest, composer, health = self.deploying((True, 'HTTP 200'))
        with runs, digest, composer, health, patch.object(app, 'compose') as second:
            line = app.reconcile(self.one_app(), known)
        second.assert_not_called()
        self.assertIn('holding', line)

    def test_an_app_that_comes_back_says_so_and_stops_being_alerted(self):
        known = {'oldgame': {'digest': 'ghcr.io/o/g@sha256:old', 'port': 8117, 'healthy': False,
                             'origin': 'owner/OldGame', 'announced': True, 'alerted': 'down'}}
        runs, digest, composer, health = self.deploying((True, 'HTTP 200'))
        with runs, digest, composer, health, patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            app.reconcile(self.one_app(), known)
            told = self.bodies(fake)
        self.assertEqual(len(told), 1)
        self.assertIn('healthy again', told[0])
        self.assertNotIn('Subdomain', told[0])        # it was announced long ago
        self.assertEqual(known['oldgame']['alerted'], '')

    def test_an_app_that_was_never_in_trouble_stays_quiet_on_success(self):
        known = {'oldgame': {'digest': 'ghcr.io/o/g@sha256:old', 'port': 8117, 'healthy': True,
                             'origin': 'owner/OldGame', 'announced': True}}
        runs, digest, composer, health = self.deploying((True, 'HTTP 200'))
        with runs, digest, composer, health, patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            app.reconcile(self.one_app(), known)
        self.assertEqual(self.bodies(fake), [])

    def test_an_image_that_was_never_built_is_reported_from_sync(self):
        # Declared by the repository's own manifest, which is where the issue
        # that asked for it is recorded - a local apps/ entry has no issue.
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', 'https://github.com/owner/OldGame/issues/4')
        with patch.object(app, 'checkout', return_value=self.work), \
             patch.object(app, 'remote_manifest', return_value=(self.manifest(), '')), \
             patch.object(app, 'reconcile', side_effect=RuntimeError('docker pull failed')), \
             patch.object(app, 'subprocess') as fake, \
             contextlib.redirect_stdout(io.StringIO()) as out, \
             contextlib.redirect_stderr(io.StringIO()):
            # sync() catches subprocess.TimeoutExpired, so the patched module has
            # to keep handing back a real exception class.
            fake.TimeoutExpired = subprocess.TimeoutExpired
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            code = app.sync()
            told = self.bodies(fake)
        self.assertEqual(code, 1)
        self.assertIn('FAILED', out.getvalue())
        self.assertIn('could not be deployed', told[0])
        # The most likely cause on a first deploy, named so it is not a puzzle.
        self.assertIn('Actions tab', told[0])


if __name__ == '__main__':
    unittest.main()
