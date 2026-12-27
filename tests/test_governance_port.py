"""Exercise the complete governance entrypoint only in disposable homes."""
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from coverage_fixture import fixture_python_no_bytecode

ROOT = Path(__file__).resolve().parents[1]
BRAID_FIXTURE = b'#!/bin/sh\nprintf \'{"continue":true}\\n\'\n'
SPEC = importlib.util.spec_from_file_location('generator', ROOT / 'scripts/generate-codex-policy.py')
GEN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GEN)
IDENTITY_SPEC = importlib.util.spec_from_file_location(
    'marketplace_identity', ROOT / 'codex/scripts/marketplace_identity.py')
IDENTITY = importlib.util.module_from_spec(IDENTITY_SPEC)
sys.modules[IDENTITY_SPEC.name] = IDENTITY
IDENTITY_SPEC.loader.exec_module(IDENTITY)
MARKETPLACE_REVISION_BINDINGS = {
    'openai-bundled': 'value_0178',
    'agent-skills-local': 'value_0179',
    'openai-primary-runtime': 'value_0180',
    'drawio': 'value_0181',
}
DEPENDENCIES = ('scripts/validate-codex-config.py', 'scripts/config_permission_policy.py',
                'scripts/config_marketplace_policy.py',
                'scripts/config_profile_policy.py',
                'scripts/config_project_policy.py',
                'scripts/config_governance_policy.py',
                'scripts/config_mcp_policy.py',
                'scripts/config_projection_policy.py',
                *('scripts/' + p.name for p in sorted((ROOT / 'codex/scripts').glob('runtime_repair_*.py'))),
                'scripts/repair-runtime-config-drift.py',
                'scripts/install-codex.py',
                *('scripts/' + p.name for p in sorted((ROOT / 'codex/scripts').glob('installation_*.py'))),
                'scripts/deployment_scope.py',
                'scripts/desktop_compatibility.py',
                'scripts/migration_scope.py', 'scripts/marketplace_identity.py',
                'schemas/config.schema.json',
                'instructions/compact-prompt.md', 'scripts/project-codex-hooks.py',
                'scripts/hook_manifest_policy.py',
                'model-catalogs/oss-local-qwen35.json',
                'model-catalogs/oss-inspect-gemma4-12b-mlx.json',
                'model-catalogs/oss-security-h4rithd-coder.json')


@lru_cache(maxsize=1)
def empty_git_snapshot(search_path):
    """Keep only immutable bytes from a fresh, template-free repository."""
    with tempfile.TemporaryDirectory(dir=Path('/tmp').resolve()) as home:
        env = dict(PATH=search_path, HOME=home, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        subprocess.run(['git', 'init', '-q', '--template=', home], env=env, cwd=home,
                       capture_output=True, check=True, timeout=30)
        root = Path(home) / '.git'
        return tuple((path.relative_to(root), None if path.is_dir() else path.read_bytes())
                     for path in sorted(root.rglob('*')))


def initialise_fixture_repository(repo, search_path):
    """Materialise independent Git metadata without sharing files between tests."""
    root = repo / '.git'
    root.mkdir()
    for relative, data in empty_git_snapshot(search_path):
        target = root / relative
        if data is None:
            target.mkdir()
        else:
            target.write_bytes(data)


class GitFixtureTests(unittest.TestCase):
    def test_repositories_are_independent(self):
        with tempfile.TemporaryDirectory(dir=Path('/tmp').resolve()) as home:
            first, second = Path(home) / 'first', Path(home) / 'second'
            for repo in (first, second):
                repo.mkdir()
            initialise_fixture_repository(first, os.defpath)
            (first / ".git/HEAD").write_text("ref: refs/heads/changed-by-test\n")
            (first / '.git/index').write_bytes(b'broken')
            with mock.patch.object(subprocess, 'run', side_effect=AssertionError('Repeated Git initialisation')):
                initialise_fixture_repository(second, os.defpath)
            self.assertFalse((second / '.git/index').exists())
            self.assertNotEqual((first / '.git/HEAD').read_bytes(), (second / '.git/HEAD').read_bytes())
            env = dict(PATH=os.defpath, HOME=home, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
            subprocess.run(['git', 'status', '--porcelain'], cwd=second, env=env, check=True, timeout=15)


class GovernancePortTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path('/tmp').resolve())
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.repo = self.home / 'dev/dots'
        self.codex = self.repo / 'codex'
        for relative in DEPENDENCIES:
            target = self.codex / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / 'codex' / relative, target)
        recipes = GEN.read_json(ROOT / 'tests/fixtures/governance-bindings.json')
        bindings = {key: value.replace('@HOME@', str(self.home)) for key, value in recipes.items()}
        binding_file = self.home / 'bindings.json'
        binding_file.write_text(json.dumps(bindings))
        self.generated = GEN.render(binding_file)
        for name, text in self.generated.items():
            filename = 'config.toml' if name == 'config' else name + '.config.toml'
            (self.codex / filename).write_text(text)
        self.root = tomllib.loads(self.generated['config'])
        # The generated policy names synthetic projects under this disposable
        # home. Make them real on every OS so the runtime's stale-temporary-
        # project check evaluates the fixture consistently.
        for value in self.root.get('projects', {}):
            project = Path(value)
            if not project.is_absolute() or not project.is_relative_to(self.home):
                raise ValueError('Fixture project leaves its disposable home')
            project.mkdir(parents=True, exist_ok=True)
        # Test-only manifests exercise source binding; no installed cache is copied.
        for name, marketplace in self.root['marketplaces'].items():
            location = Path(marketplace['source'])
            location.mkdir(parents=True, exist_ok=True)
            (location / 'marketplace.json').write_text(json.dumps({'name': name, 'plugins': [
                {'name': plugin.split('@')[0], 'source': {'source': 'local', 'path': plugin.split('@')[0]}}
                for plugin in self.root['plugins'] if plugin.endswith('@' + name)]}))
        for plugin in self.root['plugins']:
            name, market = plugin.split('@')
            if market in self.root['marketplaces']:
                marker = Path(self.root['marketplaces'][market]['source']) / name / '.codex-plugin'
                marker.mkdir(parents=True, exist_ok=True)
        self.marketplace_revisions = {
            binding: IDENTITY.marketplace_tree_revision(
                Path(self.root['marketplaces'][marketplace]['source']))
            for marketplace, binding in MARKETPLACE_REVISION_BINDINGS.items()
        }
        bindings.update(self.marketplace_revisions)
        binding_file.write_text(json.dumps(bindings))
        self.generated = GEN.render(binding_file)
        for name, text in self.generated.items():
            filename = 'config.toml' if name == 'config' else name + '.config.toml'
            (self.codex / filename).write_text(text)
        self.root = tomllib.loads(self.generated['config'])
        self.env = {'PATH': os.environ['PATH'], 'HOME': str(self.home),
                    'DOTS_TEST_HOME': str(self.home), 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_CONFIG_NOSYSTEM': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
        initialise_fixture_repository(self.repo, self.env['PATH'])

    def runtime_fixture(self):
        runtime = self.home / '.codex'
        runtime.mkdir(exist_ok=True)
        for name, text in self.generated.items():
            filename = 'config.toml' if name == 'config' else name + '.config.toml'
            destination = runtime / filename
            if name == 'config':
                destination.write_text(text)
            else:
                destination.symlink_to(self.codex / filename)
        source = self.codex / 'hooks/hooks.json'
        source.parent.mkdir(parents=True)
        source.write_bytes((ROOT / 'codex/templates/hooks.json').read_bytes())
        # No handler is run, no registry is trusted, and no consent is installed.
        for name in ('auth.json', 'session_index.json', 'state.db'):
            (runtime / name).write_bytes(b'caller-owned synthetic sentinel')
        return source, runtime / 'hooks.json'

    def publish(self, source, target, *args):
        return subprocess.run([*fixture_python_no_bytecode(self.repo), str(self.codex / 'scripts/project-codex-hooks.py'),
                               '--source', str(source), '--target', str(target), *args],
                              env=self.env, capture_output=True, text=True, timeout=15, check=False)

    def test_hook_manifest_policy_rejects_symlink_before_loading(self):
        source, target = self.runtime_fixture()
        policy = self.codex / 'scripts/hook_manifest_policy.py'
        with tempfile.TemporaryDirectory(dir=Path('/tmp').resolve()) as outside:
            candidate = Path(outside) / 'policy.py'
            candidate.write_text("raise AssertionError('unadmitted manifest policy executed')\n")
            policy.unlink()
            policy.symlink_to(candidate)
            result = self.publish(source, target, '--without-braid')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('Hook manifest policy source must not be a symlink', result.stderr)
        self.assertNotIn('unadmitted manifest policy executed', result.stderr)
        self.assertFalse(target.exists())

    def test_full_runtime_check_with_managed_hook_copy(self):
        source, target = self.runtime_fixture()
        target.symlink_to(source)
        result = self.publish(source, target)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(target.is_symlink())
        self.assertFalse(target.samefile(source))
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertTrue(list(target.parent.glob('.hooks-backup-*')))
        result = self.validate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for args in (('--check',), ()):
            result = self.publish(source, target, *args)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('unchanged', result.stdout)
        for name in ('auth.json', 'session_index.json', 'state.db'):
            self.assertEqual((target.parent / name).read_bytes(), b'caller-owned synthetic sentinel')
        target.write_text('{}')
        self.assertNotEqual(self.validate().returncode, 0)

    def test_incomplete_hooks_do_not_replace_runtime(self):
        source, target = self.runtime_fixture()
        target.write_text('preserve-me')
        manifest = json.loads(source.read_text())
        del manifest['hooks']['Stop']
        source.write_text(json.dumps(manifest))
        result = self.publish(source, target)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(), 'preserve-me')
        self.assertFalse(list(target.parent.glob('.hooks-backup-*')))

    def test_braid_copy_rejects_replacement_and_unsafe_metadata(self):
        source, _ = self.runtime_fixture()
        digest = hashlib.sha256(BRAID_FIXTURE).hexdigest()
        braid = source.parent / ('braid-' + digest) / 'braid'
        braid.parent.mkdir()
        braid.write_bytes(BRAID_FIXTURE)
        braid.chmod(0o500)

        def render_without_braid():
            script = (
                'import runpy, sys; from pathlib import Path; '
                'sys.path.insert(0, str(Path(sys.argv[1]).parent)); '
                'publisher = runpy.run_path(sys.argv[1]); '
                'publisher["validate_braid_copy"](Path(sys.argv[2]), sys.argv[3])'
            )
            return subprocess.run(
                [sys.executable, '-B', '-c', script,
                 str(self.codex / 'scripts/project-codex-hooks.py'), str(braid), digest],
                env=self.env, capture_output=True, text=True, timeout=10, check=False)

        original = braid.read_bytes()
        self.assertEqual(render_without_braid().returncode, 0)
        braid.chmod(0o401)
        self.assertNotEqual(render_without_braid().returncode, 0)
        braid.chmod(0o500)
        self.assertEqual(render_without_braid().returncode, 0)
        braid.chmod(0o700)
        braid.write_bytes(original + b'# replacement\n')
        braid.chmod(0o500)
        self.assertNotEqual(render_without_braid().returncode, 0)
        braid.chmod(0o700)
        braid.write_bytes(original)
        self.assertNotEqual(render_without_braid().returncode, 0)
        braid.chmod(0o500)
        peer = braid.with_name('peer')
        os.link(braid, peer)
        self.assertNotEqual(render_without_braid().returncode, 0)
        peer.unlink()
        held = braid.with_name('held')
        braid.rename(held)
        braid.symlink_to(held)
        self.assertNotEqual(render_without_braid().returncode, 0)

    def test_hook_hardlink_and_external_target_rejected(self):
        source, target = self.runtime_fixture()
        os.link(source, target)
        self.assertNotEqual(self.publish(source, target).returncode, 0)
        self.assertNotEqual(self.validate().returncode, 0)
        outside = self.home.parent / (self.home.name + '-outside')
        self.assertNotEqual(self.publish(source, outside).returncode, 0)
        self.assertFalse(outside.exists())

    def validate(self, text=None):
        command = [*fixture_python_no_bytecode(self.repo), str(self.codex / 'scripts/validate-codex-config.py')]
        if text is not None:
            command.append('--config-stdin')
        return subprocess.run(command, input=text, env=self.env, capture_output=True,
                              text=True, timeout=30, check=False)

    def test_config_validator_rejects_a_symlinked_permission_module(self):
        with tempfile.TemporaryDirectory(dir=self.home.parent) as outside:
            sibling = Path(outside) / 'permission_policy.py'
            sibling.write_text("raise AssertionError('unadmitted policy module executed')\n")
            policy = self.codex / 'scripts/config_permission_policy.py'
            policy.unlink()
            policy.symlink_to(sibling)
            result = self.validate(self.generated['config'])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Config permission policy source must not be a symlink', result.stderr)
        self.assertNotIn('unadmitted policy module executed', result.stderr)

    def test_complete_snapshot_and_negative_policy(self):
        result = self.validate(self.generated['config'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for old, new in (('hooks = true', 'hooks = false'),
                         ('log_user_prompt = false', 'log_user_prompt = true')):
            self.assertIn(old, self.generated['config'])
            result = self.validate(self.generated['config'].replace(old, new))
            self.assertEqual(result.returncode, 65, result.stdout + result.stderr)

    def test_only_workspace_accepts_the_exact_agent_socket(self):
        socket = str(self.home / 'Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock')
        for name, path, status in (('workspace-net', socket, 0), ('readonly-net', socket, 65),
                                   ('workspace-net', socket + '.other', 65)):
            candidate = tomllib.loads(self.generated['config'])
            candidate['permissions'][name]['network']['unix_sockets'] = {path: 'allow'}
            result = self.validate(GEN.toml_document(candidate))
            self.assertEqual(result.returncode, status, result.stdout + result.stderr)

    def test_networked_profiles_deny_auth_fifo(self):
        fifo = str(self.home / '.codex/.env')
        for profile_name in ('workspace-net', 'readonly-net'):
            with self.subTest(profile=profile_name):
                profile = self.root['permissions'][profile_name]
                self.assertEqual(profile['filesystem'][fifo], 'deny')
                weakened = tomllib.loads(self.generated['config'])
                weakened['permissions'][profile_name]['filesystem'][fifo] = 'read'
                result = self.validate(GEN.toml_document(weakened))
                self.assertEqual(result.returncode, 65, result.stdout + result.stderr)
                self.assertIn(
                    f'permissions.{profile_name}.filesystem must deny access to {fifo}',
                    result.stdout,
                )

    def test_missing_schema_is_unavailable_not_pass(self):
        (self.codex / 'schemas/config.schema.json').unlink()
        result = self.validate(self.generated['config'])
        self.assertEqual(result.returncode, 69, result.stdout + result.stderr)

    def test_missing_profile_and_registry_never_pass(self):
        (self.codex / 'docs.config.toml').unlink()
        self.assertEqual(self.validate(self.generated['config']).returncode, 65)
        (self.codex / 'docs.config.toml').write_text(self.generated['docs'])
        registry = Path(self.root['marketplaces']['agent-skills-local']['source']) / 'marketplace.json'
        registry.unlink()
        self.assertNotEqual(self.validate(self.generated['config']).returncode, 0)

    def test_marketplace_content_is_bound_to_its_revision(self):
        source = Path(self.root['marketplaces']['drawio']['source'])
        (source / 'drawio/payload.py').write_text('print("replacement")\n')
        result = self.validate(self.generated['config'])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('content does not match last_revision', result.stdout + result.stderr)

    def test_marketplace_symlink_is_rejected_before_authorization(self):
        source = Path(self.root['marketplaces']['drawio']['source'])
        outside = self.home / 'replacement.py'
        outside.write_text('print("replacement")\n')
        (source / 'drawio/payload.py').symlink_to(outside)
        result = self.validate(self.generated['config'])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('marketplace tree contains a symlink', result.stdout + result.stderr)

    def test_marketplace_revision_cannot_bind_a_different_marketplace_name(self):
        source = Path(self.root['marketplaces']['drawio']['source'])
        manifest = source / 'marketplace.json'
        payload = json.loads(manifest.read_text())
        payload['name'] = 'replacement-marketplace'
        manifest.write_text(json.dumps(payload))
        data = tomllib.loads(self.generated['config'])
        data['marketplaces']['drawio']['last_revision'] = IDENTITY.marketplace_tree_revision(source)
        result = self.validate(GEN.toml_document(data))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('manifest name does not match its configured marketplace', result.stdout)

    def test_cache_directory_name_cannot_mint_plugin_authority(self):
        marker = self.codex / 'Plugins/cache/untrusted/evil/.codex-plugin'
        marker.mkdir(parents=True)
        data = tomllib.loads(self.generated['config'])
        data['plugins']['evil@untrusted'] = {'enabled': True}
        result = self.validate(GEN.toml_document(data))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("plugin 'evil@untrusted' is not in allowed plugin IDs", result.stdout)

    def test_disabled_computer_use_transport_rejects_enabled_or_executable_variants(self):
        profile_path = self.codex / 'oss-cloud.config.toml'
        original = tomllib.loads(profile_path.read_text())
        self.assertEqual(original['mcp_servers']['cua_repl'],
                         {'command': '/usr/bin/false', 'enabled': False, 'required': False})
        for field, value in (('enabled', True), ('required', True),
                             ('command', '/bin/sh'), ('args', ['-c', 'true'])):
            with self.subTest(field=field):
                data = tomllib.loads(self.generated['oss-cloud'])
                data['mcp_servers']['cua_repl'][field] = value
                profile_path.write_text(GEN.toml_document(data))
                result = self.validate(self.generated['config'])
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        profile_path.write_text(self.generated['oss-cloud'])

    def socket_runtime(self):
        agent = str(self.home / 'Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock')
        network = self.root['permissions']['workspace-net']['network']
        network['unix_sockets'] = {agent: 'allow'}
        self.generated['config'] = GEN.toml_document(self.root)
        (self.codex / 'config.toml').write_text(self.generated['config'])
        _source, target = self.runtime_fixture()
        runtime = target.parent / 'config.toml'
        return runtime, agent

    def repair(self, runtime):
        return subprocess.run([*fixture_python_no_bytecode(self.repo), str(self.codex / 'scripts/repair-runtime-config-drift.py'),
            '--config-path', str(runtime), '--repair', '--json'], env=self.env,
            capture_output=True, text=True, timeout=30, check=False)

    def test_runtime_repair_preserves_policy_and_state(self):
        runtime, agent = self.socket_runtime()
        runtime.write_text(runtime.read_text().replace('approval_policy = "on-request"',
                                                      'approval_policy = "never"', 1))
        result = self.repair(runtime)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(tomllib.loads(runtime.read_text())['approval_policy'], 'on-request')
        actual = tomllib.loads(runtime.read_text())['permissions']['workspace-net']['network']
        self.assertEqual(actual['unix_sockets'], {agent: 'allow'})
        self.assertEqual((runtime.parent / 'auth.json').read_bytes(), b'caller-owned synthetic sentinel')

    def test_reject_changed_socket_grants(self):
        runtime, agent = self.socket_runtime()
        network = self.root['permissions']['workspace-net']['network']
        for changed in ({}, {agent: 'allow', agent + '.other': 'allow'}):
            network['unix_sockets'] = changed
            original = GEN.toml_document(self.root)
            runtime.write_text(original)
            blocked = self.repair(runtime)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn('unix_sockets.requires_review', blocked.stdout + blocked.stderr)
            self.assertEqual(runtime.read_text(), original)

    def test_canonical_source_lost_during_drift_check(self):
        runtime, _ = self.socket_runtime()
        original = runtime.read_bytes()
        for replacement in ('missing', 'ff', '5b'):
            with self.subTest(replacement=replacement):
                (self.codex / 'config.toml').write_bytes(original)
                result = self.check_after_policy_loss(runtime, replacement)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report['status'], 'blocked')
                self.assertEqual(report['reason'], 'canonical_source_unavailable')
                self.assertIn('config.toml', report['error'])
                self.assertEqual(runtime.read_bytes(), original)

    POLICY_LOSS_SCRIPT = """import os, runpy, sys
sys.path.insert(0, os.path.dirname(sys.argv[1]))
module = runpy.run_path(sys.argv[1])
request = module['_cli'].RepairRequest
read = request.read_policy
def lose_policy(self):
    read(self)
    path = module['CONFIG_PATH']
    if sys.argv[2] == 'missing':
        path.unlink()
    else:
        path.write_bytes(bytes.fromhex(sys.argv[2]))
request.read_policy = lose_policy
sys.exit(module['main'](sys.argv[3:]))
"""

    def check_after_policy_loss(self, runtime, replacement):
        script = self.codex / 'scripts/repair-runtime-config-drift.py'
        args = [*fixture_python_no_bytecode(self.repo), '-c', self.POLICY_LOSS_SCRIPT,
                str(script), replacement, '--config-path', str(runtime)]
        return subprocess.run([*args, '--check', '--json'], env=self.env, capture_output=True, text=True, timeout=30)

    def test_reject_malformed_canonical_socket_policy(self):
        runtime, _ = self.socket_runtime()
        original = runtime.read_text()
        for depth, key in enumerate(('permissions', 'workspace-net', 'network')):
            with self.subTest(key=key):
                canonical = tomllib.loads(self.generated['config'])
                parent = canonical
                for name in ('permissions', 'workspace-net')[:depth]:
                    parent = parent[name]
                parent[key] = False
                (self.codex / 'config.toml').write_text(GEN.toml_document(canonical))
                self.assert_malformed_policy_blocked(runtime, original, key)

    def assert_malformed_policy_blocked(self, runtime, original, key):
        blocked = self.repair(runtime)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertNotIn('Traceback', blocked.stderr)
        self.assertEqual(runtime.read_text(), original)
        report = json.loads(blocked.stdout)
        self.assertEqual(report['reason'], 'canonical_source_unavailable')
        self.assertIn('permissions.', report['error'])
        if key == 'network':
            self.assertIn('network.unix_sockets.requires_review', report['error'])

    def test_generated_project_paths_exist_in_disposable_home(self):
        for value in self.root['projects']:
            with self.subTest(project=value):
                project = Path(value)
                self.assertTrue(project.is_relative_to(self.home))
                self.assertTrue(project.is_dir())

    def test_live_home_without_explicit_scope_rejected(self):
        env = dict(self.env)
        env.pop('DOTS_TEST_HOME')
        result = subprocess.run([*fixture_python_no_bytecode(self.repo), str(self.codex / 'scripts/validate-codex-config.py')],
                                env=env, capture_output=True, text=True, timeout=10, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('disposable', result.stderr)

    def test_account_home_descendant_is_not_disposable(self):
        spec = importlib.util.spec_from_file_location('scope_test', ROOT / 'codex/scripts/migration_scope.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Both directories are owned test fixtures; simulate the account-home
        # boundary without creating or reading anything in the caller's home.
        with (mock.patch.dict(os.environ, {'HOME': str(self.home), 'DOTS_TEST_HOME': str(self.home),
                                          'TMPDIR': str(self.home.parent)}, clear=True),
              mock.patch.object(module.pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=str(self.home.parent))),
              self.assertRaises(RuntimeError)):
            module.require_disposable_scope()

    def test_without_braid_rejects_outside_source(self):
        source, _ = self.runtime_fixture()
        with tempfile.TemporaryDirectory(dir=Path('/tmp').resolve()) as other:
            external = Path(other) / 'hooks.json'
            external.write_bytes(source.read_bytes())
            result = subprocess.run([*fixture_python_no_bytecode(self.repo), str(self.codex / 'scripts/project-codex-hooks.py'),
                                    '--source', str(external), '--without-braid'], env=self.env,
                                   capture_output=True, text=True, timeout=10, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('PreToolUse', result.stdout)


if __name__ == '__main__':
    unittest.main()
