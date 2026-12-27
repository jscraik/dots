"""Full-bundle generation rejects malformed bindings without touching runtime."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('policy_generator', ROOT / 'scripts/generate-codex-policy.py')
GEN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GEN)


class DesktopLayerTests(unittest.TestCase):
    def test_only_one_versioned_user_layer_can_supply_the_write_version(self):
        path = ROOT / 'scripts/desktop-account-settings.py'
        spec = importlib.util.spec_from_file_location('desktop_settings', path)
        writer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(writer)
        user = {'name': {'type': 'user'}, 'version': 'current'}
        other = {'name': {'type': 'project'}, 'version': 'other'}
        self.assertEqual(writer.user_version({'layers': [other, user]}), 'current')
        for layers in (None, [None], [other], [user, user], [dict(user, version='')]):
            with self.subTest(layers=layers), self.assertRaises(ValueError):
                writer.user_version({'layers': layers})


class PolicyGenerationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve() / 'bindings.json'
        self.bindings = GEN.read_json(ROOT / 'tests/fixtures/policy-bindings.json')

    def render(self):
        self.path.write_text(json.dumps(self.bindings))
        return GEN.render(self.path)

    def test_all_profiles_preserve_policy_and_isolation(self):
        result = self.render()
        provenance = GEN.read_json(ROOT / 'codex/templates/policy-provenance.json')
        self.assertEqual(set(provenance['local_string_bindings']), set(self.bindings))
        self.assertEqual(set(result), set(GEN.NAMES))
        root = tomllib.loads(result['config'])
        self.assertEqual(root['approval_policy'], 'on-request')
        self.assertEqual(root['approvals_reviewer'], 'auto_review')
        self.assertTrue(root['features']['hooks'])
        self.assertEqual(root['model'], 'gpt-6.3-astra')
        self.assertEqual(root['model_reasoning_effort'], 'medium')
        desktop = root['desktop']
        self.assertIs(desktop['git-create-pull-request-as-draft'], True)
        self.assertIs(desktop['git-pr-watch-auto-merge'], False)
        self.assertEqual(desktop['git-branch-prefix'], 'codex/')
        shared = tomllib.loads((ROOT / 'codex/config.toml').read_text())['desktop']
        for key in ('git-commit-instructions', 'git-pr-instructions', 'git-pr-watch-instructions'):
            self.assertEqual(desktop[key], shared[key])
        self.assertNotIn('hooks', root)
        for name in GEN.NAMES:
            if name.startswith('oss-'):
                profile = tomllib.loads(result[name])
                self.assertEqual(profile['default_permissions'], 'readonly-net')
                self.assertEqual(profile['approval_policy'], 'on-request')
                self.assertFalse(profile['features']['apps'])

    def test_missing_extra_and_non_string_bindings_rejected(self):
        original = dict(self.bindings)
        self.bindings.pop(next(iter(self.bindings)))
        with self.assertRaises(KeyError):
            self.render()
        self.bindings = dict(original, unexpected='extra')
        with self.assertRaises(ValueError):
            self.render()
        self.bindings = original
        self.bindings[next(iter(original))] = {'approval_policy': 'never'}
        with self.assertRaises(ValueError):
            self.render()

    def test_portable_permissions_require_the_target_account(self):
        slots = GEN.read_json(ROOT / 'codex/templates/policy-provenance.json')['permission_path_slots']
        for path, token in slots.items():
            self.bindings[token.removeprefix('@local:')] = str(self.path.parent / path[2:])
        self.path.write_text(json.dumps(self.bindings))
        shared_path = ROOT / 'codex/config.toml'
        source = shared_path.read_bytes()
        rendered = GEN.render(self.path, target_home=self.path.parent)['config']
        effective = tomllib.loads(rendered)
        packaged = self.path.parent / 'payload/codex/templates/desktop-source.toml'
        packaged.parent.mkdir(parents=True)
        packaged.write_bytes(source)
        generated = GEN.render(self.path, public_path=packaged, target_home=self.path.parent)
        environment = tomllib.loads(generated['config'])['shell_environment_policy']
        self.assertEqual(environment['set']['CODEX_POLICY_SOURCE'], str(packaged.parent.parent))
        self.assertIn('CODEX_POLICY_SOURCE', environment['include_only'])
        edits, native = GEN.account_edits(source, rendered, self.path.parent, slots)
        writes = {row['keyPath']: row['value'] for row in edits}
        self.assertEqual(tomllib.loads(source.decode()) | writes, native)
        self.assertNotIn('features', writes)
        absolute_edits, absolute = GEN.account_edits(source, rendered, self.path.parent, slots,
                                                   absolute_paths=True)
        self.assertEqual(absolute, effective)
        self.assertIn('permissions', {row['keyPath'] for row in absolute_edits})
        for name in ('workspace-net', 'readonly-net'):
            shared = tomllib.loads(source.decode())['permissions'][name]['filesystem']
            self.assertEqual(effective['permissions'][name]['filesystem'][str(self.path.parent / '.codex/.env')],
                             shared['~/.codex/.env'])
        with self.assertRaisesRegex(ValueError, 'account-relative permission path'):
            GEN.render(self.path, target_home=self.path.parent / 'another-account')
        self.assertEqual(shared_path.read_bytes(), source)
        for enabled in (False, True):
            for existing in ({"unix_sockets": {"/other": "allow"}}, {"dangerously_allow_all_unix_sockets": True}):
                bundle = {"config": {"permissions": {"workspace-net": {"network": existing}}}}
                with self.assertRaisesRegex(ValueError, "existing socket policy"):
                    GEN.configure_ssh_agent(bundle, enabled, self.path.parent)
        self.bindings["workspace_onepassword_ssh"] = True
        self.path.write_text(json.dumps(self.bindings))
        opted = GEN.render(self.path, target_home=self.path.parent)
        self.assertEqual(GEN.render(self.path), opted)
        agent = self.path.parent / "Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock"
        effective["permissions"]["workspace-net"]["network"]["unix_sockets"] = {str(agent): "allow"}
        self.assertEqual(tomllib.loads(opted["config"]), effective)

    def test_additional_trust_is_explicit_and_leaves_other_policy_unchanged(self):
        before = self.render()
        self.bindings['additional_trusted_projects'] = []
        self.assertEqual(self.render(), before)
        self.bindings['additional_trusted_projects'] = ['/synthetic/new-workspace']
        after = self.render()
        parsed = tomllib.loads(after['config'])
        self.assertEqual(parsed['projects'].pop('/synthetic/new-workspace'), {'trust_level': 'trusted'})
        self.assertEqual(parsed, tomllib.loads(before['config']))
        self.assertEqual({k: v for k, v in after.items() if k != 'config'},
                         {k: v for k, v in before.items() if k != 'config'})

    def test_private_template_cannot_override_a_shared_leaf(self):
        with self.assertRaisesRegex(ValueError, 'collides'):
            GEN.config_template({'features': {'hooks': True}}, {'features': {'hooks': False}}, {})

    def test_reject_ambiguous_or_unreferenced_account_paths(self):
        cases = [
            ({'~/../other': '@local:value_0004'}, 'Invalid account-relative'),
            ({'~/one': '@local:value_0004', '~/two': '@local:value_0004'}, 'Duplicate account-relative'),
            ({'~/unused': '@local:value_0004'}, 'no shared permission path'),
        ]
        for slots, reason in cases:
            with self.subTest(slots=slots), self.assertRaisesRegex(ValueError, reason):
                GEN.config_template({}, {}, slots)

    def test_additional_trust_rejects_ambiguous_or_policy_shaped_inputs(self):
        existing = next(iter(tomllib.loads(self.render()['config'])['projects']))
        for value in ('/synthetic/new', {'/synthetic/new': {'trust_level': 'trusted'}},
                      [None], ['relative'], ['/'], ['//'], ['///'], ['/.'],
                      ['/synthetic/../private'], ['/synthetic//new'], ['/synthetic/new/'],
                      ['//synthetic/new'], ['/' + existing],
                      ['/synthetic/new', '/synthetic/new'], [existing], [existing + '/.']):
            self.bindings['additional_trusted_projects'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.render()

    def test_omission_removes_only_selected_trust_entries(self):
        baseline = self.render()
        self.bindings['omitted_trusted_project_bindings'] = []
        self.assertEqual(self.render(), baseline)
        slot = 'value_0046'
        path = self.bindings.pop(slot)
        self.bindings['omitted_trusted_project_bindings'] = [slot]
        rendered = self.render()
        expected = tomllib.loads(baseline['config'])
        del expected['projects'][path]
        self.assertEqual(tomllib.loads(rendered.pop('config')), expected)
        baseline.pop('config')
        self.assertEqual(rendered, baseline)

    def test_omission_does_not_remove_a_shared_desktop_binding(self):
        baseline = tomllib.loads(self.render()['config'])
        slot = 'value_0045'
        path = self.bindings[slot]
        self.bindings['omitted_trusted_project_bindings'] = [slot]
        parsed = tomllib.loads(self.render()['config'])
        self.assertNotIn(path, parsed['projects'])
        self.assertEqual(parsed['desktop'], baseline['desktop'])
        self.bindings.pop(slot)
        with self.assertRaises(KeyError):
            self.render()

    def test_omission_rejects_nonproject_and_conflicting_bindings(self):
        for invalid in ('value_0046', [None], ['@local:value_0046'], ['value_0046', 'value_0046'],
                        ['value_0006'], ['value_9999'], ['value_0046']):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.bindings['omitted_trusted_project_bindings'] = invalid
                self.render()

    def test_target_can_leave_desktop_device_preferences_to_local_defaults(self):
        baseline = self.render()
        self.bindings['omitted_desktop_device_preferences'] = []
        self.assertEqual(self.render(), baseline)
        expected = tomllib.loads(baseline.pop('config'))
        for key_slot, value_slot in (('value_0130', 'value_0131'), ('value_0132', 'value_0133')):
            expected['desktop'].pop(self.bindings.pop(key_slot))
            self.bindings.pop(value_slot)
        self.bindings['omitted_desktop_device_preferences'] = ['avatar', 'microphone']
        rendered = self.render()
        self.assertEqual(tomllib.loads(rendered.pop('config')), expected)
        self.assertEqual(rendered, baseline)

    def test_device_defaults_reject_other_preferences_and_conflicting_bindings(self):
        for value in ('microphone', ['dictationDictionary'], [None], ['avatar', 'avatar'], ['avatar']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.bindings['omitted_desktop_device_preferences'] = value
                self.render()

    def test_drawio_registration_keeps_its_local_source_as_data(self):
        root = tomllib.loads(self.render()['config'])
        self.assertEqual(root['plugins']['drawio@drawio'], {'enabled': True})
        self.assertEqual(root['marketplaces']['drawio']['source_type'], 'local')
        self.assertTrue(root['marketplaces']['drawio']['source'].startswith('/synthetic/'))
        self.assertRegex(root['marketplaces']['drawio']['last_revision'], r'^sha256:[0-9a-f]{64}$')
        self.assertEqual(root['approval_policy'], 'on-request')
        self.assertEqual(root['approvals_reviewer'], 'auto_review')

    def test_render_uses_current_multi_agent_config_without_retired_flags(self):
        configs = {name: tomllib.loads(text) for name, text in self.render().items()}
        for name, config in configs.items():
            with self.subTest(name=name):
                self.assertFalse({'multi_agent', 'personality', 'realtime_conversation'} & config.get('features', {}).keys())
                self.assertNotIn('personality', config)
        self.assertEqual(configs['config']['features']['multi_agent_v2'], {
            'enabled': True, 'hide_spawn_agent_metadata': True,
        })

    def test_quotes_cannot_inject_policy(self):
        self.bindings = {key: value + '\"\n[attack]\nallow=true' for key, value in self.bindings.items()}
        result = self.render()
        self.assertNotIn('attack', tomllib.loads(result['config']))

    def test_duplicate_input_keys_rejected(self):
        self.path.write_text('{"a":"one","a":"two"}')
        with self.assertRaises(ValueError):
            GEN.render(self.path)

    def test_table_key_collisions_rejected(self):
        with self.assertRaises(ValueError):
            GEN.substitute({'@local:a': True, '@local:b': False}, {'a': 'same', 'b': 'same'}, set())

    def test_persisted_hook_trust_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'persisted hook trust'):
            GEN.reject_persisted_hook_trust({
                'hooks': {'state': {'synthetic': {'trusted_hash': 'sha256:' + '0' * 64}}}
            })
        self.bindings.update({
            'value_0082': '/synthetic/hooks.json:pre_tool_use:0:0',
            'value_0083': 'sha256:' + '0' * 64,
        })
        with self.assertRaises(ValueError):
            self.render()

    def test_cli_rejects_missing_binding_without_exposing_input(self):
        self.bindings.pop(next(iter(self.bindings)))
        self.path.write_text(json.dumps(self.bindings))
        before = self.path.read_bytes()
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/generate-codex-policy.py'),
                                 '--bindings', str(self.path)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertEqual(result.stderr, 'Policy generation refused; inspect inputs locally.\n')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_cli_no_values_or_runtime_writes(self):
        self.render()
        before = self.path.read_bytes()
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/generate-codex-policy.py'),
                                 '--bindings', str(self.path)], capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('8 policies', result.stdout)
        self.assertNotIn('/synthetic/', result.stdout + result.stderr)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == '__main__':
    unittest.main()
