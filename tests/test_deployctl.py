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
        self.declare('probe', port=8198)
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
    def serve(self, *statuses):
        """The port of a server answering with each status in turn, last one repeating."""
        answers = list(statuses)

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(answers[0] if len(answers) == 1 else answers.pop(0))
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

    def test_an_app_serving_nothing_but_500s_is_not_healthy(self):
        # It used to be: urlopen raises for 5xx exactly as it does for 4xx, and
        # the handler read any raised code as proof that something was serving.
        port = self.serve(500)
        with patch.object(app, 'HEALTH_INTERVAL', 0.01):
            ok, detail = app.healthy({'port': port, 'health': '/', 'health_timeout': 0.2})
        self.assertFalse(ok)
        self.assertEqual(detail, 'HTTP 500')

    def test_a_5xx_while_the_app_starts_is_retried_not_believed(self):
        # The reason a 5xx is retried rather than failed outright: an app that
        # answers 503 for its first two seconds is starting, not broken.
        port = self.serve(503, 503, 200)
        with patch.object(app, 'HEALTH_INTERVAL', 0.01):
            ok, detail = app.healthy({'port': port, 'health': '/', 'health_timeout': 5})
        self.assertTrue(ok)
        self.assertEqual(detail, 'HTTP 200')

    def test_the_watchdog_can_ask_for_less_patience_than_a_deploy(self):
        port = self.serve(500)
        with patch.object(app, 'HEALTH_INTERVAL', 0.01):
            ok, _ = app.healthy({'port': port, 'health': '/', 'health_timeout': 600}, timeout=0.2)
        self.assertFalse(ok)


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


class WatchdogTests(unittest.TestCase):
    """An app that was healthy and now is not, noticed between two deploys."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'SURFACEDUMP_HOME': str(self.home),
                                           'SURFACEDUMP_DATA': str(self.home / 'data'),
                                           'SURFACEDUMP_SECRETS': str(self.home / 'secrets')})
        self.env.start()
        (self.home / 'compose.yml').write_text('services: {}\n')
        # The visibility lookup is cached for the life of the process, so a test
        # that did not clear it would answer with the previous test's repository.
        app._VISIBILITY.clear()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def one_app(self):
        return {'slug': 'oldgame', 'port': 8117, 'origin': 'owner/OldGame',
                'issue': 'https://github.com/owner/OldGame/issues/4', 'image': 'ghcr.io/o/g',
                'health': '/healthz', 'compose': self.home / 'compose.yml',
                'directory': self.home, 'volume_names': [], 'mounts': {}, 'env': {},
                'secrets': []}

    @staticmethod
    def serving():
        """State for an app deployed on the current image and last seen healthy."""
        return {'oldgame': {'digest': 'ghcr.io/o/g@sha256:new', 'port': 8117, 'healthy': True,
                            'served': True, 'origin': 'owner/OldGame', 'announced': True,
                            'updated': 1000.0, 'detail': 'HTTP 200'}}

    def gh(self, visibility='PRIVATE', created='https://github.com/owner/OldGame/issues/12',
           log='web-1 | TypeError: cannot read property of undefined'):
        """(calls, patches) for one tick: Docker stubbed out, gh answering.

        `app.run` stands in for every Docker call, which is also where the
        container log comes from, so the ticket body is exercised for real.
        """
        calls = []

        def answer(argv, **kwargs):
            calls.append(argv)
            if argv[1:3] == ['repo', 'view']:
                return subprocess.CompletedProcess(argv, 0, stderr='',
                                                   stdout=json.dumps({'visibility': visibility}))
            if argv[1:3] == ['issue', 'create']:
                return subprocess.CompletedProcess(argv, 0 if created else 1,
                                                   stdout=created, stderr='')
            return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

        return calls, (patch.object(app, 'run', return_value=log),
                       patch.object(app, 'digest_of', return_value='ghcr.io/o/g@sha256:new'),
                       patch.object(app, 'compose'),
                       patch.object(app.subprocess, 'run', side_effect=answer))

    @staticmethod
    def created(calls):
        """The argv of every `gh issue create` in a run."""
        return [argv for argv in calls if argv[1:3] == ['issue', 'create']]

    @staticmethod
    def body(argv):
        return argv[argv.index('--body') + 1]

    def tick(self, known, health, **world):
        """One reconcile of an app whose image has not changed. Returns (line, calls)."""
        calls, (runs, digest, composer, gh) = self.gh(**world)
        with runs, digest, composer, gh, \
             patch.object(app, 'healthy', return_value=health):
            line = app.reconcile(self.one_app(), known)
        return line, calls

    def test_an_app_that_breaks_between_deploys_files_a_ticket_with_its_log(self):
        # The deploy-time check passed weeks ago; nothing looked again until now.
        known = self.serving()
        line, calls = self.tick(known, (False, 'HTTP 500'))
        self.assertIn('UNHEALTHY (HTTP 500)', line)
        self.assertIn('issues/12', line)
        filed = self.created(calls)
        self.assertEqual(len(filed), 1)
        self.assertIn('--repo', filed[0])
        self.assertEqual(filed[0][filed[0].index('--repo') + 1], 'owner/OldGame')
        self.assertEqual(filed[0][filed[0].index('--label') + 1], app.TICKET_LABEL)
        told = self.body(filed[0])
        self.assertIn('HTTP 500', told)
        self.assertIn('127.0.0.1:8117/healthz', told)
        self.assertIn('TypeError: cannot read property', told)
        entry = known['oldgame']
        self.assertFalse(entry['healthy'])
        self.assertEqual(entry['ticket'], 'https://github.com/owner/OldGame/issues/12')
        # What the app was deployed from is untouched: this is a symptom, not a deploy.
        self.assertEqual(entry['digest'], 'ghcr.io/o/g@sha256:new')
        self.assertTrue(entry['served'])

    def test_the_label_is_created_before_the_ticket_asks_for_it(self):
        # Nobody can file against a label the repository does not offer.
        _, calls = self.tick(self.serving(), (False, 'HTTP 500'))
        verbs = [argv[1:3] for argv in calls]
        self.assertIn(['label', 'create'], verbs)
        self.assertLess(verbs.index(['label', 'create']), verbs.index(['issue', 'create']))

    def test_one_outage_files_one_ticket_not_one_every_five_minutes(self):
        known = self.serving()
        self.assertEqual(len(self.created(self.tick(known, (False, 'HTTP 500'))[1])), 1)
        for _ in range(3):
            line, calls = self.tick(known, (False, 'HTTP 503'))
            self.assertEqual(self.created(calls), [])
            self.assertIn('UNHEALTHY', line)

    def test_the_stack_is_left_running_while_the_ticket_is_open(self):
        # A container that has served for a month must not be torn down over a
        # health check: `restart: unless-stopped` is the recovery path, not this.
        known = self.serving()
        calls, (runs, digest, composer, gh) = self.gh()
        with runs, digest, gh, composer as composing, \
             patch.object(app, 'healthy', return_value=(False, 'HTTP 500')):
            app.reconcile(self.one_app(), known)
            app.reconcile(self.one_app(), known)
            composing.assert_not_called()

    def test_an_app_that_comes_back_says_so_and_the_next_outage_is_a_new_ticket(self):
        known = self.serving()
        self.tick(known, (False, 'HTTP 500'))
        line, calls = self.tick(known, (True, 'HTTP 200'))
        self.assertIn('healthy again', line)
        commented = [argv for argv in calls if argv[1:3] == ['issue', 'comment']]
        self.assertEqual(len(commented), 1)
        self.assertIn('https://github.com/owner/OldGame/issues/12', commented[0])
        self.assertIn('intermittent rather than gone', self.body(commented[0]))
        self.assertTrue(known['oldgame']['healthy'])
        self.assertEqual(known['oldgame']['ticket'], '')
        # A ticket is never closed from here, and the outage after it is its own.
        self.assertEqual([argv for argv in calls if argv[1:3] == ['issue', 'close']], [])
        self.assertEqual(len(self.created(self.tick(known, (False, 'HTTP 500'))[1])), 1)

    def test_a_healthy_tick_says_nothing_and_keeps_the_deploy_time(self):
        known = self.serving()
        line, calls = self.tick(known, (True, 'HTTP 200'))
        self.assertEqual(line, 'oldgame: already current')
        self.assertEqual([argv for argv in calls if argv[1:3] == ['issue', 'create']], [])
        # `updated` is when this app was deployed, which is what status reports.
        self.assertEqual(known['oldgame']['updated'], 1000.0)

    def test_a_public_repository_is_told_without_the_container_log(self):
        _, calls = self.tick(self.serving(), (False, 'HTTP 500'), visibility='PUBLIC')
        told = self.body(self.created(calls)[0])
        self.assertNotIn('TypeError: cannot read property', told)
        self.assertIn('docker compose -p sd-oldgame logs', told)
        self.assertIn('HTTP 500', told)

    def test_a_repository_that_cannot_be_read_is_treated_as_public(self):
        _, calls = self.tick(self.serving(), (False, 'HTTP 500'), visibility='')
        self.assertNotIn('TypeError: cannot read property', self.body(self.created(calls)[0]))

    def test_a_value_set_on_the_host_never_reaches_the_ticket(self):
        # The log is written by code nobody here reviewed; an app printing its own
        # configuration on startup is ordinary.
        with contextlib.redirect_stdout(io.StringIO()):
            app.secrets('oldgame', ['SESSION_KEY=hunter2-and-then-some'], [])
        _, calls = self.tick(self.serving(), (False, 'HTTP 500'),
                             log='web-1 | starting with SESSION_KEY=hunter2-and-then-some')
        told = self.body(self.created(calls)[0])
        self.assertNotIn('hunter2-and-then-some', told)
        self.assertIn('<SESSION_KEY redacted>', told)

    def test_a_ticket_that_could_not_be_filed_is_not_recorded_as_filed(self):
        known = self.serving()
        line, calls = self.tick(known, (False, 'HTTP 500'), created='')
        self.assertIn('could not file a ticket in owner/OldGame', line)
        self.assertFalse(known['oldgame'].get('ticket'))
        # ...so the next tick tries again rather than going quiet.
        self.assertEqual(len(self.created(self.tick(known, (False, 'HTTP 500'))[1])), 1)

    def test_a_refused_connection_still_makes_a_title_that_fits_on_a_line(self):
        refused = '<urlopen error [Errno 111] Connection refused> ' * 4
        _, calls = self.tick(self.serving(), (False, refused))
        filed = self.created(calls)[0]
        title = filed[filed.index('--title') + 1]
        self.assertLessEqual(len(title), 110)
        self.assertIn('oldgame is not serving:', title)
        self.assertIn('Connection refused', title)
        # The whole of it is still in the body, where there is room for it.
        self.assertIn(refused.strip(), self.body(filed))

    def test_an_app_waiting_for_a_secret_is_never_watched(self):
        # It is not running, it claims no port, and nothing is wrong with it. A
        # ticket saying "this used to work" would be false.
        known = self.serving()
        one = dict(self.one_app(), secrets=['SESSION_KEY'])
        calls, (runs, digest, composer, gh) = self.gh()
        with runs, digest, composer, gh, \
             patch.object(app, 'healthy', return_value=(False, 'HTTP 500')) as probe:
            line = app.reconcile(one, known)
        self.assertIn('waiting for secrets', line)
        probe.assert_not_called()
        self.assertEqual(self.created(calls), [])

    def test_an_app_that_never_came_up_is_the_deploy_path_not_a_ticket(self):
        # A first deploy that fails already comments on the issue that asked for
        # the app. A watchdog ticket always means "this used to work".
        known = {}
        calls, (runs, digest, composer, gh) = self.gh()
        with runs, digest, composer, gh, \
             patch.object(app, 'healthy', return_value=(False, 'HTTP 502')):
            line = app.reconcile(self.one_app(), known)
        self.assertIn('nothing to roll back to', line)
        self.assertEqual(self.created(calls), [])
        self.assertFalse(known['oldgame'].get('served'))

    def test_the_ticket_goes_to_the_repository_that_declares_the_app(self):
        self.assertEqual(app.ticket_repo({'origin': 'owner/OldGame'}), 'owner/OldGame')
        # A mini project in the monorepo: the repository, not the directory in it.
        self.assertEqual(app.ticket_repo({'origin': 'owner/SurfaceDump apps/tetris'}),
                         'owner/SurfaceDump')
        self.assertEqual(app.ticket_repo({'origin': ''}), '')

    def test_an_app_known_only_from_an_older_state_file_is_still_watched(self):
        # Written before `served` existed: it must not redeploy, and it must be
        # probed like any other running app.
        known = self.serving()
        known['oldgame'].pop('served')
        line, calls = self.tick(known, (False, 'HTTP 500'))
        self.assertIn('already current', line)
        self.assertEqual(len(self.created(calls)), 1)

    def test_a_deploy_that_fixes_an_open_outage_says_so_on_its_ticket(self):
        known = self.serving()
        self.tick(known, (False, 'HTTP 500'))
        calls, (runs, _, composer, gh) = self.gh()
        with runs, composer, gh, \
             patch.object(app, 'digest_of', return_value='ghcr.io/o/g@sha256:fixed'), \
             patch.object(app, 'healthy', return_value=(True, 'HTTP 200')):
            line = app.reconcile(self.one_app(), known)
        self.assertIn('deployed', line)
        commented = [argv for argv in calls if argv[1:3] == ['issue', 'comment']]
        self.assertIn('https://github.com/owner/OldGame/issues/12', commented[-1])
        self.assertIn('may already be fixed', self.body(commented[-1]))
        self.assertEqual(known['oldgame']['ticket'], '')

    def test_an_app_held_on_a_refused_image_is_watched_too(self):
        # It is serving the previous digest; nothing about that is less worth
        # checking, and the next image is deliberately not tried again.
        known = {'oldgame': {'digest': 'ghcr.io/o/g@sha256:old', 'port': 8117, 'healthy': True,
                             'served': True, 'refused': 'ghcr.io/o/g@sha256:new',
                             'origin': 'owner/OldGame', 'announced': True, 'updated': 1000.0}}
        line, calls = self.tick(known, (False, 'HTTP 500'))
        self.assertIn('holding', line)
        self.assertIn('UNHEALTHY', line)
        self.assertEqual(len(self.created(calls)), 1)
        self.assertEqual(known['oldgame']['digest'], 'ghcr.io/o/g@sha256:old')


class PreviewTests(unittest.TestCase):
    """One stack per open pull request, and the one hostname they share."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'SURFACEDUMP_HOME': str(self.home),
                                           'SURFACEDUMP_DATA': str(self.home / 'data'),
                                           'SURFACEDUMP_SECRETS': str(self.home / 'secrets')})
        self.env.start()
        self.work = self.home / 'repo'
        (self.work / 'apps').mkdir(parents=True)
        with contextlib.redirect_stdout(io.StringIO()):
            app.register('owner/OldGame', 'main', 'https://github.com/owner/OldGame/issues/4')

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    @staticmethod
    def manifest(slug='oldgame', **overrides):
        data = {'slug': slug, 'image': f'ghcr.io/owner/{slug}'}
        data.update(overrides)
        return json.dumps(data)

    @staticmethod
    def pull(number=7, repo='owner/OldGame', **overrides):
        one = {'number': number, 'headRefOid': f'{number:040d}', 'headRefName': f'branch-{number}',
               'title': 'a change', 'url': f'https://github.com/{repo}/pull/{number}',
               'isDraft': False, 'isCrossRepository': False}
        one.update(overrides)
        return one

    def gh(self, pulls=(), files=(), monorepo=()):
        """A gh stub: `pr list` answers per repository, `pr view` the files."""
        listed = {'owner/OldGame': [], app.REPOSITORY: []}
        for one in pulls:
            listed.setdefault(one['url'].split('/pull/')[0][len('https://github.com/'):],
                              []).append(one)
        for one in monorepo:
            listed[app.REPOSITORY].append(one)

        def answer(argv):
            if argv[:2] == ['pr', 'list']:
                return json.dumps(listed.get(argv[argv.index('--repo') + 1], []))
            if argv[:2] == ['pr', 'view']:
                return json.dumps({'files': [{'path': path} for path in files]})
            return ''

        return patch.object(app, 'quiet', side_effect=answer)

    def reading(self, manifests):
        """remote_file answering a {path: text} map at a pull request's head only.

        Nothing is on the default branch, so these tests see previews and only
        previews: the app itself being deployed as well is another test's
        subject and would be noise in every assertion here.
        """
        return patch.object(app, 'remote_file', side_effect=lambda repo, path, ref: (
            manifests.get(path) if len(ref) == 40 else None, ''))

    def load(self, pulls=(), manifests=None, files=(), monorepo=()):
        manifests = {'deploy.json': self.manifest()} if manifests is None else manifests
        with self.gh(pulls, files, monorepo), self.reading(manifests), \
             contextlib.redirect_stderr(io.StringIO()):
            return app.load_apps(self.work, previews=True)

    # --- what a preview is ------------------------------------------------

    def test_an_open_pull_request_becomes_its_own_stack_on_its_own_commit(self):
        apps, problems = self.load([self.pull(7)])
        self.assertEqual(problems, [])
        one = apps[0]
        self.assertEqual(one['slug'], 'pr-7-oldgame')
        self.assertEqual(one['image'], 'ghcr.io/owner/oldgame:' + f'{7:040d}')
        self.assertEqual(one['hostname'], 'pr-7-oldgame.' + app.DOMAIN)
        self.assertEqual(one['origin'], 'owner/OldGame#7')
        self.assertEqual(one['preview']['url'], 'https://github.com/owner/OldGame/pull/7')
        # Its port comes from the same pool, so it can never land on a live app.
        self.assertTrue(app.PORT_RANGE[0] <= one['port'] < app.ROUTER_PORT)

    def test_a_preview_borrows_the_values_but_never_the_data(self):
        apps, _ = self.load([self.pull(7)], {'deploy.json': self.manifest(
            secrets=['SESSION_KEY'], volumes={'data': '/app/data'})})
        one = apps[0]
        self.assertEqual(app.secrets_slug(one), 'oldgame')
        self.assertEqual(app.env_file(app.secrets_slug(one)).name, 'oldgame.env')
        # An unset value stops the preview exactly as it stops the app itself.
        self.assertEqual(app.missing_secrets(one), ['SESSION_KEY'])
        app.save_secrets(app.ensure_env_file('oldgame'), {'SESSION_KEY': 'value-here'})
        self.assertEqual(app.missing_secrets(one), [])
        # The data directory is the preview's own, and empty.
        self.assertEqual(app.ensure_volumes(one), self.home / 'data' / 'pr-7-oldgame')
        self.assertTrue((self.home / 'data' / 'pr-7-oldgame' / 'data').is_dir())

    def test_an_app_can_refuse_to_be_previewed(self):
        apps, problems = self.load([self.pull(7)], {'deploy.json': self.manifest(preview=False)})
        self.assertEqual((apps, problems), ([], []))

    def test_a_disabled_app_is_not_previewed_either(self):
        apps, problems = self.load([self.pull(7)], {'deploy.json': self.manifest(enabled=False)})
        self.assertEqual((apps, problems), ([], []))

    def test_a_draft_and_a_fork_are_both_left_alone(self):
        apps, _ = self.load([self.pull(7, isDraft=True), self.pull(8, isCrossRepository=True)])
        self.assertEqual(apps, [])

    def test_a_branch_without_a_manifest_is_silence_not_a_problem(self):
        apps, problems = self.load([self.pull(7)], {})
        self.assertEqual((apps, problems), ([], []))

    def test_a_manifest_that_cannot_be_read_is_reported(self):
        with self.gh([self.pull(7)]), \
             patch.object(app, 'remote_file', side_effect=lambda repo, path, ref: (
                 None, 'HTTP 500' if len(ref) == 40 else '')), \
             contextlib.redirect_stderr(io.StringIO()):
            apps, problems = app.load_apps(self.work, previews=True)
        self.assertEqual(apps, [])
        self.assertIn('could not read', problems[0])

    def test_previews_can_be_switched_off_entirely(self):
        with patch.object(app, 'PREVIEWS', False):
            apps, problems = self.load([self.pull(7)])
        self.assertEqual((apps, problems), ([], []))

    def test_a_long_repository_name_still_makes_a_legal_slug(self):
        slug = app.preview_slug(1234, 'a-very-long-application-name-indeed')
        self.assertTrue(app.SLUG.match(slug), slug)
        self.assertTrue(slug.startswith('pr-1234-'))

    # --- the monorepo -----------------------------------------------------

    def test_a_monorepo_pull_request_previews_the_directories_it_touches(self):
        apps, problems = self.load(monorepo=[self.pull(3, repo=app.REPOSITORY)],
                                   files=['apps/tetris/app.json', 'README.md'],
                                   manifests={'apps/tetris/app.json': self.manifest('tetris')})
        self.assertEqual(problems, [])
        self.assertEqual([one['slug'] for one in apps], ['pr-3-tetris'])
        self.assertEqual(apps[0]['origin'], app.REPOSITORY + '#3')

    def test_an_app_with_its_own_compose_file_is_refused_rather_than_guessed_at(self):
        apps, problems = self.load(
            monorepo=[self.pull(3, repo=app.REPOSITORY)], files=['apps/tetris/app.json'],
            manifests={'apps/tetris/app.json': self.manifest('tetris'),
                       'apps/tetris/compose.yml': 'services: {}'})
        self.assertEqual(apps, [])
        self.assertIn('brings its own compose.yml', problems[0])

    # --- the cap ----------------------------------------------------------

    def test_the_cap_refuses_a_new_preview_and_never_a_running_one(self):
        running = [self.pull(n) for n in (11, 12)]
        fresh = self.pull(13)
        with patch.object(app, 'PREVIEW_MAX', 2):
            apps, problems = self.load(running + [fresh])
        self.assertEqual(sorted(one['slug'] for one in apps),
                         ['pr-11-oldgame', 'pr-12-oldgame'])
        self.assertIn('over the preview cap', problems[0])
        # Now 13 is the one already serving: it keeps its place, 11 loses it.
        app.save_state({'pr-13-oldgame': {'port': 8103, 'digest': 'x', 'preview': {}}})
        with patch.object(app, 'PREVIEW_MAX', 2):
            apps, _ = self.load(running + [fresh])
        self.assertIn('pr-13-oldgame', [one['slug'] for one in apps])

    # --- ports and the router ---------------------------------------------

    def test_the_router_port_is_never_handed_to_an_app(self):
        apps, problems = app.assign_ports(
            [{'slug': 'one', 'port': app.ROUTER_PORT}], {})
        self.assertEqual(apps, [])
        self.assertIn('preview router', problems[0])

    def test_the_router_sends_each_hostname_to_its_own_port(self):
        text = app.router_conf_text([('pr-7-oldgame.clicque.de', 8103),
                                     ('pr-9-tetris.clicque.de', 8104)])
        self.assertIn('server_name pr-7-oldgame.clicque.de;', text)
        self.assertIn('proxy_pass http://127.0.0.1:8103;', text)
        self.assertIn('proxy_pass http://127.0.0.1:8104;', text)
        # The wildcard catches every name the tunnel has no entry for, so
        # anything that is not a live preview has to be told no.
        self.assertIn('default_server', text)
        self.assertIn('return 404', text)
        # Loopback only, exactly like every app it forwards to.
        self.assertNotIn('listen 8199', text)
        self.assertIn(f'listen 127.0.0.1:{app.ROUTER_PORT}', text)

    def test_the_router_is_reloaded_when_the_set_of_previews_changes(self):
        with patch.object(app, 'run') as ran:
            app.route_previews([('pr-7-oldgame.clicque.de', 8103)])
            first = [argv for argv, in [(call.args[0],) for call in ran.call_args_list]]
        self.assertIn(['docker', 'exec', 'sd-preview-router', 'nginx', '-s', 'reload'], first)
        # Same set, same config: brought up, never reloaded for nothing.
        with patch.object(app, 'run') as ran:
            app.route_previews([('pr-7-oldgame.clicque.de', 8103)])
            again = [call.args[0] for call in ran.call_args_list]
        self.assertNotIn(['docker', 'exec', 'sd-preview-router', 'nginx', '-s', 'reload'], again)

    def test_the_router_comes_down_when_there_is_nothing_to_route(self):
        with patch.object(app, 'run'):
            app.route_previews([('pr-7-oldgame.clicque.de', 8103)])
        with patch.object(app, 'run') as ran:
            self.assertEqual(app.route_previews([]), '')
            self.assertIn('down', ran.call_args.args[0])

    # --- the lifetime of a preview ----------------------------------------

    def preview_app(self, number=7):
        (self.home / 'compose.yml').write_text('services: {}\n')
        return {'slug': f'pr-{number}-oldgame', 'port': 8103, 'origin': f'owner/OldGame#{number}',
                'image': f'ghcr.io/owner/oldgame:{number:040d}', 'issue': '',
                'secrets_slug': 'oldgame', 'hostname': f'pr-{number}-oldgame.' + app.DOMAIN,
                'compose': self.home / 'compose.yml', 'directory': self.home,
                'volume_names': [], 'mounts': {}, 'env': {}, 'secrets': [],
                'preview': {'repo': 'owner/OldGame', 'number': number,
                            'url': f'https://github.com/owner/OldGame/pull/{number}',
                            'sha': f'{number:040d}', 'base': 'oldgame', 'branch': 'b'}}

    @staticmethod
    def comments(fake):
        """Every pull request comment body written through the patched subprocess."""
        return [argv[argv.index('--body') + 1]
                for argv in [call.args[0] for call in fake.run.call_args_list]
                if argv[:3] == ['gh', 'pr', 'comment']]

    def test_a_preview_that_comes_up_says_where_it_is_once(self):
        known = {}
        with patch.object(app, 'run', return_value=''), \
             patch.object(app, 'digest_of', return_value='ghcr.io/owner/oldgame@sha256:a'), \
             patch.object(app, 'compose'), \
             patch.object(app, 'healthy', return_value=(True, 'HTTP 200')), \
             patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            app.reconcile(self.preview_app(), known)
            told = self.comments(fake)
            self.assertEqual(len(told), 1)
            self.assertIn('https://pr-7-oldgame.' + app.DOMAIN, told[0])
            # Never the issue that asked for the app: this is a branch.
            self.assertEqual([argv for argv in [c.args[0] for c in fake.run.call_args_list]
                              if argv[1:3] == ['issue', 'comment']], [])
            fake.run.reset_mock()
            app.reconcile(self.preview_app(), known)
            self.assertEqual(self.comments(fake), [])
        self.assertEqual(known['pr-7-oldgame']['url'], 'https://pr-7-oldgame.' + app.DOMAIN)

    def test_an_image_that_is_still_building_is_a_wait_not_a_failure(self):
        known = {'pr-7-oldgame': {'digest': 'ghcr.io/owner/oldgame@sha256:old', 'port': 8103,
                                  'healthy': True, 'served': True, 'announced': True,
                                  'origin': 'owner/OldGame#7'}}
        with patch.object(app, 'run', side_effect=RuntimeError('manifest unknown')), \
             patch.object(app, 'compose') as composer, \
             patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            line = app.reconcile(self.preview_app(), known)
        self.assertIn('no image for', line)
        # Nothing was torn down, nothing was said, and what was serving still is.
        composer.assert_not_called()
        self.assertEqual(self.comments(fake), [])
        self.assertEqual(known['pr-7-oldgame']['digest'], 'ghcr.io/owner/oldgame@sha256:old')

    def test_a_preview_that_will_not_come_up_is_reported_on_its_pull_request(self):
        known = {}
        with patch.object(app, 'run', return_value=''), \
             patch.object(app, 'digest_of', return_value='ghcr.io/owner/oldgame@sha256:a'), \
             patch.object(app, 'compose'), \
             patch.object(app, 'healthy', return_value=(False, 'HTTP 502')), \
             patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            line = app.reconcile(self.preview_app(), known)
            told = self.comments(fake)
        self.assertIn('UNHEALTHY', line)
        self.assertEqual(len(told), 1)
        self.assertIn('HTTP 502', told[0])
        # Never @s the owner: a branch that does not build is not an outage.
        self.assertNotIn('@' + app.OWNER, told[0])

    def test_a_preview_never_files_a_ticket_for_anyone_to_work_on(self):
        known = {'pr-7-oldgame': {'digest': 'ghcr.io/owner/oldgame@sha256:a', 'port': 8103,
                                  'healthy': True, 'served': True, 'announced': True,
                                  'origin': 'owner/OldGame#7',
                                  'preview': {'repo': 'owner/OldGame', 'number': 7}}}
        with patch.object(app, 'run', return_value=''), \
             patch.object(app, 'digest_of', return_value='ghcr.io/owner/oldgame@sha256:a'), \
             patch.object(app, 'compose'), \
             patch.object(app, 'healthy', return_value=(False, 'HTTP 500')), \
             patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            line = app.reconcile(self.preview_app(), known)
            asked = [call.args[0] for call in fake.run.call_args_list]
        self.assertEqual(line, 'pr-7-oldgame: already current')
        self.assertEqual([argv for argv in asked if argv[1:3] == ['issue', 'create']], [])

    def test_a_closed_pull_request_takes_its_preview_and_its_data_with_it(self):
        data = self.home / 'data' / 'pr-7-oldgame'
        (data / 'db').mkdir(parents=True)
        (data / 'db' / 'file').write_text('x')
        info = {'port': 8103, 'announced': True, 'digest': 'x',
                'preview': {'repo': 'owner/OldGame', 'number': 7,
                            'url': 'https://github.com/owner/OldGame/pull/7'}}
        with patch.object(app, 'run') as ran, patch.object(app, 'subprocess') as fake:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            line = app.retire_preview('pr-7-oldgame', info, 'owner/OldGame#7 is closed')
            told = self.comments(fake)
        self.assertIn('preview down', line)
        self.assertIn(['docker', 'compose', '-p', 'sd-pr-7-oldgame', 'down'],
                      [call.args[0] for call in ran.call_args_list])
        self.assertFalse(data.exists())
        self.assertEqual(len(told), 1)
        self.assertIn('taken down', told[0])

    def test_a_sync_deploys_a_preview_and_puts_it_behind_the_router(self):
        routed = []
        with patch.object(app, 'checkout', return_value=self.work), \
             patch.object(app, 'load_apps', return_value=([self.preview_app()], [])), \
             patch.object(app, 'run', return_value=''), \
             patch.object(app, 'digest_of', return_value='ghcr.io/owner/oldgame@sha256:a'), \
             patch.object(app, 'compose'), \
             patch.object(app, 'healthy', return_value=(True, 'HTTP 200')), \
             patch.object(app, 'route_previews',
                          side_effect=lambda routes: routed.append(routes) or ''), \
             patch.object(app, 'subprocess') as fake, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            app.sync()
        self.assertIn('deployed', out.getvalue())
        self.assertEqual(routed, [[('pr-7-oldgame.' + app.DOMAIN, 8103)]])
        self.assertEqual(app.state()['pr-7-oldgame']['preview']['number'], 7)

    def running_preview(self):
        app.save_state({'pr-7-oldgame': {
            'port': 8103, 'digest': 'ghcr.io/owner/oldgame@sha256:a', 'healthy': True,
            'served': True, 'announced': True, 'origin': 'owner/OldGame#7',
            'preview': {'repo': 'owner/OldGame', 'number': 7, 'base': 'oldgame',
                        'url': 'https://github.com/owner/OldGame/pull/7'}}})
        data = self.home / 'data' / 'pr-7-oldgame'
        data.mkdir(parents=True)
        return data

    def closing_sync(self, **extra):
        """One sync in which owner/OldGame answers with no open pull requests."""
        with self.gh(), self.reading({}), \
             patch.object(app, 'checkout', return_value=self.work), \
             patch.object(app, 'run') as ran, \
             patch.object(app, 'route_previews', return_value=''), \
             patch.object(app, 'subprocess') as fake, \
             contextlib.redirect_stdout(io.StringIO()) as out, \
             contextlib.redirect_stderr(io.StringIO()):
            fake.run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
            app.sync()
        return out.getvalue(), [call.args[0] for call in ran.call_args_list]

    def test_a_merged_pull_request_takes_its_preview_down_on_the_next_sync(self):
        data = self.running_preview()
        printed, ran = self.closing_sync()
        self.assertIn('is closed, preview down', printed)
        self.assertIn(['docker', 'compose', '-p', 'sd-pr-7-oldgame', 'down'], ran)
        self.assertNotIn('pr-7-oldgame', app.state())
        self.assertFalse(data.exists())

    def test_switching_previews_off_takes_the_running_ones_down(self):
        self.running_preview()
        with patch.object(app, 'PREVIEWS', False):
            printed, ran = self.closing_sync()
        self.assertIn('previews are switched off, preview down', printed)
        self.assertNotIn('pr-7-oldgame', app.state())

    def test_a_repository_that_did_not_answer_never_loses_its_previews(self):
        # The pull request list failed this run. Tearing every preview down and
        # bringing it back five minutes later is the worst of both answers.
        app._LISTED.clear()
        app._OPEN.clear()
        app._CAPPED.clear()
        app.save_state({'pr-7-oldgame': {'port': 8103, 'digest': 'x', 'origin': 'owner/OldGame#7',
                                         'preview': {'repo': 'owner/OldGame', 'number': 7}}})
        with patch.object(app, 'checkout', return_value=self.work), \
             patch.object(app, 'load_apps', return_value=([], [])), \
             patch.object(app, 'run') as ran, patch.object(app, 'route_previews',
                                                           return_value=''), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            app.sync()
        self.assertIn('did not answer', out.getvalue())
        self.assertIn('pr-7-oldgame', app.state())
        self.assertEqual([call for call in ran.call_args_list
                          if 'down' in call.args[0]], [])


if __name__ == '__main__':
    unittest.main()
