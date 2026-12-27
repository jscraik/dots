"""Rehearse the real installation entrypoint without live or provider state."""
import hashlib
import importlib.util
import io
import json
import os
import pwd
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from coverage_fixture import fixture_installer
from policy_fixture import PolicyFixture
from test_governance_port import ROOT, GEN, IDENTITY


def write_registrations(db, settings):
    db.execute('CREATE TABLE settings(scope TEXT,key TEXT,value TEXT)')
    db.executemany("INSERT INTO settings VALUES ('global', ?, ?)",
                   [(key, json.dumps(value)) for key, value in settings.items()])
    db.commit()


class DesktopProposalPublicationTests(unittest.TestCase):
    """Publication component checks do not need an installed toolchain."""

    def test_runner_machine_policy_requires_matching_digest(self):
        machine = self.installer.SCOPE._load_sibling('installation_machine')
        base = dict(schema_version=1, desktop=[], upstream={}, predecessor={})
        reviewed = base | {'project_review': {'runner_successor': 'a' * 64}}
        machine.validate_policy(base)
        for policy in (base, reviewed):
            machine.validate_policy(policy | {'runner_policy': 'a' * 64})
            for bad in (None, True, {}, [], 1, '', 'a' * 63, 'A' * 64, 'x' * 64, 'a' * 64 + '\n'):
                with self.assertRaisesRegex(ValueError, 'runner approval'):
                    machine.validate_policy(policy | {'runner_policy': bad})
        for bad in (reviewed, reviewed | {'runner_policy': 'b' * 64}):
            with self.assertRaisesRegex(ValueError, 'runner approval'):
                machine.validate_policy(bad)

    def test_studio_shared_reconciliation_uses_only_selected_defaults(self):
        installer = self.installer
        compat = installer.module('studio_shared_fixture', ROOT / 'codex/scripts/desktop_compatibility.py')
        expected = {'review_model': 'review-default', 'project_doc_fallback_filenames': ['OLD.md']}
        signed = {'review_model': 'review-default', 'project_doc_fallback_filenames': ['NEW.md']}
        live = signed | {'review_model': 'session-model', 'model': 'session-model'}
        installer.reconcile_studio_shared(expected, live, signed, compat)
        self.assertEqual(live, expected | {'model': 'session-model'})
        self.check_local_prompt(installer, expected, signed, compat)
        self.check_policy_source(installer)
        self.check_non_studio_policy_source_update(installer)
        with self.assertRaisesRegex(ValueError, 'review model'):
            installer.reconcile_studio_shared(expected, live | {'review_model': 'unapproved'}, signed, compat)
        with self.assertRaisesRegex(ValueError, 'project fallback'):
            installer.reconcile_studio_shared(
                expected, live | {'project_doc_fallback_filenames': ['UNREVIEWED.md']}, signed, compat)

    def check_policy_source(self, installer):
        key = 'CODEX_POLICY_SOURCE'
        shell = 'shell_environment_policy'
        prior = {shell: {'include_only': ['HOME'], 'set': {}}}
        signed = {shell: {'include_only': ['HOME', key]}}
        for value in ('/wrong', str(self.root / 'codex')):
            new = {shell: {'include_only': ['HOME', key], 'set': {key: value}}}
            normalize = installer._review.normalize_source_addition
            if value == '/wrong':
                with self.assertRaises(ValueError):
                    normalize(prior, new, signed, self.root)
            else:
                normalize(prior, new, signed, self.root)
                self.assertEqual(new, prior)

    def check_local_prompt(self, installer, expected, signed, compat):
        previous = expected | {'desktop': {'git-pr-instructions': 'local'}}
        shared = signed | {'desktop': {'git-pr-instructions': 'shared'}}
        rendered = signed | {'desktop': dict(previous['desktop'])}
        with mock.patch.object(installer, 'studio_shared_defaults', return_value=shared):
            installer._review.normalize_shared_policy(previous, rendered, self.root, compat)
        self.assertEqual(rendered, previous)

    def check_non_studio_policy_source_update(self, installer):
        key = 'CODEX_POLICY_SOURCE'
        state, payload = self.root / 'previous', self.root / 'candidate'
        previous = state / 'payload/codex/config.toml'
        previous.parent.mkdir(parents=True)
        before = 'model = "reviewed"\n[shell_environment_policy]\ninclude_only = ["HOME"]\n[shell_environment_policy.set]\nHOME = "/fixture"\n'
        previous.write_text(before)
        approved = before.replace('["HOME"]', f'["HOME", "{key}"]') + f'{key} = "{payload / "codex"}"\n'
        signed = {'shell_environment_policy': {'include_only': ['HOME', key]}}
        with mock.patch.object(installer, 'studio_shared_defaults', return_value=signed):
            installer.verify_instruction_policy({'config': approved}, state, payload)
            for rejected in (approved.replace(str(payload), '/wrong'),
                             approved.replace(f'"HOME", "{key}"', f'"{key}", "HOME"'),
                             approved.replace('model = "reviewed"', 'model = "other"')):
                with self.assertRaises(ValueError):
                    installer.verify_instruction_policy({'config': rejected}, state, payload)

    def test_studio_projection_rejects_unsigned_catalog_changes(self):
        manifest = '.agents/plugins/marketplace.json'
        executable = 'plugins/visualize/bin/run.sh'
        visualize = 'plugins/visualize/.codex-plugin/plugin.json'
        signed, cache = (self.root / name for name in ('signed', 'cache'))
        keep, omit = {'name': 'visualize'}, {'name': 'deep-research'}
        for root, plugins in ((signed, [keep, omit]), (cache, [keep])):
            for name in (manifest, executable, visualize):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / manifest).write_text(json.dumps({'plugins': plugins}))
            (root / executable).write_text('echo fixture\n')
            (root / visualize).write_text(json.dumps({'name': 'visualize'} |
                ({'bundledContentVariant': 'live-disabled'} if root == cache else {})))
        (signed / 'plugins/deep-research').mkdir()
        (signed / 'plugins/deep-research/README.md').write_text('fixture')
        self.installer.verify_bundled_projection(signed, cache)
        (cache / manifest).write_text(json.dumps({'plugins': []}))
        with self.assertRaisesRegex(ValueError, 'omits an unreviewed'):
            self.installer.verify_bundled_projection(signed, cache)
        (cache / manifest).write_text(json.dumps({'plugins': [keep]}))
        for entry in ('empty-directory', 'codex/.deployment.json'):
            with self.subTest(entry=entry):
                extra = cache / entry
                extra.parent.mkdir(parents=True, exist_ok=True)
                if extra.suffix:
                    extra.write_text('{}')
                else:
                    extra.mkdir()
                with self.assertRaisesRegex(ValueError, 'files or modes'):
                    self.installer.verify_bundled_projection(signed, cache)
                shutil.rmtree(cache / entry.split('/')[0])
        (cache / executable).write_text('echo unsigned change\n')
        with self.assertRaisesRegex(ValueError, 'files or modes'):
            self.installer.verify_bundled_projection(signed, cache)
        (cache / manifest).write_text(json.dumps({'plugins': [keep, {'name': 'unreviewed'}]}))
        with self.assertRaisesRegex(ValueError, 'plugin declarations'):
            self.installer.verify_bundled_projection(signed, cache)

    def test_studio_project_spelling_keeps_existing_helper_admission(self):
        physical = self.root
        old, alias = str(self.root / 'Studio'), str(self.root / 'studio')
        independent = str(self.root / 'separate')
        projects = {old: {'trust_level': 'trusted'}}
        review = {'studio': {'reconcile_shared_defaults': True}, 'additional_projects': [alias, independent]}
        with mock.patch.object(self.installer.SCOPE, 'physical', return_value=physical):
            self.assertEqual(self.installer.newly_admitted_projects(review, projects), [independent])
            projects[old]['trust_level'] = 'untrusted'
            self.assertEqual(self.installer.newly_admitted_projects(review, projects), [alias, independent])

    def test_native_staged_config_requires_semantic_agreement(self):
        portable = self.root / self.installer.PACKAGED_PUBLIC_CONFIG
        portable.parent.mkdir(parents=True)
        portable.touch()
        staged = self.root / 'prepared-desktop-config.toml'
        staged.write_text('# Written by Desktop\n[features]\nhooks = true\n')
        reviewed = '[features]\nhooks=true\n'
        with (mock.patch.object(self.installer, 'ROOT', self.root),
              mock.patch.object(self.installer.SCOPE, 'context', return_value={'mode': 'machine'})):
            self.assertEqual(self.installer.prepared_desktop_text(self.root, reviewed), staged.read_text())
            with self.assertRaisesRegex(ValueError, 'disagrees with reviewed policy'):
                self.installer.prepared_desktop_text(self.root, reviewed.replace('true', 'false'))

    def test_native_staging_uses_only_reviewed_preference_changes(self):
        installer = self.installer
        compat = installer.module('fixture_desktop_staging', ROOT / 'codex/scripts/desktop_compatibility.py')
        public = b'model_verbosity="medium"\nmodel_reasoning_summary="auto"\n[desktop]\ngit-pr-instructions="shared"\nother="protected"\n'
        merged = 'model_reasoning_summary="none"\n[desktop]\ngit-pr-instructions="reviewed"\nother="changed"\n'
        review = {'changes': [{'path': ['desktop', 'git-pr-instructions']}]}
        with (mock.patch.object(installer, 'effective_previous_review', return_value=review),
              mock.patch.object(installer, 'policy_transition', return_value=None)):
            expected = installer.allowed_staging_policy(public, merged, compat)
        self.assertNotIn('model_verbosity', expected)
        self.assertEqual(expected['model_reasoning_summary'], 'none')
        self.assertEqual(expected['desktop'], {'git-pr-instructions': 'reviewed', 'other': 'protected'})
        with self.assertRaisesRegex(ValueError, 'changes a shared setting'):
            GEN.account_edits(public, merged, self.root, {}, reviewed_public=expected)

    def test_machine_prepare_prints_local_approval_notice_and_keeps_json(self):
        for mode in ('machine', 'rehearsal'):
            argv = ['install-codex.py', 'prepare', '--state-dir', str(self.root), '--mode', mode]
            with (self.subTest(mode=mode), mock.patch.object(sys, 'argv', argv),
                  mock.patch.object(self.installer, 'dispatch', return_value={'status': 'prepared'}),
                  mock.patch.object(sys, 'stdout', new_callable=io.StringIO) as output,
                  mock.patch.object(sys, 'stderr', new_callable=io.StringIO) as notice):
                self.assertEqual(self.installer.main(), 0)
                self.assertEqual(json.loads(output.getvalue()), {'status': 'prepared'})
                self.assertEqual('complete any local approvals' in notice.getvalue(), mode == 'machine')

    def test_installation_api_exposes_only_declared_capabilities(self):
        api = self.installer.InstallationAPI()
        self.assertIs(api.ROOT, self.installer.ROOT)
        with mock.patch.object(self.installer, 'ROOT', self.root):
            self.assertIs(api.ROOT, self.root)
        for name in ('os', 'subprocess', 'component', '_storage', 'INSTALLATION_EXPORTS', 'unknown'):
            with self.subTest(name=name), self.assertRaises(AttributeError):
                getattr(api, name)

    def test_reviewed_aikido_migration_replaces_only_the_command(self):
        home = self.root
        command = str(home / 'dev/configs/codex/scripts/aikido-mcp.sh')
        registration = {'command': command, 'args': [], 'enabled': True, 'required': False}
        template = {'mcp_servers': {'aikido': registration, 'other': {'command': '/other'}}, 'projects': {}}
        upstream = {key: hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
                    for key, value in template.items()}
        policy = {'upstream': upstream, 'desktop': [], 'body_repair_project': {'path': '/fixture'}}
        launcher = home / 'next/payload/codex/scripts/aikido-mcp.sh'
        rendered, next_policy = self.installer.selected_machine_policy(
            '', template, None, (policy, template), template, aikido_launcher=launcher)
        actual = tomllib.loads(rendered)
        self.assertEqual(actual['mcp_servers']['aikido'], registration | {'command': str(launcher)})
        self.assertEqual(actual['mcp_servers']['other'], template['mcp_servers']['other'])
        self.assertEqual(next_policy['body_repair_project'], policy['body_repair_project'])

    def test_aikido_review_rejects_combined_grants_or_other_launcher(self):
        previous, candidate = 'a' * 64, 'b' * 64
        command = str(self.root / 'Dev/configs/codex/scripts/aikido-mcp.sh')
        plan = {'hook_toolchain': {'payload_sha256': previous}}
        proof = {'additional_projects': [], 'reviewed_source_tree': 'c' * 40, 'aikido_launcher': {
            'legacy_command': command, 'previous_toolchain_sha256': previous, 'toolchain_sha256': candidate}}
        observed = {'mcp_servers': {'aikido': {'command': command, 'args': []}}}
        validate = self.installer.validate_aikido_migration
        validate(self.root, proof, plan, observed)
        for extra in (
            {'additional_projects': ['/private/project']},
            {'hook_event_directory': '/private/project'},
            {'hosted_readiness_project': {'path': '/private/project', 'repository': 'example/project'}},
        ):
            with self.assertRaisesRegex(ValueError, 'isolated reviewed launcher migration'):
                validate(self.root, proof | extra, plan, observed)
        with self.assertRaisesRegex(ValueError, 'exact installed legacy command'):
            validate(self.root, proof, plan, {'mcp_servers': {'aikido': {'command': '/bin/sh'}}})
        with self.assertRaisesRegex(ValueError, 'predecessor toolchain changed'):
            validate(self.root, proof, {'hook_toolchain': {'payload_sha256': candidate}}, observed)

    def test_aikido_migration_render_rejects_other_policy_changes(self):
        previous = self.root / 'previous/payload/codex'
        previous.mkdir(parents=True)
        payload = self.root / 'next/payload'
        launcher = payload / 'codex/scripts/aikido-mcp.sh'
        prefix = '[mcp_servers.aikido]\nargs = []\nrequired = false\ncommand = '
        (previous / 'config.toml').write_text(prefix + '"/legacy/aikido-mcp.sh"\n')
        approved = prefix + json.dumps(str(launcher)) + '\n'
        verify = self.installer.verify_instruction_policy
        verify({'config': approved}, previous.parent.parent, payload, aikido_launcher=launcher)
        for rejected in (approved.replace('required = false', 'required = true'),
                         approved.replace(str(launcher), '/bin/sh')):
            with self.assertRaisesRegex(ValueError, 'Rendered policy changed beyond reviewed settings'):
                verify({'config': rejected}, previous.parent.parent, payload, aikido_launcher=launcher)

    def test_aikido_apply_rechecks_old_toolchain_before_runtime_recovery(self):
        installer = self.installer
        machine = self.root / installer.MACHINE_POLICY
        machine.parent.mkdir()
        migration = {'toolchain_sha256': 'a' * 64, 'previous_toolchain_sha256': 'b' * 64}
        machine.write_text(json.dumps({'project_review': {'aikido_launcher': migration}}))
        toolchain = {'payload_sha256': 'a' * 64}
        plan = {'home': str(self.root), 'hook_toolchain': toolchain}
        with (mock.patch.object(installer, 'ROOT', self.root),
              mock.patch.object(installer, 'load_plan', return_value=plan),
              mock.patch.object(installer, 'verify_hook_toolchain'),
              mock.patch.object(installer, 'installation_lock'),
              mock.patch.object(installer, 'recover_rename_permissions') as recover,
              mock.patch.object(installer, 'verify_aikido_toolchain', side_effect=ValueError('old payload changed')) as verify):
            with self.assertRaisesRegex(ValueError, 'old payload changed'):
                installer.apply(self.root / 'next', 'c' * 64)
        verify.assert_called_once_with(migration, toolchain)
        recover.assert_not_called()

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=Path('/tmp').resolve())
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        spec = importlib.util.spec_from_file_location('proposal_publication', ROOT / 'codex/scripts/install-codex.py')
        self.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.installer)

    def registration_fixture(self):
        commands = self.installer._commands
        runtime = self.root / '.codex'
        runtime.mkdir()
        output = self.root / 'Documents/Codex/2026-12-14/example/outputs'
        output.mkdir(parents=True)
        (output.parent.parent / 'other/outputs').mkdir(parents=True)
        baseline = 'model = "fixture"\n'
        observed = baseline + f'[projects."{output.parent}"]\ntrust_level = "trusted"\n'
        settings = {commands.PROJECTLESS: ['fresh'], commands.ASSIGNED: {},
                    commands.OUTPUTS: {'fresh': str(output)}}
        return runtime, baseline, observed, settings

    def check_registration_database(self, runtime, baseline, observed, settings):
        count = self.installer._commands.temporary_count
        database = runtime / '.codex-global-state.sqlite'
        with closing(sqlite3.connect(database)) as db:
            write_registrations(db, settings)
            (runtime / '.codex-global-state.json').write_text('{}')
            self.assertEqual(count(runtime, baseline, observed), 1)
            db.execute("INSERT INTO settings VALUES ('global', ?, '{}')", (self.installer._commands.OUTPUTS,))
            db.commit()
            with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                count(runtime, baseline, observed)

    def test_desktop_receipt_registration_sources(self):
        runtime, baseline, observed, settings = self.registration_fixture()
        (runtime / '.codex-global-state.json').write_text(json.dumps(settings))
        count = self.installer._commands.temporary_count
        self.assertEqual(count(runtime, baseline, observed), 1)
        for change in (observed.replace('fixture', 'different'), observed + 'helper = true\n',
                       observed.replace('example', 'other'), observed.replace('trusted', 'untrusted')):
            with self.assertRaises(ValueError):
                count(runtime, baseline, change)
        database = runtime / '.codex-global-state.sqlite'
        database.write_bytes(b'invalid database')
        with self.assertRaisesRegex(ValueError, 'Cannot verify'):
            count(runtime, baseline, observed)
        database.unlink()
        self.check_registration_database(runtime, baseline, observed, settings)

    def test_desktop_receipt_rejects_assigned_or_ambiguous_outputs(self):
        commands = self.installer._commands
        data = {commands.PROJECTLESS: ['fresh'], commands.ASSIGNED: {'fresh': 'checkout'},
                commands.OUTPUTS: {'fresh': 'outputs'}}
        with mock.patch.object(commands, 'desktop_settings', return_value=data):
            self.assertEqual(commands.projectless_outputs(self.root), set())
            data[commands.ASSIGNED] = {}
            data[commands.OUTPUTS]['other'] = 'outputs'
            self.assertEqual(commands.projectless_outputs(self.root), set())
            del data[commands.PROJECTLESS]
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                commands.projectless_outputs(self.root)

    def test_desktop_receipt_validator_deadlines(self):
        admission = self.installer.module('admission', ROOT / 'codex/scripts/admit-policy-fixture.py')
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        shutil.copyfile(ROOT / 'codex/scripts/validate-codex-config.py',
                        repair.SCRIPT_DIR / 'validate-codex-config.py')
        for deployed, config, rules in ((None, 30, 15), (object(), 120, 120)):
            self.check_validator_deadlines(admission, repair, deployed, config, rules)

    def check_validator_deadlines(self, admission, repair, deployed, config, rules):
        with (mock.patch.object(admission, 'deployment_module', return_value=deployed),
              mock.patch.object(repair, 'deployment_module', return_value=deployed),
              mock.patch.object(subprocess, 'run') as run):
            run.return_value.returncode = 0
            admission.validate_canonical(ROOT)
            repair._validate_runtime_snapshot('model = "fixture"')
            self.assertEqual([call.kwargs['timeout'] for call in run.call_args_list],
                             [config, 15, rules, config])
            run.side_effect = subprocess.TimeoutExpired('validator', config)
            with self.assertRaises(repair.SnapshotValidationUnavailable):
                repair._validate_canonical_snapshot('model = "fixture"')
            with self.assertRaises(subprocess.TimeoutExpired):
                admission.validate_canonical(ROOT)

    def test_first_install_requires_unchanged_absence_for_recovery(self):
        plan = {'before': {'config.toml': {'kind': 'absent'}}}
        verify = self.installer.verify_config_recovery
        self.assertEqual(verify(self.root, plan, {}), ({'kind': 'absent'}, {'kind': 'absent'}))
        (self.root / 'config.toml').write_text('changed = true')
        with self.assertRaisesRegex(ValueError, 'no staged generation'):
            verify(self.root, plan, {})

    def test_repeated_apply_verifies_state_before_sync(self):
        installer = self.installer
        plan = {'home': str(self.root), 'before': {}, 'expected': {}}
        events = []
        with (mock.patch.multiple(installer, ROOT=self.root, load_plan=mock.Mock(return_value=plan),
              verify_hook_toolchain=mock.Mock(), installation_lock=mock.MagicMock(),
              recover_rename_permissions=mock.Mock(), recover_copied_publication=mock.Mock(),
              load_result=mock.Mock(return_value={'status': 'applied'}),
              check=lambda *_: events.append('check') or 'verified',
              sync_installation_directory=lambda *_: events.append('sync'))):
            self.assertEqual(installer.apply(self.root, 'digest'), 'verified')
        self.assertEqual(events, ['check', 'sync'])

    def apply_publication(self, publish):
        publication = self.installer._publication
        plan = {'before': {'config.toml': {'kind': 'absent'}}}
        with (mock.patch.object(publication, 'publication_inputs', return_value=(None, {}, None)),
              mock.patch.object(publication, 'publish_installation', side_effect=publish)):
            return publication.apply_prepared(self.root, self.root, plan, {}, 12)

    def test_publication_records_success_only_after_readback(self):
        receipt = self.root / 'result.json'
        observed = {'config.toml': {'kind': 'file'}}

        def publish(exchange, runtime, plan, fd, *inputs):
            self.assertEqual(fd, 12)
            self.assertEqual(json.loads(receipt.read_bytes()), {'status': 'applying', 'after': {}})
            return observed

        self.assertIsNone(self.apply_publication(publish))
        self.assertEqual(json.loads(receipt.read_bytes()), {'status': 'applied', 'after': observed})

    def test_publication_retains_staged_identity_on_failure(self):
        slot = self.root / 'recovery'

        def fail(exchange, *inputs):
            exchange.record_slot(slot, (3, 7))
            raise ValueError('fixture interruption')

        with self.assertRaisesRegex(ValueError, 'fixture interruption') as caught:
            self.apply_publication(fail)
        self.assertIn(str(slot), str(caught.exception))
        self.assertEqual(json.loads((self.root / 'result.json').read_bytes()), {
            'status': 'failed', 'after': {}, 'retained_generation_path': str(slot),
            'staged_config_identity': [3, 7]})

    def test_formatting_review_pin_retains_exact_legacy_inventory_only(self):
        installer = self.installer
        prior_files = [{'path': 'tests/test_legacy.py', 'mode': 0o644, 'sha256': 'a' * 64}]
        current_files = [prior_files[0] | {'sha256': 'b' * 64}]
        prior = {'root': str(installer.ROOT), 'files': prior_files}
        variants = (prior | {'root': str(self.root)}, prior | {'files': []},
                    prior | {'files': [prior_files[0] | {'mode': 0o755}]})
        with (mock.patch.object(installer, 'public_files', return_value=current_files),
              mock.patch.object(installer, 'FORMATTING_REVIEW_INVENTORY_DIGESTS',
                                {installer.SCOPE.identity(prior_files)}),
              mock.patch.object(installer, 'read_json', return_value=prior) as read,
              mock.patch.object(installer.SCOPE, 'read_regular', side_effect=OSError('payload reached')),
              mock.patch.object(installer, 'source_candidate',
                                side_effect=ValueError('Source revision must be an exact full commit ID'))):
            for case in variants:
                read.return_value = case
                with self.assertRaisesRegex(ValueError, 'Source candidate changed'):
                    installer.verified_public_payload(self.root, formatting_review=True)
            read.return_value = prior
            with self.assertRaisesRegex(ValueError, 'exact full commit ID'):
                installer.verified_public_payload(self.root)
            with self.assertRaisesRegex(OSError, 'payload reached'):
                installer.verified_public_payload(self.root, formatting_review=True)

    def test_first_adoption_keeps_consent_only_for_an_identical_hook_manifest(self):
        hook = self.root / 'hooks.json'
        manifest = b'{"hooks": {}}'
        hook.write_bytes(manifest)
        identity = f'{hook}:pre_tool_use:0:0'
        consent = {identity: {'trusted_hash': 'sha256:' + 'a' * 64, 'enabled': False}}
        observed = {'hooks': {'state': consent}}
        proof = {'hook_manifest_sha256': hashlib.sha256(manifest).hexdigest()}
        args = SimpleNamespace(mode='rehearsal')
        rows = self.installer.first_adoption_desktop(args, observed, '', self.root, manifest, proof)
        self.assertEqual(rows, [{'path': ['hooks', 'state'], 'before': {'present': False},
                                 'after': {'present': True, 'value': consent}}])
        with self.assertRaisesRegex(ValueError, 'identical reviewed hook manifest'):
            self.installer.first_adoption_desktop(args, observed, '', self.root, b'{}', proof)

    def test_first_adoption_preserves_only_the_disabled_desktop_cua_registration(self):
        args = SimpleNamespace(mode='rehearsal')
        proof = {'hook_manifest_sha256': None}
        disabled = {'command': '/Applications/ChatGPT.app/Contents/MacOS/ChatGPT',
                    'enabled': False}

        def adopt(launcher):
            observed = {'mcp_servers': {'cua_repl': launcher}}
            return self.installer.first_adoption_desktop(args, observed, '', self.root, b'', proof)

        self.assertEqual(adopt(disabled), [{
            'path': ['mcp_servers', 'cua_repl'],
            'before': {'present': False},
            'after': {'present': True, 'value': disabled},
        }])
        for change in ({'enabled': True}, {'enabled': 0}, {'command': '/bin/sh'}, {'args': []}):
            with (self.subTest(change=change),
                  self.assertRaisesRegex(ValueError, 'disabled Desktop cua_repl')):
                adopt(disabled | change)

    def test_first_adoption_rejects_nonnumeric_or_nonfinite_launcher_timeout(self):
        launcher = {'command': '/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node_repl',
                    'args': []}
        for timeout in (120, 0.5):
            with self.subTest(timeout=timeout):
                self.installer.validate_first_adoption_launcher(
                    launcher | {'startup_timeout_sec': timeout}, 'rehearsal', self.root)
        for timeout in ('120', True, float('inf'), float('nan')):
            with self.subTest(timeout=timeout), self.assertRaisesRegex(ValueError, 'finite number'):
                self.installer.validate_first_adoption_launcher(
                    launcher | {'startup_timeout_sec': timeout}, 'rehearsal', self.root)

    def test_managed_adoption_rejects_replaced_hook_hashes(self):
        installer = self.installer
        compat = installer.module('managed_adoption_test_compat',
                                  ROOT / 'codex/scripts/desktop_compatibility.py')
        baseline = {'hooks': {'state': {'known': {'trusted_hash': 'sha256:' + 'a' * 64}}}}
        canonical = GEN.toml_document(baseline)
        proof = {'previous_config': canonical, 'retire_legacy_notifier': False}
        for row, error in (
            ({'trusted_hash': 'sha256:' + 'a' * 64, 'enabled': False}, None),
            ({'trusted_hash': 'sha256:' + 'b' * 64, 'enabled': False}, 'replace or enable'),
        ):
            with self.subTest(error=error):
                observed = {'hooks': {'state': {'user:known': row}}}
                changes = [{'path': ['hooks', 'state']}]
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        installer.verify_managed_adoption_config(proof, canonical, observed, changes, compat)
                else:
                    installer.verify_managed_adoption_config(proof, canonical, observed, changes, compat)

    def test_managed_adoption_accepts_only_valid_desktop_presentation_drift(self):
        installer = self.installer
        compat = installer.module('managed_adoption_presentation_test',
                                  ROOT / 'codex/scripts/desktop_compatibility.py')
        canonical = 'model_verbosity = "low"\nmodel_reasoning_summary = "detailed"\n'
        proof = {'previous_config': canonical, 'retire_legacy_notifier': False}
        for observed, error in (
            ({'model_verbosity': 'high', 'model_reasoning_summary': 'concise'}, None),
            ({}, None),
            ({'model_verbosity': 'maximum'}, 'valid Desktop presentation'),
            ({'model_reasoning_summary': False}, 'valid Desktop presentation'),
            ({'model_verbosity': 'high', 'model': 'different'}, 'unrelated live policy drift'),
        ):
            with self.subTest(observed=observed):
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        installer.verify_managed_adoption_config(proof, canonical, observed, [], compat)
                else:
                    installer.verify_managed_adoption_config(proof, canonical, observed, [], compat)

    def test_first_adoption_binds_captured_rule_bytes_to_review(self):
        rules = self.root / 'rules'
        rules.mkdir(mode=0o700)
        local = rules / 'default.rules'
        local.write_text('prefix_rule(pattern=["gh", "workflow", "view"], decision="forbidden")')
        captured = self.installer.describe(rules)
        local.write_text('prefix_rule(pattern=["gh", "workflow", "view"], decision="allow")')
        pins = {local.name: hashlib.sha256(local.read_bytes()).hexdigest()}
        self.installer.validate_adoption_rule_inventory(self.installer.describe(rules), pins)
        with self.assertRaisesRegex(ValueError, 'reviewed first-adoption inventory'):
            self.installer.validate_adoption_rule_inventory(captured, pins)

    def test_apply_rejects_replaced_unchanged_hook_before_publication(self):
        runtime = self.root / '.codex'
        runtime.mkdir()
        hook = runtime / 'hooks.json'
        hook.write_text('{}')
        before = self.installer.describe(hook)
        replacement = hook.with_suffix('.replacement')
        shutil.copy2(hook, replacement)
        replacement.replace(hook)
        plan = {'home': str(self.root), 'before': {'hooks.json': before},
                'expected': {'hooks.json': {'kind': 'file', 'sha256': before['sha256'], 'size': before['size']}}}
        with (mock.patch.multiple(self.installer, load_plan=mock.Mock(return_value=plan),
                verify_hook_toolchain=mock.DEFAULT, recover_rename_permissions=mock.DEFAULT,
                recover_copied_publication=mock.DEFAULT, load_result=mock.Mock(return_value={'status': 'prepared'}),
                policy_transition=mock.Mock(return_value=None), verify_machine_predecessor=mock.DEFAULT,
                module=mock.DEFAULT, managed_copy_rows=mock.Mock(return_value={}), save=mock.DEFAULT,
                verify_managed_backup=mock.DEFAULT) as mocked,
              mock.patch.object(self.installer.SCOPE, 'context'),
              self.assertRaisesRegex(ValueError, 'Target changed after preparation')):
            self.installer.apply(self.root / 'installation', 'digest')
        mocked['save'].assert_not_called()

    def test_helper_adoption_rejects_symlinked_runtime_hooks(self):
        runtime = self.root / '.codex'
        runtime.mkdir()
        (runtime / 'hooks.json').symlink_to(self.root / 'old-hooks.json')
        pins = {name + '_sha256': '0' * 64 for name in ('plan', 'result', 'config', 'bindings')}
        pins.update(devices={'recorded': 1, 'observed': 1}, retire_legacy_notifier=False)
        with self.assertRaisesRegex(ValueError, 'requires a regular or absent runtime hooks.json'):
            self.installer.checked_helper_overlay(self.root, 'rehearsal', pins)

    def test_studio_merge_method_accepts_only_desktop_choices(self):
        compat = self.installer.module(
            'studio_merge_method', Path(self.installer.__file__).with_name('desktop_compatibility.py')
        )
        preference_path = ('desktop', 'git-pull-request-merge-method')
        for method in ('merge', 'squash'):
            compat.validate_desktop_change(preference_path, {'present': True, 'value': method})
        for invalid in ('', 'rebase', True, ['squash']):
            with self.assertRaisesRegex(ValueError, 'Studio Desktop merge method'):
                compat.validate_desktop_change(preference_path, {'present': True, 'value': invalid})

    def test_studio_native_catalog_requires_the_signed_tree_and_signature(self):
        signed = self.root / 'ChatGPT.app/Contents/Resources/plugins/openai-bundled'
        signed.mkdir(parents=True)
        (signed / 'manifest.json').write_text('signed catalog')
        native = self.root / self.installer.NATIVE_BUNDLED_CATALOG
        native.parent.mkdir(parents=True)
        shutil.copytree(signed, native)
        revision = IDENTITY.marketplace_tree_revision(signed)
        with (mock.patch.object(self.installer, 'SIGNED_BUNDLED_CATALOG', signed),
              mock.patch.object(self.installer.subprocess, 'run') as codesign):
            codesign.return_value.returncode = 0
            self.installer.verify_studio_bundled_catalog(self.root, revision)
            self.assertEqual(codesign.call_args.args[0][-1], signed.parents[3])
            (native / 'manifest.json').write_text('different catalog')
            with self.assertRaisesRegex(ValueError, 'content does not match'):
                self.installer.verify_studio_bundled_catalog(self.root, revision)
            codesign.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, 'requires a verified signed'):
                self.installer.verify_studio_bundled_catalog(self.root, revision)

    def test_studio_retirement_keeps_only_exact_pinned_consent_and_notifier(self):
        compat = self.installer.module('retirement_test_compat', ROOT / 'codex/scripts/desktop_compatibility.py')
        key = f'user:{self.root}/.codex/hooks.json:stop:0:0'
        local = {'hooks': {'state': {key: {'enabled': False, 'trusted_hash': 'sha256:' + 'a' * 64}}},
                 'notify': ['/fixture/SkyComputerUseClient', 'turn-ended'],
                 'model': 'fixture-model'}
        rows = [{'path': ['hooks', 'state'], 'after': {'present': True, 'value': local['hooks']['state']}},
                {'path': ['notify'], 'after': {'present': True, 'value': local['notify']}}]
        text = GEN.toml_document(local)
        normalized = self.installer.normalize_retired_studio(text, rows, compat)
        self.assertEqual(tomllib.loads(compat.overlay(normalized, rows)), local)
        self.assertEqual(tomllib.loads(normalized)['model'], local['model'])
        for changed in (text.replace('enabled = false', 'enabled = true'),
                        text.replace('turn-ended', 'other-event')):
            with self.assertRaisesRegex(ValueError, 'Pinned Studio hook consent or notifier changed'):
                self.installer.normalize_retired_studio(changed, rows, compat)

    def test_reviewed_retirement_keeps_existing_consent_or_its_complete_revocation(self):
        compat = self.installer.module('retirement_review_test', ROOT / 'codex/scripts/desktop_compatibility.py')
        state = {
            f'user:{self.root}/.codex/hooks.json:stop:0:0': {'enabled': False, 'trusted_hash': 'sha256:' + 'a' * 64},
            'skill-factory@agent-skills-local:hooks/hooks.json:session_start:0:0': {
                'trusted_hash': 'sha256:' + 'b' * 64, 'trusted_content_hash': 'sha256:' + 'c' * 64},
        }
        proof = {'hooks_state': state, 'notify': ['/fixture/SkyComputerUseClient', 'turn-ended']}
        installed = GEN.toml_document({'hooks': {'state': state}})
        subset = dict(list(state.items())[:1])
        partial = GEN.toml_document({'hooks': {'state': subset}})
        for observed, expected in ((installed, state), ('', None), ('[hooks.state]\n', {}),
                                   (partial, subset)):
            with self.subTest(expected=expected):
                self.assertEqual(self.installer.reviewed_retirement_state(
                    proof, {'installed': installed, 'observed': observed}, compat),
                    {'hooks_state': expected, 'notify': proof['notify']})
        changed = installed.replace('enabled = false', 'enabled = true')
        with self.assertRaisesRegex(ValueError, 'cannot add or change existing approvals'):
            self.installer.reviewed_retirement_state(proof, {'installed': installed, 'observed': changed}, compat)
        with self.assertRaisesRegex(ValueError, 'does not start from the pinned retirement consent'):
            self.installer.reviewed_retirement_state(proof, {'installed': changed, 'observed': ''}, compat)

    def test_studio_trust_review_preserves_exact_active_user_hook_consent(self):
        compat = self.installer.module('retirement_toggle_compat', ROOT / 'codex/scripts/desktop_compatibility.py')
        relative = Path('codex/templates/hooks.json')
        template = self.root / relative
        template.parent.mkdir(parents=True)
        template.write_bytes((ROOT / relative).read_bytes())
        template.chmod(0o600)
        self.enterContext(mock.patch.object(self.installer, 'ROOT', self.root))
        manifest = self.installer.read_json(template)
        event, group, handler = next(iter(self.installer.manifest_identities(manifest)))
        key = f'user:{self.root}/.codex/hooks.json:{event}:{group}:{handler}'
        retired = f'user:{self.root}/.codex/hooks.json:stop:999:0'
        plugin = 'skill-factory@agent-skills-local:hooks/hooks.json:session_start:0:0'
        states = {name: {'enabled': False, 'trusted_hash': 'sha256:' + 'a' * 64}
                  for name in (key, retired, plugin)}
        proof = {'hooks_state': states, 'notify': ['/fixture/SkyComputerUseClient', 'turn-ended']}
        before = {'hooks': {'state': states}}
        enabled = {**states, key: {**states[key], 'enabled': True}}
        after = {'hooks': {'state': enabled}}
        checked = self.installer.studio_reviewed_hook_toggles(self.root, before, after, proof, compat, manifest)
        self.assertEqual(checked, {'present': True, 'value': enabled})
        changed_definition = json.loads(json.dumps(manifest))
        changed_definition['hooks'].clear()
        with self.assertRaisesRegex(ValueError, 'active user hooks'):
            self.installer.studio_reviewed_hook_toggles(
                self.root, before, after, proof, compat, changed_definition)
        for invalid in (
                {**enabled, retired: {**states[retired], 'enabled': True}},
                {**enabled, plugin: {**states[plugin], 'enabled': True}},
                {**enabled, key: {**enabled[key], 'trusted_hash': 'sha256:' + 'b' * 64}},
                {**enabled, key: {**enabled[key], 'enabled': 1}},
                {name: row for name, row in enabled.items() if name != retired},
                {**enabled, 'new-identity': states[key]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.installer.studio_reviewed_hook_toggles(
                    self.root, before, {'hooks': {'state': invalid}}, proof, compat, manifest)
        with self.assertRaisesRegex(ValueError, 'start from the pinned hook consent'):
            self.installer.studio_reviewed_hook_toggles(self.root, after, before, proof, compat, manifest)

    def test_parent_trust_keeps_only_previously_managed_child_permissions(self):
        scope = self.installer.SCOPE
        parent = self.root / 'Dev'
        child, existing_exclusion, sibling = (parent / name for name in ('dots', 'native', 'sibling'))
        for project in (child, existing_exclusion, sibling):
            project.mkdir(parents=True)
        trusted = {'trust_level': 'trusted'}
        previous = {str(child): trusted, str(existing_exclusion): trusted}
        policy = {'native_only_projects': [str(existing_exclusion)]}
        self.installer.preserve_existing_helper_projects(policy, previous, [str(parent)])
        policy['native_only_projects'].append(str(parent))
        self.assertEqual(policy['native_only_project_exceptions'], {str(parent): [str(child)]})
        excluded = frozenset(policy['native_only_projects'])
        preserved = {str(parent): frozenset({str(child)})}
        data = {'files': [{'path': 'codex/.machine-policy.json', 'sha256': 'fixture'}]}
        next_projects = previous | {str(parent): trusted}
        with mock.patch.object(scope, '_native_only_projects', return_value=(excluded, preserved)):
            self.assertEqual(list(scope.helper_project_roots({'projects': next_projects}, data)), [child])
            self.assertFalse(scope.native_only_path(child, child.resolve(), data))
            self.assertTrue(scope.native_only_path(sibling, sibling.resolve(), data))
            self.assertTrue(scope.native_only_path(existing_exclusion, existing_exclusion.resolve(), data))
            self.assertTrue(scope.native_only_path(child / 'escape', sibling.resolve(), data))
            child.rename(parent / 'parked-dots')
            child.symlink_to(sibling, target_is_directory=True)
            self.assertTrue(scope.native_only_path(child, child.resolve(), data))
            self.assertTrue(scope.native_only_path(sibling, sibling.resolve(), data))

    def test_native_project_grant_admits_only_the_top_level_hook_cwd(self):
        scope = self.installer.SCOPE
        runtime = self.root / '.codex'
        runtime.mkdir()
        parent = self.root / 'Dev'
        checkout = parent / 'site'
        child, sibling, alias = checkout / 'child', parent / 'sibling', parent / 'alias'
        for path in (child, sibling, checkout / '.git'):
            path.mkdir(parents=True)
        alias.symlink_to(checkout, target_is_directory=True)
        parent_trust = f'[projects."{parent}"]\ntrust_level = "trusted"\n'
        exact_trust = f'[projects."{checkout}"]\ntrust_level = "trusted"\n'
        config = runtime / 'config.toml'
        config.write_text(parent_trust + exact_trust)
        data = {'mode': 'machine', 'home': str(self.root), 'package_digest': 'fixture',
                'state_dir': str(self.root / 'state'), 'session_evidence_root': str(self.root / 'sessions'),
                'files': [{'path': 'codex/.machine-policy.json', 'sha256': 'fixture'}]}
        policy = {'native_only_projects': [str(parent)]}
        projects = tomllib.loads(parent_trust + exact_trust)['projects']
        self.installer.validate_hook_event_directory(data, str(checkout), projects, policy)
        for denied in (parent, alias, sibling):
            with self.subTest(review=denied), self.assertRaises(ValueError):
                self.installer.validate_hook_event_directory(data, str(denied), projects, policy)
        private = self.root / '.config/site'
        (private / '.git').mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'Private runtime storage'):
            self.installer.validate_hook_event_directory(
                data, str(private), {str(private): {'trust_level': 'trusted'}},
                {'native_only_projects': [str(private)]})
        checkout.chmod(0o775)
        with self.assertRaisesRegex(ValueError, 'Unsafe runtime project directory'):
            self.installer.validate_hook_event_directory(data, str(checkout), projects, policy)
        checkout.chmod(0o755)
        with (mock.patch.object(scope, 'context', return_value=data),
              mock.patch.object(scope, 'require_environment'),
              mock.patch.object(scope, 'resource_roots', return_value=[parent]),
              mock.patch.object(scope, '_read_policy', return_value={}),
              mock.patch.object(scope, 'native_temp_roots', return_value=[]),
              mock.patch.object(scope, 'helper_project_roots', return_value=[]),
              mock.patch.dict(os.environ, clear=True),
              mock.patch.object(scope, '_sealed_machine_policy', return_value=policy)):
            scope._native_only_projects.cache_clear()
            self.addCleanup(scope._native_only_projects.cache_clear)
            event = {'cwd': str(checkout)}
            with self.assertRaisesRegex(ValueError, 'Native-only'):
                scope.admit_event(event)
            policy['hook_event_directory'] = str(checkout)
            scope.admit_event(event)
            for denied in (child, sibling, alias):
                with self.subTest(cwd=denied), self.assertRaises(ValueError):
                    scope.admit_event({'cwd': str(denied)})
            with self.assertRaisesRegex(ValueError, 'Native-only'):
                scope.admit_event(event | {'tool_input': {'workdir': str(checkout)}})
            with self.assertRaisesRegex(ValueError, 'Native-only'):
                scope.require_event_directory(checkout, data=data)
            for output in (False, True):
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, 'native-only'):
                    scope.require_path(checkout, data=data, output=output)
            config.write_text(parent_trust)
            with self.assertRaisesRegex(ValueError, 'not a trusted project'):
                scope.admit_event(event)

    def test_parent_trust_respects_existing_project_aliases(self):
        parent = self.root / 'Dev'
        child = parent / 'dots'
        child.mkdir(parents=True)
        native_alias = self.root / 'native-alias'
        native_alias.symlink_to(child, target_is_directory=True)
        trusted = {'trust_level': 'trusted'}
        previous = {str(child): trusted, str(native_alias): trusted}
        policy = {'native_only_projects': [str(native_alias)]}
        self.installer.preserve_existing_helper_projects(policy, previous, [str(parent)])
        self.assertNotIn('native_only_project_exceptions', policy)

        aliases = [native_alias, parent / 'trusted-alias']
        alternate = self.root / 'dev' / 'dots'
        if alternate.is_dir() and alternate.samefile(child) and not alternate.is_relative_to(parent):
            aliases.append(alternate)
        for alias in aliases:
            if not alias.exists():
                alias.symlink_to(child, target_is_directory=True)
            with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, 'existing project alias'):
                self.installer.preserve_existing_helper_projects({}, {str(alias): trusted}, [str(parent)])

    def test_reviewed_instruction_delta_requires_canonical_fallbacks(self):
        template = 'codex/config.toml'
        key = 'project_doc_fallback_filenames'
        canonical = ['AGENT.md', 'CONTRIBUTING.md', 'CODESTYLE.md', 'ARCHITECTURE.md', 'ALGORITHM.md']
        before = key + ' = ' + json.dumps(canonical[:2])
        after = key + ' = ' + json.dumps(canonical)
        with mock.patch.object(self.installer, 'git_output', side_effect=[template + '\0', before, after]):
            self.assertTrue(self.installer.instruction_delta(ROOT, 'before', 'after'))
        unrelated = after + '\napproval_policy = "never"'
        with (mock.patch.object(self.installer, 'git_output', side_effect=[template + '\0', before, unrelated]),
              self.assertRaisesRegex(ValueError, 'outside canonical instructions')):
            self.installer.instruction_delta(ROOT, 'before', 'after')
        for reviewed in (canonical[:2], canonical[:-1], canonical[::-1], [*canonical, 'README.md']):
            after = key + ' = ' + json.dumps(reviewed)
            with (self.subTest(reviewed=reviewed),
                  mock.patch.object(self.installer, 'git_output', side_effect=[template + '\0', before, after]),
                  self.assertRaisesRegex(ValueError, 'fallback names must preserve canonical order and membership')):
                self.installer.instruction_delta(ROOT, 'before', 'after')

    def test_workstation_layout_changes_never_update_instructions_automatically(self):
        guidance = ['codex/AGENTS.md', 'codex/instructions/tooling.md']

        def delta(paths):
            with mock.patch.object(self.installer, 'git_output', side_effect=['\0'.join(paths) + '\0']):
                return self.installer.instruction_delta(ROOT, 'before', 'after')

        self.assertTrue(delta(guidance))
        for path in ('.chezmoiroot', 'Brewfile', 'home/dot_Brewfile', 'home/dot_zshenv',
                     'home/private_dot_config/mise/config.toml', '.circleci/config.yml'):
            for paths in ([path], [*guidance, path]):
                with (self.subTest(paths=paths),
                      self.assertRaisesRegex(ValueError, 'outside canonical instructions')):
                    delta(paths)

    def test_failed_sync_leaves_final_absent_and_retry_succeeds(self):
        path = self.root / 'desktop-review.json'
        with mock.patch.object(self.installer.os, 'fsync', side_effect=OSError('injected sync failure')):
            with self.assertRaises(OSError):
                self.installer.publish_desktop_review(path, b'private reviewed proposal')
        self.assertFalse(path.exists())
        self.assertEqual(list(self.root.iterdir()), [])
        self.installer.publish_desktop_review(path, b'private reviewed proposal')
        self.assertEqual(path.read_bytes(), b'private reviewed proposal')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.stat().st_nlink, 1)

    def test_rename_cleanup_preserves_exchange_error_and_journal(self):
        for failed_exchange in (False, True):
            with self.subTest(failed_exchange=failed_exchange):
                state = self.root / str(failed_exchange)
                directory = state / 'runtime/scripts'
                directory.mkdir(parents=True)
                directory.chmod(0o500)
                real_sync = self.installer.sync_installation_directory

                def sync(path):
                    if path == directory.parent:
                        raise OSError('cleanup sync error')
                    real_sync(path)

                expected = 'exchange error; directory rename cleanup failed: cleanup sync error'
                with mock.patch.object(self.installer, 'sync_installation_directory', side_effect=sync):
                    with self.assertRaisesRegex(ValueError if failed_exchange else OSError,
                                                expected if failed_exchange else 'cleanup sync error'):
                        with self.installer.renameable_directories(state, directory):
                            if failed_exchange:
                                raise OSError('exchange error')
                self.assertTrue((state / 'rename-modes.json').exists())
                self.assertEqual(directory.stat().st_mode & 0o700, 0o500)
                journal = state / 'rename-modes.json'
                data = json.loads(journal.read_text())
                data['entries'][0]['device'] += 100
                journal.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, 'device changed'):
                    self.installer.recover_rename_permissions(state, directory.parent)
                data['state_identity'][0] += 100
                journal.write_text(json.dumps(data))
                directory.chmod(0o600)
                with self.assertRaisesRegex(ValueError, 'recovery target changed'):
                    self.installer.recover_rename_permissions(state, directory.parent)
                self.assertEqual(directory.stat().st_mode & 0o777, 0o600)
                self.assertTrue(journal.exists())
                directory.chmod(0o700)
                self.installer.recover_rename_permissions(state, directory.parent)
                self.assertEqual(directory.stat().st_mode & 0o777, 0o500)
                self.assertFalse((state / 'rename-modes.json').exists())

    def test_inherited_installation_lock_preserves_parent_ownership(self):
        home = self.root.resolve()
        with self.installer.installation_lock(home) as parent:
            with self.installer.installation_lock(home, inherited_fd=parent) as child:
                self.assertNotEqual(child, parent)
                self.assertEqual(os.fstat(child).st_ino, os.fstat(parent).st_ino)
            with self.assertRaises(BlockingIOError):
                with self.installer.installation_lock(home):
                    self.fail('Child release unlocked the parent')
        with self.installer.installation_lock(home):
            pass

    def test_inherited_installation_lock_rejects_another_file(self):
        home = self.root.resolve()
        with self.installer.installation_lock(home):
            pass
        other = home / 'unrelated'
        other.write_bytes(b'keep')
        with other.open('rb') as handle:
            with self.assertRaises(ValueError):
                with self.installer.installation_lock(home, inherited_fd=handle.fileno()):
                    self.fail('Unrelated descriptor admitted')
        self.assertEqual(other.read_bytes(), b'keep')

    def test_racing_pin_is_preserved_and_partial_bytes_are_not_published(self):
        path = self.root / 'desktop-review.json'
        publish = self.installer.rename_absent
        def race(source, target, **options):
            self.assertFalse(path.exists())
            self.assertEqual(Path(source).read_bytes(), b'new proposal')
            path.write_bytes(b'other reviewed proposal')
            return publish(source, target, **options)
        with mock.patch.object(self.installer, 'rename_absent', side_effect=race):
            self.installer.publish_desktop_review(path, b'new proposal')
        self.assertEqual(path.read_bytes(), b'other reviewed proposal')
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_preparation_syncs_payload_backups_and_state_ancestors(self):
        home = self.root
        state = home / 'new' / 'nested' / 'installation'
        payload = state / 'payload'
        deep = payload / 'codex' / 'instructions'
        deep.mkdir(parents=True)
        for name in ('backups', 'publisher-backups'):
            (state / name).mkdir()
        with (self.installer.installation_lock(home) as lock_fd,
              mock.patch.object(self.installer, 'sync_installation_directory') as sync,
              mock.patch.object(self.installer.os, 'fsync') as fsync):
            self.installer.sync_prepared_state(state, home, lock_fd)
            fsync.assert_called_once_with(lock_fd)
        paths = [call.args[0] for call in sync.call_args_list]
        self.assertEqual([path for path in paths if path.is_relative_to(state.parent.parent)],
                         [deep, deep.parent, payload, state / 'backups',
                          state / 'publisher-backups', state, state.parent, state.parent.parent])
        lock_directory = home / '.local/state/dots'
        self.assertEqual([path for path in paths if path in (lock_directory, *lock_directory.parents)],
                         [lock_directory, lock_directory.parent, lock_directory.parent.parent, home])
        self.assertEqual(paths[-1], home)

    def test_created_hooks_retry_directory_sync(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=SimpleNamespace(_installer=lambda: self.installer)),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes())):
            with (mock.patch.object(hooks, 'sync_directory', side_effect=OSError('failed directory sync')),
                  self.assertRaisesRegex(OSError, 'failed directory sync')):
                hooks.publish(source, target)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            with mock.patch.object(hooks, 'sync_directory', wraps=hooks.sync_directory) as sync:
                self.assertEqual(hooks.publish(source, target), 'unchanged')
            sync.assert_called_once_with(target.parent)
            missing = self.root / 'missing' / 'hooks.json'
            with self.assertRaisesRegex(ValueError, 'existing target directory'):
                hooks.publish(source, missing)
            self.assertFalse(missing.parent.exists())
            self.assertEqual(target.stat().st_nlink, 1)
            self.assertEqual(list(self.root.glob(".hooks-backup-*")), [])
            alias = self.root / 'shared.json'
            alias.hardlink_to(target)
            with self.assertRaisesRegex(ValueError, 'shared inode'):
                hooks.publish(source, target)

    def test_hook_creation_rechecks_source_after_sync(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        sync = hooks.sync_hook_exchange

        def edit_source_after_sync(live, staged):
            sync(live, staged)
            source.write_bytes(b'updated canonical')

        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=SimpleNamespace(_installer=lambda: self.installer)),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'sync_hook_exchange', side_effect=edit_source_after_sync),
              self.assertRaisesRegex(ValueError, 'Hook files changed after creation')):
            hooks.publish(source, target)
        self.assertEqual(target.read_bytes(), b'canonical')
        self.assertEqual(source.read_bytes(), b'updated canonical')
        self.assertEqual(list(self.root.glob('.hooks-backup-*')), [])

    def test_unchanged_hooks_recheck_live_inode_after_sync(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        shutil.copy2(source, target)
        replacement = self.root / 'native-replacement'
        shutil.copy2(target, replacement)
        newer_inode = replacement.stat().st_ino
        sync = hooks.sync_directory

        def replace_after_sync(directory):
            sync(directory)
            replacement.replace(target)

        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'sync_directory', side_effect=replace_after_sync),
              self.assertRaisesRegex(ValueError, 'Hook files changed during unchanged publication')):
            hooks.publish(source, target)
        self.assertEqual(target.stat().st_ino, newer_inode)
        self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_deployed_hook_drift_needs_installer_recovery(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source, target = self.root / 'source.json', self.root / '.codex/hooks.json'
        source.write_bytes(b'canonical')
        target.parent.mkdir()
        target.write_bytes(b'drift')
        inode = target.stat().st_ino
        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=SimpleNamespace(context=lambda: {'home': str(self.root)})),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=SimpleNamespace(_installer=lambda: self.installer)),
              mock.patch.dict(os.environ, {}, clear=True)):
            with self.assertRaisesRegex(ValueError, 'require installer apply or recovery'):
                hooks.publish(source, target)
            with (mock.patch.dict(os.environ, {'DOTS_INSTALLATION_LOCK_FD': '2'}),
                  self.assertRaisesRegex(ValueError, 'Invalid inherited installation lock')):
                hooks.publish(source, target)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual(target.read_bytes(), b'drift')

    def test_deployed_created_hooks_retry_both_directory_syncs(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source, target = self.root / 'source.json', self.root / '.codex/hooks.json'
        source.write_bytes(b'canonical')
        state = self.root / 'state'
        backup = state / 'publisher-backups'
        backup.mkdir(parents=True)
        context = {'home': str(self.root), 'state_dir': str(state),
                   'before': {'hooks.json': {'kind': 'absent'}}}
        repair = SimpleNamespace(_installer=lambda: self.installer)
        sync = hooks.sync_directory

        def fail_backup(path):
            if path == backup and target.exists():
                raise OSError('synthetic hook backup directory sync failure')
            sync(path)

        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=SimpleNamespace(context=lambda: context)),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=repair),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              self.installer.installation_lock(self.root) as lock_fd,
              mock.patch.dict(os.environ, {'DOTS_INSTALLATION_LOCK_FD': str(lock_fd)})):
            with (mock.patch.object(hooks, 'sync_directory', side_effect=fail_backup),
                  self.assertRaisesRegex(OSError, 'synthetic hook backup directory sync failure')):
                hooks.publish(source, target, backup_dir=backup)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            self.assertEqual(target.stat().st_nlink, 1)
            staged_pin = backup / 'hooks-generation-identity.json'
            self.assertEqual(list(backup.iterdir()), [staged_pin])
            self.assertEqual(json.loads(staged_pin.read_bytes()), list(hooks.identity(target)[:2]))
            with mock.patch.object(hooks, 'sync_directory', wraps=sync) as observed:
                self.assertEqual(hooks.publish(source, target, backup_dir=backup), 'unchanged')
            self.assertEqual([call.args[0] for call in observed.call_args_list], [target.parent, backup])
            foreign = self.root / 'foreign-hooks.json'
            foreign.write_bytes(source.read_bytes())
            foreign.chmod(0o600)
            foreign.replace(target)
            with self.assertRaisesRegex(ValueError, 'Live hook inode changed'):
                hooks.publish(source, target, backup_dir=backup)

    def test_directory_copy_keeps_same_content_replacement_conflict(self):
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        home = self.root
        target = home / '.codex/instructions'
        source = home / 'package/instructions'
        state = home / 'state'
        target.mkdir(parents=True)
        source.mkdir(parents=True)
        state.mkdir()
        (target / 'note').write_bytes(b'previous')
        (source / 'note').write_bytes(b'reviewed')
        foreign = shutil.copytree(target, home / 'foreign')
        old_inode, foreign_inode = target.stat().st_ino, foreign.stat().st_ino
        before = self.installer.describe(target)
        expected = self.installer.semantic(self.installer.describe(source))
        exchange = repair._exchange_paths

        def exchange_after_replacement(staged, live):
            self.assertEqual(live, target)
            target.rename(home / 'original-parked-by-writer')
            foreign.rename(target)
            exchange(staged, live)

        row = {'name': target.name, 'source': 'instructions'}
        with (mock.patch.object(self.installer.SCOPE, 'context', return_value={'home': str(home)}),
              mock.patch.object(self.installer, 'ROOT', source.parent),
              mock.patch.object(repair, '_exchange_paths', side_effect=exchange_after_replacement),
              self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved')):
            self.installer.publish_copy(state, row, expected, before, repair)
        journal = state / 'copy-publication.json'
        parked = Path(json.loads(journal.read_bytes())['staging']) / target.name
        self.assertFalse((state / 'rename-modes.json').exists())
        self.assertEqual(self.installer.describe(parked), before)
        self.assertEqual(parked.stat().st_ino, foreign_inode)
        self.assertEqual((home / 'original-parked-by-writer').stat().st_ino, old_inode)
        self.assertEqual((target / 'note').read_bytes(), b'reviewed')
        with self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved'):
            self.installer.recover_copied_publication(state, target.parent,
                                                      {target.name: before}, {target.name: expected})
        self.assertTrue(journal.is_file())

    def test_unchanged_managed_file_requires_prepared_inode(self):
        home = self.root
        target, source, state = home / '.codex/AGENTS.md', home / 'source.md', home / 'state'
        target.parent.mkdir()
        state.mkdir()
        source.write_bytes(b'reviewed instructions')
        shutil.copy2(source, target)
        before = self.installer.describe(target)
        expected = self.installer.semantic(before)
        row = {'name': target.name, 'source': source.name}
        with mock.patch.object(self.installer.SCOPE, 'context', return_value={'home': str(home)}):
            self.installer.publish_copy(state, row, expected, before, None)
            self.assertEqual(self.installer.describe(target), before)
            replacement = home / 'replacement.md'
            shutil.copy2(target, replacement)
            replacement.replace(target)
            foreign = self.installer.describe(target)
            self.assertNotEqual(foreign['inode'], before['inode'])
            with self.assertRaisesRegex(ValueError, 'Managed target changed after preparation'):
                self.installer.publish_copy(state, row, expected, before, None)
        self.assertEqual(self.installer.describe(target), foreign)
        self.assertEqual(list(state.iterdir()), [])

    def test_copy_retry_requires_its_completed_publication_receipt(self):
        installer = self.installer
        home = self.root
        target, source, state = home / '.codex/AGENTS.md', home / 'source.md', home / 'state'
        target.parent.mkdir()
        state.mkdir()
        target.write_bytes(b'previous instructions')
        source.write_bytes(b'reviewed instructions')
        before = installer.describe(target)
        expected = installer.semantic(installer.describe(source))
        row = {'name': target.name, 'source': source.name}
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        complete = state / 'copy-publication-AGENTS.md.json'
        rename = installer.rename_absent

        def interrupt_receipt(staged, destination):
            if destination == complete:
                raise OSError('interrupted before receipt retention')
            rename(staged, destination)

        with (mock.patch.object(installer.SCOPE, 'context', return_value={'home': str(home)}),
              mock.patch.object(installer, 'ROOT', home)):
            with (mock.patch.object(installer, 'rename_absent', side_effect=interrupt_receipt),
                  self.assertRaisesRegex(OSError, 'interrupted before receipt retention')):
                installer.publish_copy(state, row, expected, before, repair)
            published = installer.describe(target)
            self.assertEqual(installer.semantic(published), expected)
            installer.recover_copied_publication(state, target.parent,
                                                {target.name: before}, {target.name: expected})
            self.assertTrue(complete.is_file())
            installer.publish_copy(state, row, expected, before, None)
            self.assertEqual(installer.describe(target), published)
            replacement = home / 'replacement.md'
            shutil.copy2(target, replacement)
            replacement.replace(target)
            foreign = installer.describe(target)
            self.assertNotEqual(foreign['inode'], published['inode'])
            with self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved'):
                installer.publish_copy(state, row, expected, before, None)
        self.assertEqual(installer.describe(target), foreign)
        self.assertTrue(complete.is_file())

    def test_check_requires_completed_receipts_only_for_changed_copies(self):
        installer = self.installer
        runtime, state = self.root / '.codex', self.root / 'state'
        runtime.mkdir()
        state.mkdir()
        config = runtime / 'config.toml'
        config.write_bytes(b'model = "fixture"\n')
        target, unchanged, source = runtime / 'AGENTS.md', runtime / 'README.md', self.root / 'source.md'
        target.write_bytes(b'previous')
        unchanged.write_bytes(b'unchanged')
        source.write_bytes(b'canonical')
        before = {path.name: installer.describe(path) for path in (target, unchanged, config)}
        expected = {target.name: installer.semantic(installer.describe(source)),
                    unchanged.name: installer.semantic(before[unchanged.name]),
                    config.name: installer.semantic(before[config.name])}
        plan = {'home': str(self.root), 'before': before, 'expected': expected}
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        row = {'name': target.name, 'source': source.name}
        with (mock.patch.object(installer.SCOPE, 'context', return_value={'home': str(self.root)}),
              mock.patch.object(installer, 'ROOT', self.root)):
            installer.publish_copy(state, row, expected[target.name], before[target.name], repair)
        after = {name: installer.describe(runtime / name) for name in before}
        result = {'status': 'applied', 'after': after}
        with (mock.patch.object(installer._publication, 'verify_hook_recovery'),
              mock.patch.multiple(installer, load_plan=mock.Mock(return_value=plan),
                load_result=mock.Mock(return_value=result), verify_hook_toolchain=mock.DEFAULT,
                projector=mock.DEFAULT,
                module=mock.DEFAULT,
                managed_copy_rows=mock.Mock(return_value=(target.name, unchanged.name)))):
            self.assertEqual(installer.check(state, 'digest')['status'], 'applied')
            installer.completed_copy_journal(state, target.name).unlink()
            with self.assertRaisesRegex(ValueError, r'Missing managed copy journal: .*AGENTS\.md'):
                installer.check(state, 'digest')

    def test_describe_rejects_mode_drift_during_read(self):
        target = self.root / 'managed'
        target.write_bytes(b'unchanged bytes')
        target.chmod(0o600)

        def read_and_chmod(path):
            raw = self.installer.SCOPE.read_regular(path)
            path.chmod(0o644)
            return raw

        with self.assertRaisesRegex(ValueError, 'Managed file changed during read'):
            self.installer.describe(target, read_file=read_and_chmod)

    def test_directory_retirement_requires_the_admitted_root(self):
        installer = self.installer
        target, state = self.root / 'instructions', self.root / 'state'
        target.mkdir()
        state.mkdir()
        (target / 'note').write_bytes(b'reviewed instructions')
        before, identity = installer.describe(target), installer.copy_identity(target)
        replacement = shutil.copytree(target, self.root / 'replacement')
        target.rename(self.root / 'parked')
        replacement.rename(target)
        with self.assertRaisesRegex(ValueError, 'Target changed before retirement'):
            installer.retire_created_target(target, state, before, identity=identity)
        self.assertEqual(installer.describe(target), before)
        self.assertEqual(list(state.iterdir()), [])

    def test_first_hook_rechecks_pinned_slot_before_publication(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source = self.root / 'source.json'
        source.write_bytes(b'canonical')
        target = self.root / '.codex/hooks.json'
        target.parent.mkdir()
        state = self.root / 'state'
        backup = state / 'publisher-backups'
        backup.mkdir(parents=True)
        context = {'home': str(self.root), 'state_dir': str(state), 'before': {target.name: {'kind': 'absent'}}}
        pin = hooks.hook_generation_pin

        def replace_after_pin(installer, slot, prepared):
            result = pin(installer, slot, prepared)
            other = self.root / 'foreign.json'
            shutil.copy2(slot, other)
            other.replace(slot)
            return result

        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=SimpleNamespace(context=lambda: context)),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=SimpleNamespace(_installer=lambda: self.installer)),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'hook_generation_pin', side_effect=replace_after_pin),
              self.installer.installation_lock(self.root) as lock_fd,
              mock.patch.dict(os.environ, {'DOTS_INSTALLATION_LOCK_FD': str(lock_fd)}),
              self.assertRaisesRegex(ValueError, 'Staged hook generation changed')):
            hooks.publish(source, target, backup_dir=backup)
        self.assertFalse(target.exists())
        self.assertEqual((backup / 'hooks-generation.json').read_bytes(), source.read_bytes())

    def test_reused_hook_slot_must_sync_before_exchange(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source, target = self.root / 'source.json', self.root / '.codex/hooks.json'
        source.write_bytes(b'canonical')
        target.parent.mkdir()
        target.write_bytes(b'previous')
        target.chmod(0o600)
        state = self.root / 'state'
        backup = state / 'publisher-backups'
        backup.mkdir(parents=True)
        slot = backup / 'hooks-generation.json'
        before = self.installer.describe(target)
        context = {'home': str(self.root), 'state_dir': str(state), 'before': {target.name: before}}
        actual_repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        repair = SimpleNamespace(_installer=lambda: self.installer, _exchange_paths=actual_repair._exchange_paths)
        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=SimpleNamespace(context=lambda: context)),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=repair),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              self.installer.installation_lock(self.root) as lock_fd,
              mock.patch.dict(os.environ, {'DOTS_INSTALLATION_LOCK_FD': str(lock_fd)})):
            for _ in range(2):
                with (mock.patch.object(hooks, 'sync_directory', side_effect=OSError('hook slot sync failed')),
                      self.assertRaisesRegex(OSError, 'hook slot sync failed')):
                    hooks.publish(source, target, backup_dir=backup)
                self.assertEqual(self.installer.describe(target), before)
                self.assertEqual(slot.read_bytes(), source.read_bytes())
            hooks.publish(source, target, backup_dir=backup)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(self.installer.describe(slot), before)

    def load_disposable_publisher(self, script):
        source = self.root / 'scripts'
        source.mkdir(exist_ok=True)
        helpers_to_copy = (p.name for p in (ROOT / 'codex/scripts').glob('runtime_repair_*.py'))
        for name in {script, 'migration_scope.py', 'desktop_compatibility.py', *helpers_to_copy}:
            shutil.copyfile(ROOT / 'codex/scripts' / name, source / name)
        scope = self.installer.module('fixture_publication_scope', source / 'migration_scope.py')
        disposable = str(self.root.resolve())
        with (mock.patch.dict(os.environ, {'HOME': disposable, 'DOTS_TEST_HOME': disposable}, clear=True),
              mock.patch.dict(sys.modules, {'migration_scope': scope})):
            return self.installer.module('fixture_publisher', source / script)

    def test_first_config_publication_checks_sources_after_staging(self):
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        target = self.root / 'config.toml'
        source = self.root / 'source.toml'
        source.write_bytes(b'original')
        with self.assertRaises(repair.RepairPublicationError) as caught:
            repair._write_repair(target, 'candidate', expected=None, unchanged=((source, b'original'),),
                record_staged_identity=lambda *_: source.write_bytes(b'updated'))
        self.assertIn('guarded file changed', str(caught.exception.__cause__))
        self.assertFalse(target.exists())
        self.assertEqual(caught.exception.recovery_path.read_text(), 'candidate')

    def test_config_exchange_rechecks_guarded_sources_after_staging(self):
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        target, source = self.root / 'config.toml', self.root / 'source.toml'
        target.write_bytes(b'previous')
        source.write_bytes(b'original')
        with self.assertRaises(repair.RepairPublicationError) as caught:
            repair._write_repair(target, 'candidate', expected=b'previous', unchanged=((source, b'original'),),
                record_staged_identity=lambda *_: source.write_bytes(b'updated'))
        self.assertIn('guarded file changed', str(caught.exception.__cause__))
        self.assertEqual(target.read_bytes(), b'previous')
        self.assertEqual(caught.exception.recovery_path.read_text(), 'candidate')

    def test_config_publication_reports_same_content_replacement(self):
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        target = self.root / 'config.toml'
        replacement = self.root / 'replacement.toml'
        target.write_bytes(b'model = "old"\n')
        replacement.write_bytes(target.read_bytes())
        before = target.lstat()
        foreign = replacement.lstat()

        def replace_before_exchange(_):
            replacement.replace(target)

        with self.assertRaises(repair.RepairPublicationError) as caught:
            repair._write_repair(target, 'model = "new"\n', expected=target.read_bytes(),
                expected_identity=(before.st_dev, before.st_ino, before.st_mode & 0o7777, before.st_mtime_ns),
                before_exchange=replace_before_exchange)
        self.assertEqual(target.lstat().st_ino, foreign.st_ino)
        self.assertEqual(target.read_bytes(), b'model = "old"\n')
        self.assertEqual(caught.exception.recovery_path.read_bytes(), b'model = "new"\n')

    def test_config_rollback_checks_displaced_generation_before_completion_and_on_retry(self):
        installer = self.installer
        runtime, state = self.root / '.codex', self.root / 'state'
        runtime.mkdir()
        (state / 'backups').mkdir(parents=True)
        target = runtime / 'config.toml'
        target.write_bytes(b'original')
        before = installer.describe(target)
        shutil.copy2(target, state / 'backups' / target.name)
        slot = runtime / '.config.toml.recovery-test/generation-original.toml'
        slot.parent.mkdir()
        target.rename(slot)
        target.write_bytes(b'installed')
        target.chmod(0o600)
        applied = installer.describe(target)
        plan = {'home': str(self.root), 'before': {target.name: before},
                'expected': {target.name: installer.semantic(applied)}}
        receipt = state / 'result.json'
        installer.save(receipt, {'status': 'applied', 'after': {target.name: applied},
            'retained_generation_path': str(slot), 'staged_config_identity': installer.copy_identity(target)})
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        journal = installer.completed_copy_journal(state, target.name, rollback=True)
        read = installer.describe
        parked = None

        with target.open('r+b', buffering=0) as writer:
            def edit_at_final_readback(path, **kwargs):
                nonlocal parked
                # The active journal has been finalized before the last live readback.
                if (path == target and parked is None and target.read_bytes() == b'original'
                        and not installer.copy_journal(state, True).exists()):
                    parked = Path(json.loads(receipt.read_bytes())['rollback_retained_generation_path'])
                    writer.write(b'new edit!')
                return read(path, **kwargs)

            with mock.patch.multiple(installer, load_plan=mock.Mock(return_value=plan),
                    verify_hook_recovery=mock.Mock(return_value=None),
                    policy_transition=mock.Mock(return_value=None), managed_copy_rows=mock.Mock(return_value={}),
                    validate_rollback_predecessor=mock.DEFAULT, reviewed_desktop=mock.Mock(return_value=None),
                    module=mock.Mock(return_value=repair)):
                with (mock.patch.object(installer, 'describe', side_effect=edit_at_final_readback),
                      self.assertRaisesRegex(ValueError, 'Staged runtime configuration identity differs')):
                    installer.restore_selected(state, 'digest')
                self.assertTrue(journal.is_file())
                self.assertEqual(parked.read_bytes(), b'new edit!')
                self.assertEqual(json.loads(receipt.read_bytes())['status'], 'restoring')
                with self.assertRaisesRegex(ValueError, 'Staged runtime configuration identity differs'):
                    installer.restore_selected(state, 'digest')
                writer.seek(0)
                writer.write(b'installed')
                self.assertEqual(installer.restore_selected(state, 'digest')['status'], 'rolled_back')
        self.assertEqual(target.read_bytes(), b'original')

    def test_describe_rejects_mode_change_during_config_read(self):
        target = self.root / 'config.toml'
        target.write_bytes(b'config')
        target.chmod(0o600)

        def read_and_change_mode(path):
            raw = path.read_bytes()
            path.chmod(0o644)
            return raw

        with self.assertRaisesRegex(ValueError, 'Managed file changed during read'):
            self.installer.describe(target, read_file=read_and_change_mode)

    def test_hook_exchange_interrupt_preserves_displaced_file(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        target.write_bytes(b'previous')
        exchange = repair._exchange_paths

        def exchange_then_interrupt(staged, live):
            exchange(staged, live)
            raise KeyboardInterrupt()

        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=repair),
              mock.patch.object(repair, '_exchange_paths', side_effect=exchange_then_interrupt),
              self.assertRaises(KeyboardInterrupt) as interrupted):
            hooks.publish(source, target)
        parked, = self.root.glob('.hooks-backup-*')
        self.assertIn(str(parked), interrupted.exception.__notes__[0])
        self.assertEqual(parked.read_bytes(), b'previous')
        self.assertEqual(target.read_bytes(), b'canonical')

    def test_hook_exchange_rejects_hard_link_added_before_readback(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        target.write_bytes(b'previous')
        alias = self.root / 'hard-link'
        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=repair),
              mock.patch.object(hooks, 'sync_hook_exchange', side_effect=lambda live, slot: os.link(live, alias)),
              self.assertRaisesRegex(ValueError, 'Unsafe staged hook generation') as refused):
            hooks.publish(source, target)
        self.assertTrue(target.samefile(alias))
        parked, = self.root.glob('.hooks-backup-*')
        self.assertIn(str(parked), str(refused.exception))
        self.assertEqual(parked.read_bytes(), b'previous')

    def test_hook_exchange_rechecks_live_after_reading_displaced_hook(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        target.write_bytes(b'previous')
        replacement = self.root / 'native-replacement'
        replacement.write_bytes(source.read_bytes())
        replacement.chmod(0o600)
        newer_inode = replacement.stat().st_ino
        read_identity = hooks.identity

        def native_save(path):
            snapshot = read_identity(path)
            if path.name.startswith('.hooks-backup-') and snapshot[4] == b'previous':
                replacement.replace(target)
            return snapshot

        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=repair),
              mock.patch.object(hooks, 'identity', side_effect=native_save),
              self.assertRaisesRegex(ValueError, 'displaced file preserved') as refused):
            hooks.publish(source, target)
        parked, = self.root.glob('.hooks-backup-*')
        self.assertIn(str(parked), str(refused.exception))
        self.assertEqual(parked.read_bytes(), b'previous')
        self.assertEqual(target.stat().st_ino, newer_inode)

    def test_hook_exchange_sync_error_names_displaced_file(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        target.write_bytes(b'previous')
        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks, 'load_runtime_repair', return_value=repair),
              mock.patch.object(hooks, 'sync_hook_exchange', side_effect=OSError('sync failed')),
              self.assertRaisesRegex(OSError, 'sync failed') as failure):
            hooks.publish(source, target)
        parked, = self.root.glob('.hooks-backup-*')
        self.assertIn(str(parked), str(failure.exception))
        self.assertEqual(parked.read_bytes(), b'previous')

    def test_hook_publication_rejects_a_timestamp_change(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        target.write_bytes(b'previous')
        before = target.lstat()

        def touch_target(_):
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))

        with (mock.patch.object(hooks, 'require_policy_path'),
              mock.patch.object(hooks, 'deployment_module', return_value=None),
              mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
              mock.patch.object(hooks.os, 'fsync', side_effect=touch_target),
              self.assertRaisesRegex(ValueError, 'hook files changed during publication')):
            hooks.publish(source, target)
        self.assertEqual(target.read_bytes(), b'previous')
        self.assertEqual(target.lstat().st_ino, before.st_ino)
        self.assertEqual(list(self.root.glob('.hooks-backup-*')), [])

    def test_hook_exchange_interrupt_cleans_only_the_unpublished_candidate(self):
        hooks = self.load_disposable_publisher('project-codex-hooks.py')
        repair = self.load_disposable_publisher('repair-runtime-config-drift.py')
        source, target = self.root / 'source.json', self.root / 'hooks.json'
        source.write_bytes(b'canonical')
        target.write_bytes(b'previous')
        previous = target.lstat().st_ino

        for swapped in (False, True):
            with self.subTest(swapped=swapped):
                def interrupt(staged, destination, *, swap=swapped):
                    if swap:
                        repair._exchange_paths(staged, destination)
                    raise KeyboardInterrupt

                with (mock.patch.object(hooks, 'require_policy_path'),
                      mock.patch.object(hooks, 'deployment_module', return_value=None),
                      mock.patch.object(hooks, 'validated_bytes', return_value=source.read_bytes()),
                      mock.patch.object(hooks, 'load_runtime_repair', return_value=SimpleNamespace(
                          _exchange_paths=interrupt)),
                      self.assertRaises(KeyboardInterrupt) as raised):
                    hooks.publish(source, target)
                backups = list(self.root.glob('.hooks-backup-*'))
                if swapped:
                    parked, = backups
                    self.assertEqual(parked.lstat().st_ino, previous)
                    self.assertEqual(parked.read_bytes(), b'previous')
                    self.assertEqual(target.read_bytes(), source.read_bytes())
                    self.assertIn(str(parked), '\n'.join(raised.exception.__notes__))
                else:
                    self.assertEqual(backups, [])
                    self.assertEqual(target.lstat().st_ino, previous)


class InstallationRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._source_bundle = None
        cls.addClassCleanup(delattr, cls, '_source_bundle')

    def test_transition_preserves_only_existing_hook_revocation(self):
        installer = self.import_installer(ROOT)
        baseline = {'hooks': {'state': {'known': {'trusted_hash': 'bound'}}}, 'model': 'original'}
        disabled = {'hooks': {'state': {'known': {'trusted_hash': 'bound', 'enabled': False}}}, 'model': 'original'}
        self.assertEqual(installer.preserve_hook_disables(baseline, disabled), disabled)
        self.assertNotIn('enabled', baseline['hooks']['state']['known'])
        for state in ({'known': {'trusted_hash': 'changed', 'enabled': False}},
                      {'unknown': {'trusted_hash': 'bound', 'enabled': False}},
                      {'known': {'trusted_hash': 'bound', 'enabled': True}},
                      {'known': {'trusted_hash': 'bound', 'enabled': 0}}):
            with self.subTest(state=state), self.assertRaises(ValueError):
                installer.preserve_hook_disables(baseline, {'hooks': {'state': state}})

    def test_update_renderer_requires_review_for_unbound_hook_state(self):
        shutil.copy2(ROOT / 'codex/scripts/install-codex.py',
                     self.fixture.repo / 'codex/scripts/install-codex.py')
        shutil.copy2(ROOT / 'scripts/generate-codex-policy.py',
                     self.fixture.repo / 'scripts/generate-codex-policy.py')
        shutil.copy2(ROOT / 'scripts/stage-home.py',
                     self.fixture.repo / 'scripts/stage-home.py')
        installer = self.import_installer(self.fixture.repo)
        canonical = '[hooks.state.known]\ntrusted_hash = "bound"\n'
        observed = canonical + 'enabled = false\n'
        scope = installer.module('renderer_test_scope', self.fixture.repo / 'codex/scripts/migration_scope.py')
        with (mock.patch.object(installer, 'effective_previous_review', return_value=None),
              mock.patch.dict(sys.modules, {'migration_scope': scope}),
              mock.patch.dict(os.environ, self.fixture.env, clear=True)):
            with self.assertRaisesRegex(ValueError, 'native hook consent requires'):
                installer.update_desktop_text(canonical, observed)

    def test_update_renderer_preserves_reviewed_leaf_hook_toggle(self):
        installer = self.import_installer(self.source_root)
        compat = installer.module('renderer_test_compat', self.source_root / 'codex/scripts/desktop_compatibility.py')
        canonical = '[hooks.state.known]\nenabled = false\ntrusted_hash = "sha256:' + 'a' * 64 + '"\n'
        scope = installer.module('renderer_test_scope', self.source_root / 'codex/scripts/migration_scope.py')
        for plugin in ('', '\n[plugins."computer-use@openai-bundled"]\nenabled = true\n'):
            observed = canonical.replace('enabled = false', 'enabled = true') + plugin
            review = {'canonical': canonical, 'observed': observed,
                      'state_dir': str(self.state), 'changes': compat.delta(canonical, observed)}
            with (self.subTest(plugin=bool(plugin)),
                  mock.patch.object(installer, 'effective_previous_review', return_value=review),
                  mock.patch.dict(sys.modules, {'migration_scope': scope}),
                  mock.patch.dict(os.environ, self.fixture.env, clear=True)):
                updated = installer.update_desktop_text(canonical, observed)
                self.assertEqual(tomllib.loads(updated), tomllib.loads(observed))
                with self.assertRaises(ValueError):
                    installer.update_desktop_text(canonical, observed.replace('a' * 64, 'b' * 64))
                if plugin:
                    with self.assertRaisesRegex(ValueError, 'Pinned Desktop plugin'):
                        installer.update_desktop_text(canonical, observed.replace(plugin,
                            plugin.replace('enabled = true', 'enabled = false')))

    def test_update_renderer_preserves_pinned_machine_computer_use_tables(self):
        installer = self.import_installer(self.source_root)
        scope = installer.module('renderer_test_scope', self.source_root / 'codex/scripts/migration_scope.py')
        canonical = '[plugins."codex-app-tools@openai-bundled"]\nenabled = true\n'
        (self.source_root / 'codex/config.toml').write_text(canonical)
        (self.source_root / 'codex/config.toml').chmod(0o600)
        plugins = {
            'computer-use@openai-bundled': {'enabled': False, 'settings': {'apps': ['example']}},
            'unified-computer-use@openai-bundled': {'enabled': True, 'settings': {'confirm': True}},
        }
        observed = GEN.toml_document({'plugins': tomllib.loads(canonical)['plugins'] | plugins})
        policy = {'schema_version': 1, 'upstream': {}, 'predecessor': None, 'desktop': [
            {'path': ['plugins', name], 'after': {'present': True, 'value': value}}
            for name, value in plugins.items()
        ]}
        pin = self.source_root / installer.MACHINE_POLICY
        with (mock.patch.dict(sys.modules, {'migration_scope': scope}),
              mock.patch.dict(os.environ, self.fixture.env, clear=True)):
            with self.assertRaisesRegex(ValueError, 'exact disabled consent marker'):
                installer.update_desktop_text(canonical, observed)
            pin.write_text(json.dumps(policy))
            updated = installer.update_desktop_text(canonical, observed)
            self.assertEqual(tomllib.loads(updated), tomllib.loads(observed))
            with self.assertRaisesRegex(ValueError, 'Pinned Desktop plugin registration changed'):
                installer.update_desktop_text(canonical, observed.replace('confirm = true', 'confirm = 1'))
            policy['desktop'][0]['after']['value']['enabled'] = 0
            pin.write_text(json.dumps(policy))
            with self.assertRaisesRegex(ValueError, 'Desktop-owned plugin registration needs an explicit enabled boolean'):
                installer.update_desktop_text(canonical, observed)
            policy['desktop'][0]['after']['value']['enabled'] = False
            policy['desktop'][0]['path'][1] = 'codex-app-tools@openai-bundled'
            pin.write_text(json.dumps(policy))
            with self.assertRaisesRegex(ValueError, 'App tools permits only an explicit enabled boolean'):
                installer.update_desktop_text(canonical, observed)

    def test_standalone_live_usage_swap_refuses_before_any_state_change(self):
        installer = self.import_installer(ROOT)
        args = SimpleNamespace(mode='machine', operation='repair-usage-directory')
        with mock.patch.object(installer.SCOPE, 'target_home') as target:
            with self.assertRaisesRegex(ValueError, 'invalidate active hook admission'):
                installer.repair_usage_directory(args)
            target.assert_not_called()

    def test_dangling_usage_repair_preserves_link_identity_and_retry_journal(self):
        import hashlib
        target = (self.runtime / 'usage-data').resolve()
        # This synthetic retired store contains no caller data.
        shutil.rmtree(target)
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        plan = json.loads((self.state / 'plan.json').read_text())
        repair_state = self.home / 'retained-repair'
        command = ('repair-usage-directory', '--home', self.home, '--mode', 'rehearsal',
            '--state-dir', repair_state, '--previous-plan-digest', digest,
            '--previous-package-digest', plan['package_digest'],
            '--previous-marker-sha256', hashlib.sha256((self.payload / 'codex/.deployment.json').read_bytes()).hexdigest(),
            '--previous-observed-config-sha256', hashlib.sha256((self.runtime / 'config.toml').read_bytes()).hexdigest())
        link_inode = (self.runtime / 'usage-data').lstat().st_ino
        managed = self.runtime / 'AGENTS.md'
        saved, metadata = managed.read_bytes(), managed.stat()
        managed.chmod(0o600)
        managed.write_bytes(saved + b'\nchanged\n')
        self.assertNotEqual(self.run_cli(*command).returncode, 0)
        self.assertFalse(repair_state.exists())
        managed.write_bytes(saved)
        managed.chmod(metadata.st_mode & 0o777)
        os.utime(managed, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        self.success(self.run_cli(*command))
        proof = json.loads((repair_state / 'proof.json').read_text())
        self.assertTrue((self.runtime / 'usage-data').is_dir())
        self.assertFalse((self.runtime / 'usage-data').is_symlink())
        self.assertEqual((repair_state / 'usage-data').lstat().st_ino, link_inode)
        self.assertFalse(target.exists(), 'The retired repository was not recreated')
        log = self.runtime / 'usage-data/synthetic-log.txt'
        log.write_text('preserve new usage data')
        # A crash after the atomic exchange may leave no completion journal.
        (repair_state / 'result.json').unlink()
        self.success(self.run_cli(*command))
        self.assertEqual(log.read_text(), 'preserve new usage data')
        managed.chmod(0o600)
        managed.write_bytes(saved + b'\nchanged again\n')
        self.assertNotEqual(self.run_cli(*command).returncode, 0)
        self.assertTrue(log.is_file())
        managed.write_bytes(saved)
        managed.chmod(metadata.st_mode & 0o777)
        os.utime(managed, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        scope = self.import_installer(ROOT).SCOPE
        self.assertEqual(scope.usage_directory_pair(self.home, proof), 'migrated')
        for key, value in (('new_directory', dict(proof['new_directory'], inode=0)),
                           ('old_link', dict(proof['old_link'], link='/unrelated')),
                           ('parents', [])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                scope.usage_directory_pair(self.home, dict(proof, **{key: value}))
        inverse = ('restore-usage-directory', *command[1:])
        target.mkdir()
        self.assertNotEqual(self.run_cli(*inverse).returncode, 0)
        self.assertTrue(log.exists())
        target.rmdir()
        self.success(self.run_cli(*inverse))
        self.assertEqual((self.runtime / 'usage-data').lstat().st_ino, link_inode)
        self.assertEqual((repair_state / 'usage-data/synthetic-log.txt').read_text(), 'preserve new usage data')
        (repair_state / 'result.json').unlink()
        self.success(self.run_cli(*inverse))
        self.success(self.operation('check', digest))
        self.success(self.run_cli(*command))
        self.assertEqual(log.read_text(), 'preserve new usage data')

    def test_selected_interpreter_survives_poisoned_path_for_apply_check_and_rollback(self):
        digest = self.success(self.prepare())['plan_digest']
        poison = self.home / 'poison-bin'
        poison.mkdir()
        marker = self.home / 'shim-executed'
        shim = poison / 'python3'
        shim.write_text('#!/bin/sh\nprintf attempted > "' + str(marker) + '"\nexit 73\n')
        shim.chmod(0o700)
        jq_shim = poison / 'jq'
        jq_shim.write_text('#!/bin/sh\nprintf attempted > "' + str(marker) + '"\nexit 75\n')
        jq_shim.chmod(0o700)
        self.env['PATH'] = str(poison) + os.pathsep + self.env['PATH']
        applied = self.operation('apply', digest)
        if applied.returncode:
            self.success(self.operation('rollback', digest))
        self.success(applied)
        self.success(self.operation('check', digest))
        self.success(self.operation('rollback', digest))
        self.assertFalse(marker.exists(), 'bootstrap executed a PATH-selected Python shim')
        self.assert_restored_snapshot(self.before)

    def test_selected_interpreter_with_spaces_does_not_shadow_other_tools(self):
        self.require_operator_toolchain()
        runtime = self.home / 'selected runtime with spaces'
        runtime.mkdir()
        interpreter = runtime / 'python3'
        interpreter.symlink_to(sys.executable)
        marker = self.home / 'sibling-git-executed'
        sibling = runtime / 'git'
        sibling.write_text('#!/bin/sh\nprintf attempted > "' + str(marker) + '"\nexit 74\n')
        sibling.chmod(0o700)

        def selected_cli(*args):
            self.require_operator_toolchain()
            return subprocess.run([str(interpreter), '-B', str(self.source_root / 'scripts/install-codex.py'),
                *map(str, args)], cwd=self.source_root, env=self.env, text=True,
                capture_output=True, timeout=120, check=False)

        self.run_cli = selected_cli
        self.test_selected_interpreter_survives_poisoned_path_for_apply_check_and_rollback()
        self.assertFalse(marker.exists(), 'selected Python directory shadowed another tool')

    def test_unavailable_explicit_bootstrap_interpreter_fails_before_projection(self):
        before = self.snapshot()
        self.fixture.env['CODEX_VALIDATION_PYTHON'] = str(self.home / 'missing interpreter')
        result = self.fixture.project('--check')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.snapshot(), before)

    def test_managed_readiness_create_reaches_gate_with_contained_receipt(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        source = self.home / 'dev/readiness-source'
        source.mkdir()
        root = self.home / '.codex/worktrees/readiness/repository'
        root.parent.mkdir(parents=True)
        for args in (['init', '-q', '--initial-branch=main', str(source)],
                     ['-C', str(source), '-c', 'user.name=Fixture', '-c',
                      'user.email=fixture@example.invalid', 'commit', '--allow-empty', '-m', 'fixture'],
                     ['-C', str(source), 'remote', 'add', 'origin', str(source)],
                     ['-C', str(source), 'update-ref', 'refs/remotes/origin/main', 'HEAD'],
                     ['-C', str(source), 'worktree', 'add', '-b', 'candidate', str(root), 'HEAD']):
            subprocess.run(['git', *args], env=self.env, check=True, capture_output=True, timeout=15)
        (root / '.tmp').mkdir()
        (root / '.tmp/scope.txt').write_text('example.py\n')
        exclude = source / '.git/info/exclude'
        exclude.write_text(exclude.read_text() + '\n/.tmp/pr-readiness.v1.json\n/.tmp/readiness.json\n')
        probe = subprocess.run(['git', 'rev-parse', 'main'], cwd=root,
                               env=self.installed_env(), text=True, capture_output=True, check=False)
        self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
        command = [sys.executable, '-B', str(self.runtime / 'scripts/pr-readiness.py'),
                   '--phase', 'create', '--remote', 'origin', '--base', 'main',
                   '--scope-file', '.tmp/scope.txt', '--receipt', '.tmp/readiness.json',
                   '--write-receipt', '--json']
        result = subprocess.run(command, cwd=root, env=self.installed_env(),
                                text=True, capture_output=True, timeout=60, check=False)
        self.assertIn(result.returncode, (1, 2), result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload['phase'], 'create')
        self.assertIn(payload['status'], ('blocked', 'fail'))
        self.assertNotIn('deployment policy scope', result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.assertTrue((root / '.tmp/readiness.json').is_file(), result.stdout + result.stderr)
        self.assertEqual(payload['repo']['root'], str(root))
        default_command = [item for item in command]
        index = default_command.index('--receipt')
        del default_command[index:index + 2]
        result = subprocess.run(default_command, cwd=root, env=self.installed_env(),
                                text=True, capture_output=True, timeout=60, check=False)
        self.assertIn(result.returncode, (1, 2), result.stdout + result.stderr)
        default_path = root / '.tmp/pr-readiness.v1.json'
        self.assertTrue(default_path.is_file(), result.stdout + result.stderr)
        check_command = [item for item in default_command if item != '--write-receipt'] + ['--check-receipt']
        checked = subprocess.run(check_command, cwd=root, env=self.installed_env(),
                                 text=True, capture_output=True, timeout=60, check=False)
        self.assertEqual(checked.returncode, 2, checked.stdout + checked.stderr)
        self.assertNotIn('resource admission', checked.stdout)
        self.assertNotIn('deployment policy scope', checked.stderr)
        saved = default_path.read_bytes()
        outside = source / 'outside-scope.txt'
        outside.write_text('preserve\n')
        alias = root / '.tmp/alias.txt'
        alias.symlink_to(outside)
        for scope in (outside, alias):
            rejected_command = list(default_command)
            rejected_command[rejected_command.index('--scope-file') + 1] = str(scope)
            rejected = subprocess.run(rejected_command, cwd=root, env=self.installed_env(),
                                      text=True, capture_output=True, timeout=60, check=False)
            self.assertEqual(rejected.returncode, 2, rejected.stdout + rejected.stderr)
            self.assertIn('resource admission failed', rejected.stdout)
            self.assertEqual(default_path.read_bytes(), saved)

    def setUp(self):
        self.fixture = PolicyFixture(self)
        self.addCleanup(self.fixture.assert_preserved, self)
        self.home = self.fixture.home
        self.state = self.home / 'installation/one'
        self.payload = self.state / 'payload'
        result = self.fixture.project()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.runtime = self.fixture.runtime
        private = self.home / 'dev/private-configs'
        private.mkdir(parents=True)
        (self.runtime / 'usage-data').rename(private / 'usage-data')
        (self.runtime / 'usage-data').symlink_to(private / 'usage-data')
        for name in ('browser', 'pets'):
            (private / name).mkdir()
            (private / name / 'preserve.json').write_text('{"local":true}')
            (self.runtime / name).symlink_to(private / name)
        recipe = json.loads((ROOT / 'tests/fixtures/governance-bindings.json').read_text())
        values = {key: value.replace('@HOME@', str(self.home)).replace(
            str(self.home / 'dev/dots'), str(self.payload)) for key, value in recipe.items()}
        values.update(self.fixture.base.marketplace_revisions)
        values['value_0007'] = str(self.runtime / 'usage-data')
        self.bindings = self.home / 'private-bindings.json'
        self.bindings.write_text(json.dumps(values))
        self.before = self.snapshot()
        self.env = {name: value for name, value in self.fixture.env.items()
                    if not name.startswith('DOTS_')}
        self.source_root = self.home / 'installation-source'
        self.prepare_source()

    def prepare_source(self):
        bundle = getattr(type(self), '_source_bundle', None)
        if bundle is None:
            self.commit_source()
            if hasattr(type(self), '_source_bundle'):
                type(self)._source_bundle = self.source_git('bundle', 'create', '-', '--branches', 'HEAD')
        else:
            self.clone_source(bundle, self.source_root)
        self.source_revision = self.source_git('rev-parse', 'HEAD').decode().strip()
        self.source_tree = self.source_git('rev-parse', f'{self.source_revision}^{{tree}}').decode().strip()

    def source_git(self, *args):
        return subprocess.run(['git', *args], cwd=self.source_root, env=self.env,
            capture_output=True, timeout=15, check=True).stdout

    def clone_source(self, bundle, destination):
        # Only immutable bundle bytes cross case boundaries. Each clone owns all its objects.
        with tempfile.TemporaryDirectory(dir=self.home) as directory:
            path = Path(directory) / 'source.bundle'
            path.write_bytes(bundle)
            subprocess.run(['git', 'clone', '-q', '--', str(path), str(destination)], cwd=self.home, env=self.env,
                capture_output=True, timeout=15, check=True)
            subprocess.run(['git', '-C', str(destination), 'remote', 'remove', 'origin'], env=self.env,
                capture_output=True, timeout=15, check=True)

    def commit_source(self):
        names = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, env=self.env,
            text=True, capture_output=True, timeout=15, check=True).stdout.split('\0')
        for name in filter(None, names):
            target = self.source_root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
            # The disposable operator checkout is private even if the CI
            # workspace uses group-writable modes. Preserve executable bits.
            target.chmod(target.stat().st_mode & 0o7755)
        subprocess.run(['git', 'init', '-q', str(self.source_root)], env=self.env,
            capture_output=True, timeout=15, check=True)
        self.source_git('add', '.')
        self.source_git('-c', 'user.name=Dots Test', '-c', 'user.email=dots-test@example.invalid',
                        'commit', '-qm', 'installation source')
        self.assertEqual(self.source_git('ls-files', '-z').decode().split('\0'), names)

    def require_operator_toolchain(self):
        if not os.path.lexists('/opt/dots-hook-tools'):
            reason = 'Installation operator tests require the separately administered protected toolchain'
            if os.environ.get('DOTS_REQUIRE_PROTECTED_TOOLCHAIN') == '1':
                self.fail(reason)
            self.skipTest(reason + '; component tests remain available without live installation')

    def run_cli(self, *args, source_pin=True):
        self.require_operator_toolchain()
        if source_pin and args and args[0] in {'prepare', 'prepare-policy-update'} and '--source-revision' not in args:
            args = (*args, '--source-revision', self.source_revision)
        return subprocess.run([*fixture_installer(self.source_root),
            *map(str, args)], cwd=self.source_root, env=self.env,
            text=True, capture_output=True, timeout=120, check=False)

    def test_operator_prerequisite_is_explicit_and_required_in_ci(self):
        entrypoints = (lambda: self.run_cli('check'),
                       lambda: self.packaged_operation('check', 'unused'),
                       self.legacy_reviewed_state,
                       self.test_selected_interpreter_with_spaces_does_not_shadow_other_tools)
        with (mock.patch('os.path.lexists', return_value=False),
              mock.patch.dict(os.environ, {'DOTS_REQUIRE_PROTECTED_TOOLCHAIN': ''})):
            for entrypoint in entrypoints:
                with self.subTest(entrypoint=entrypoint), self.assertRaisesRegex(
                        unittest.SkipTest, 'separately administered'):
                    entrypoint()
        with (mock.patch('os.path.lexists', return_value=False),
              mock.patch.dict(os.environ, {'DOTS_REQUIRE_PROTECTED_TOOLCHAIN': '1'})):
            for entrypoint in entrypoints:
                with self.subTest(entrypoint=entrypoint), self.assertRaisesRegex(
                        AssertionError, 'separately administered'):
                    entrypoint()

    def prepare(self):
        return self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--source-revision', self.source_revision)

    def test_first_install_omits_selected_project_trust_and_unset_desktop_devices(self):
        values = json.loads(self.bindings.read_text())
        omitted = values.pop('value_0046')
        retained = values['value_0045']
        values['omitted_trusted_project_bindings'] = ['value_0046']
        desktop_keys = [values.pop(slot) for slot in ('value_0130', 'value_0132')]
        for slot in ('value_0131', 'value_0133'):
            del values[slot]
        values['omitted_desktop_device_preferences'] = ['avatar', 'microphone']
        self.bindings.write_text(json.dumps(values))
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        config = tomllib.loads((self.runtime / 'config.toml').read_text())
        projects = config['projects']
        self.assertNotIn(omitted, projects)
        self.assertEqual(projects[retained], {'trust_level': 'trusted'})
        self.assertTrue(set(desktop_keys).isdisjoint(config['desktop']))
        self.success(self.operation('check', digest))
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before)

    @unittest.skipUnless(os.environ.get('DOTS_CODEX_BIN'), 'Installed CLI required for native rule validation')
    def test_first_adoption_preserves_local_rules_and_desktop_with_rollback(self):
        self.env['DOTS_CODEX_BIN'] = os.environ['DOTS_CODEX_BIN']
        path = self.runtime / 'config.toml'
        config = tomllib.loads(path.read_text()) if path.exists() else {}
        notifier = self.home / ('.codex/computer-use/Codex Computer Use.app/Contents/SharedSupport/'
                                'SkyComputerUseClient.app/Contents/MacOS/SkyComputerUseClient')
        config['notify'] = [str(notifier), 'turn-ended']
        plugin = 'unified-computer-use@openai-bundled'
        registration = {'enabled': False, 'settings': {'consent': {'enabled': False}}}
        config.setdefault('plugins', {})[plugin] = registration
        path.write_text(GEN.toml_document(config))
        rules = self.runtime / 'rules'
        if rules.is_symlink():
            rules.unlink()
        rules.mkdir(mode=0o700, exist_ok=True)
        local = rules / 'default.rules'
        valid_rule = ('prefix_rule(pattern=["tailscale", "status"], decision="allow")\n'
                      'prefix_rule(pattern=["gh", "workflow", "view"], decision="forbidden")\n')
        proof = self.home / 'first-adoption.json'
        hook = self.runtime / 'hooks.json'
        hook_digest = hashlib.sha256(hook.read_bytes()).hexdigest() if hook.exists() else None

        def prepare_adoption(state):
            proof.write_text(json.dumps({
                'source_revision': self.source_revision,
                'config_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                'hook_manifest_sha256': hook_digest, 'retire_legacy_notifier': True,
                'rules': {local.name: hashlib.sha256(local.read_bytes()).hexdigest()},
            }))
            return self.run_cli('prepare', '--mode', 'rehearsal', '--home', self.home,
                '--state-dir', state, '--bindings', self.bindings, '--first-install-adoption', proof)

        for name, raw, reason in (
            ('malformed-adoption', 'prefix_rule(', 'syntactically valid local rules'),
            ('invalid-adoption', valid_rule.replace('"allow"', '"invalid"'), 'Native Codex execpolicy rejected'),
        ):
            with self.subTest(name=name):
                local.write_text(raw)
                original = self.snapshot()
                rejected_state = self.state.with_name(name)
                rejected = prepare_adoption(rejected_state)
                self.assertNotEqual(rejected.returncode, 0)
                diagnostic = json.loads(rejected.stdout)
                self.assertEqual(diagnostic['status'], 'blocked')
                self.assertIn(reason, diagnostic['reason'])
                self.assertFalse((rejected_state / 'plan.json').exists())
                self.assert_restored_snapshot(original)

        local.write_text(valid_rule)
        before = self.snapshot()
        digest = self.success(prepare_adoption(self.state))['plan_digest']
        self.success(self.operation('apply', digest))
        installed = tomllib.loads(path.read_text())
        self.assertNotIn('notify', installed)
        self.assertEqual(installed['plugins'][plugin], registration)
        self.assertEqual((rules / 'local-adopted-default.rules').read_bytes(),
                         (self.state / 'backups/rules/default.rules').read_bytes())
        self.success(self.operation('check', digest))
        policy = subprocess.run(
            [sys.executable, '-B', str(self.runtime / 'scripts/validate-execpolicy-rules.py')],
            env=self.installed_env() | {'CODEX_BIN': self.env['DOTS_CODEX_BIN']},
            cwd=self.home / 'tmp', capture_output=True, text=True, timeout=180, check=False)
        self.assertEqual(policy.returncode, 0, policy.stdout + policy.stderr)
        self.assertIn('PASS canonical rules allow workflow view', policy.stdout)
        update = self.state.with_name('update-after-adoption')
        rejected = self.run_cli('prepare', '--home', self.home, '--state-dir', update,
            '--bindings', self.bindings, '--mode', 'rehearsal')
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Adopted local rules require a reviewed update',
                      (update / 'diagnostic.json').read_text())
        self.assertFalse((update / 'plan.json').exists())
        self.success(self.operation('check', digest))

        managed = self.state.with_name('reviewed-managed-adoption')
        bindings = self.home / 'managed-adoption-bindings.json'
        bindings.write_text(self.bindings.read_text().replace(str(self.payload), str(managed / 'payload')))
        previous_config = path.read_text()
        previous_backup = (self.state / 'backups/config.toml').read_bytes()
        adopted_rule = rules / 'local-adopted-default.rules'
        installed['notify'] = [str(notifier), 'turn-ended']
        installed['model_verbosity'] = 'high'
        installed['model_reasoning_summary'] = 'concise'
        cua = {'command': '/Applications/ChatGPT.app/Contents/MacOS/ChatGPT', 'enabled': False}
        installed.setdefault('mcp_servers', {})['cua_repl'] = cua
        path.write_text(GEN.toml_document(installed))
        managed_before = self.snapshot()
        proof.write_text(json.dumps({
            'source_revision': self.source_revision,
            'previous_plan_sha256': digest,
            'previous_config': previous_config,
            'config_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'hook_manifest_sha256': hashlib.sha256(hook.read_bytes()).hexdigest(),
            'retire_legacy_notifier': True,
            'rules': {adopted_rule.name: hashlib.sha256(adopted_rule.read_bytes()).hexdigest()},
        }))
        prepared = self.run_cli('prepare', '--mode', 'rehearsal', '--home', self.home,
            '--state-dir', managed, '--bindings', bindings, '--first-install-adoption', proof)
        diagnostic = managed / 'diagnostic.json'
        self.assertEqual(prepared.returncode, 0,
                         diagnostic.read_text() if diagnostic.exists() else prepared.stdout)
        managed_digest = self.success(prepared)['plan_digest']
        for operation in ('apply', 'check'):
            self.success(self.run_cli(operation, '--state-dir', managed, '--plan-digest', managed_digest))
        upgraded = tomllib.loads(path.read_text())
        self.assertNotIn('notify', upgraded)
        self.assertEqual(upgraded['mcp_servers']['cua_repl'], cua)
        self.assertEqual(upgraded['model_verbosity'], 'high')
        self.assertEqual(upgraded['model_reasoning_summary'], 'concise')
        self.assertEqual(upgraded['plugins'][plugin], registration)
        self.assertEqual(adopted_rule.read_text(), valid_rule)
        self.assertEqual((self.state / 'backups/config.toml').read_bytes(), previous_backup)
        self.success(self.run_cli('rollback', '--state-dir', managed, '--plan-digest', managed_digest))
        self.assert_restored_snapshot(managed_before)
        path.write_text(previous_config)
        self.success(self.operation('check', digest))
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(before)

    def test_packaged_auth_canary_admits_only_canonical_fifo_metadata(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        wrapper = self.runtime / 'scripts/run-auth-backed.sh'
        env = self.installed_env()
        env['PATH'] = '/usr/bin:/bin'

        def auth_command(*arguments):
            return subprocess.run(arguments, cwd=self.home / 'tmp', env=env,
                                  capture_output=True, text=True, timeout=20, check=False)

        help_result = auth_command('/bin/bash', str(wrapper), '--help')
        self.assertEqual(help_result.returncode, 0, help_result.stdout + help_result.stderr)

        fifo = self.runtime / '.env'
        alternate = self.home / 'alternate.env'
        os.mkfifo(fifo, 0o600)
        os.mkfifo(alternate, 0o600)
        validator = self.runtime / 'scripts/validate-auth-env-mount.py'
        cmd = [sys.executable, '-I', '-S', '-B', str(validator), '--path']
        self.assertEqual(auth_command(*cmd, str(fifo)).returncode, 0)
        rejected = auth_command(*cmd, str(alternate))
        self.assertEqual(rejected.returncode, 66, rejected.stdout + rejected.stderr)
        self.assertIn('canonical deployed auth FIFO', rejected.stderr)
        fifo.unlink()
        fifo.symlink_to(alternate)
        rejected = auth_command(*cmd, str(fifo))
        self.assertEqual(rejected.returncode, 66, rejected.stdout + rejected.stderr)
        self.assertIn('must not be a symlink', rejected.stderr)
        fifo.unlink()
        self.success(self.operation('rollback', digest))

    def test_prepare_and_apply_omit_retired_braid(self):
        (self.fixture.bin / 'braid').unlink()
        prepared = self.success(self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
                                             '--bindings', self.bindings, '--mode', 'rehearsal'))
        source = self.payload / 'codex/hooks/hooks.json'
        self.assertEqual(source.read_bytes(), (ROOT / 'codex/templates/hooks.json').read_bytes())
        self.assertNotIn(b'braid', source.read_bytes().lower())
        self.assertEqual(list(source.parent.glob('braid-*')), [])
        self.assertIsNone(self.import_installer(self.source_root).packaged_braid(self.payload))
        self.success(self.operation('apply', prepared['plan_digest']))
        self.assertEqual((self.runtime / 'hooks.json').read_bytes(), source.read_bytes())
        self.assertEqual(list((self.runtime / 'hooks').glob('braid-*')), [])
        self.success(self.operation('check', prepared['plan_digest']))

    def operation(self, operation, digest):
        return self.run_cli(operation, '--state-dir', self.state, '--plan-digest', digest)

    def installed_env(self):
        return self.env | {
            'CODEX_CONFIG_SOURCE_ROOT': str(self.payload / 'codex'),
            'CODEX_VALIDATION_PYTHON': sys.executable,
        }

    def test_snapshot_detects_new_retained_generation(self):
        before = self.snapshot()
        directory = self.runtime / '.config.toml.recovery-synthetic'
        directory.mkdir(mode=0o700)
        (directory / 'generation-fixture.toml').write_bytes(b'fixture recovery generation')
        self.assertNotEqual(self.snapshot(), before)

    def snapshot(self):
        result = {}
        for path in self.runtime.iterdir():
            if path.name.startswith('.config.toml.recovery-'):
                # Recovery generations deliberately survive managed rollback;
                # compare caller state separately and validate their boundary.
                self.assertFalse(path.is_symlink())
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)
                generations = list(path.iterdir())
                if not generations:
                    # A first publication journals a staged inode with no displaced file.
                    result[path.name] = ('retained_generation', None, None)
                    continue
                self.assertEqual(len(generations), 1)
                self.assertTrue(generations[0].name.startswith('generation-'))
                self.assertFalse(generations[0].is_symlink())
                self.assertTrue(generations[0].is_file())
                result[path.name] = ('retained_generation', generations[0].name, generations[0].read_bytes())
                continue
            if path.is_symlink():
                result[path.name] = ('link', str(path.readlink()))
            elif path.is_file():
                result[path.name] = ('file', path.read_bytes())
            elif path.is_dir():
                if path.name in {'hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'}:
                    result[path.name] = ('directory', tuple(
                        (str(child.relative_to(path)), child.read_bytes() if child.is_file() else None)
                        for child in sorted(path.rglob('*'))))
                else:
                    result[path.name] = ('directory',)
        return result

    def assert_restored_snapshot(self, expected):
        """Managed rollback preserves caller state and adds recovery material."""
        observed = self.snapshot()  # Validate and capture recovery entries too.
        for name, value in expected.items():
            if value[0] == 'retained_generation':
                self.assertEqual(observed.get(name), value, 'Existing recovery material changed during rollback')
        def caller_state(snapshot):
            return {name: value for name, value in snapshot.items()
                    if value[0] != 'retained_generation'}
        self.assertEqual(caller_state(observed), caller_state(expected))

    def success(self, result):
        details = ''.join(path.read_text() for path in self.state.glob('*diagnostic.json')) if result.returncode else ''
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + details)
        return json.loads(result.stdout)

    def test_desktop_repair_requires_repaired_bytes_before_review(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        spec = importlib.util.spec_from_file_location(
            'packaged_seven', self.payload / 'codex/scripts/desktop_compatibility.py')
        compat = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(compat)
        path = self.runtime / 'config.toml'
        installed = path.read_text()
        changes = []
        for keys, present, value in (
            (['sandbox_mode'], True, 'workspace-write'),
            (['sandbox_workspace_write'], True, {'network_access': True}),
            (['desktop', 'appearanceDarkChromeTheme'], False, None),
            (['desktop', 'appearanceDarkCodeThemeId'], True, 'codex'),
            (['desktop', 'autoArchiveAfterDays'], True, 7),
            (['plugins', 'codex-app-tools@openai-bundled'], True, {'enabled': True}),
        ):
            after = {'present': present}
            if present:
                after['value'] = value
            changes.append({'path': keys, 'after': after})
        observed = compat.overlay(installed, changes)
        path.write_text(observed)
        records = {name: (self.state / name).read_bytes()
                   for name in ('plan.json', 'result.json', 'backups/config.toml')}
        self.assertNotEqual(self.operation('prepare-desktop-review', digest).returncode, 0)
        proposal = compat.repair_candidate(installed, observed)
        self.assertEqual(path.read_text(), observed)
        path.write_text(proposal['candidate'])  # This fixture home is disposable.
        review = self.success(self.operation('prepare-desktop-review', digest))
        pin = review['review_sha256']
        self.success(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', pin))
        self.assertNotEqual(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', '0' * 64).returncode, 0)
        self.success(self.run_cli('rollback', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', pin))
        restored = tomllib.loads(path.read_text())
        self.assertEqual(restored['desktop']['autoArchiveAfterDays'], 7)
        self.assertEqual(restored['plugins']['codex-app-tools@openai-bundled'], {'enabled': True})
        self.assertNotIn('multi_agent', restored['features'])
        self.assertIs(restored['features']['multi_agent_v2']['enabled'], True)
        self.assertNotIn('sandbox_mode', restored)
        for name in ('plan.json', 'backups/config.toml'):
            self.assertEqual((self.state / name).read_bytes(), records[name])

    def test_preseeded_hook_consent_binding_is_rejected(self):
        bindings = json.loads(self.bindings.read_text())
        bindings['value_0082'] = str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        bindings['value_0083'] = 'sha256:' + 'a' * 64
        self.bindings.write_text(json.dumps(bindings))
        self.assertNotEqual(self.prepare().returncode, 0)
        self.assertEqual(self.snapshot(), self.before)

    def test_post_install_native_consent_is_pinned_and_never_silently_revoked(self):
        self.check_native_consent_lifecycle()

    def test_complete_native_revocation_can_be_explicitly_reviewed(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        path = self.runtime / 'config.toml'
        data = tomllib.loads(path.read_text())
        data['hooks'] = {'state': {}}
        path.write_text(GEN.toml_document(data))
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        proposal = self.success(self.operation('prepare-desktop-review', digest))
        self.assertEqual(proposal['changed_paths'], [['hooks', 'state']])
        arguments = ('--state-dir', self.state, '--plan-digest', digest,
                     '--desktop-review-sha256', proposal['review_sha256'])
        self.success(self.run_cli('check', *arguments))
        self.success(self.run_cli('rollback', *arguments))
        self.assertEqual(tomllib.loads(path.read_text())['hooks']['state'], {})

    def test_native_consent_can_be_reviewed_again_on_the_same_installation(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        path = self.runtime / 'config.toml'
        data = tomllib.loads(path.read_text())
        key = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        data['hooks'] = {'state': {key: {'trusted_hash': 'sha256:' + 'a' * 64}}}
        path.write_text(GEN.toml_document(data))
        first = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        original_proposal = (self.state / 'desktop-review.json').read_bytes()
        self.assertEqual(self.success(self.operation('prepare-desktop-review', digest))['review_sha256'], first)
        self.assertEqual(list(self.state.glob('desktop-review*.json')), [self.state / 'desktop-review.json'])
        self.success(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', first))
        data['hooks']['state'] = {}
        path.write_text(GEN.toml_document(data))
        revoked = path.read_bytes()
        second = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        self.assertNotEqual(first, second)
        addressed = self.state / f'desktop-review-{second}.json'
        published = addressed.stat()
        self.assertEqual(self.success(self.operation('prepare-desktop-review', digest))['review_sha256'], second)
        self.assertEqual(addressed.stat().st_ino, published.st_ino)
        self.assertEqual((self.state / 'desktop-review.json').read_bytes(), original_proposal)
        arguments = ('--state-dir', self.state, '--plan-digest', digest,
                     '--desktop-review-sha256', second)
        self.success(self.run_cli('check', *arguments))
        self.assertNotEqual(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', first).returncode, 0)
        self.assertEqual(path.read_bytes(), revoked)
        self.success(self.run_cli('rollback', *arguments))
        self.assertEqual(tomllib.loads(path.read_text())['hooks']['state'], {})
        self.assertEqual((self.state / 'desktop-review.json').read_bytes(), original_proposal)

    def test_review_publication_leaves_concurrent_proposal_untouched(self):
        installer = self.import_installer(ROOT)
        target = self.home / f'desktop-review-{"a" * 64}.json'
        raw = b'complete proposal'
        sync = os.fsync

        def finish_staging(fd):
            self.assertFalse(target.exists())
            self.assertEqual(os.fstat(fd).st_mode & 0o777, 0o600)
            sync(fd)
            with target.open('xb') as stream:
                stream.write(b'concurrent proposal')

        with mock.patch.object(installer.os, 'fsync', side_effect=finish_staging):
            installer.publish_desktop_review(target, raw)
        self.assertEqual(target.read_bytes(), b'concurrent proposal')
        self.assertEqual(list(self.home.glob('.desktop-review-*')), [])

    def test_digest_named_pending_review_blocks_both_repair_helpers(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        before = config.read_bytes()
        pending = self.state / ('desktop-review-' + 'a' * 64 + '.json')
        self.assertFalse((self.state / 'desktop-review.json').exists())
        for name in ('repair-runtime-config-drift.py', 'scrub-computer-use-config.py'):
            command = [sys.executable, '-B', str(self.payload / 'codex/scripts' / name),
                '--config-path', str(config), '--repair', '--json']
            allowed = subprocess.run(command, cwd=self.payload,
                env=self.installed_env(), capture_output=True, text=True, timeout=30, check=False)
            self.success(allowed)
            pending.write_text('{}')
            result = subprocess.run(command, cwd=self.payload,
                env=self.installed_env(), capture_output=True, text=True, timeout=30, check=False)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(config.read_bytes(), before)
            pending.unlink()

    def test_proposal_scan_errors_block_both_repair_helpers(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        before = config.read_bytes()
        child = '''import importlib.util,os,sys
from pathlib import Path
script = Path(sys.argv[1]); sys.path.insert(0, str(script.parent))
spec = importlib.util.spec_from_file_location("blocked_scan", script)
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
scan = os.scandir
blocked_state = Path(sys.argv[3])
def denied(path):
    if Path(path) == blocked_state:
        raise PermissionError("synthetic unreadable proposal directory")
    return scan(path)
os.scandir = denied
sys.argv = [str(script), "--config-path", sys.argv[2], "--repair", "--json"]
raise SystemExit(module.main())
'''
        for name in ('repair-runtime-config-drift.py', 'scrub-computer-use-config.py'):
            with self.subTest(helper=name):
                result = subprocess.run([sys.executable, '-B', '-c', child,
                    str(self.payload / 'codex/scripts' / name), str(config), str(self.state)],
                    cwd=self.payload, env=self.installed_env(), capture_output=True,
                    text=True, timeout=30, check=False)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)['status'], 'blocked')
                self.assertEqual(config.read_bytes(), before)

    def test_oversized_desktop_review_leaves_no_proposal_and_can_retry(self):
        path = self.runtime / 'config.toml'
        path.unlink()
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        data = tomllib.loads(path.read_text())
        key = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        data['hooks'] = {'state': {key: {'trusted_hash': 'sha256:' + 'a' * 64}}}
        valid = GEN.toml_document(data)
        path.write_text(valid + '\n#' + 'x' * (2 * 1024 * 1024) + '\n')
        before = path.read_bytes()
        self.assertNotEqual(self.operation('prepare-desktop-review', digest).returncode, 0)
        self.assertEqual(list(self.state.glob('desktop-review*.json')), [])
        self.assertEqual(path.read_bytes(), before)
        path.write_text(valid)
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        self.success(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', pin))

    def test_first_install_native_consent_without_previous_config(self):
        (self.runtime / 'config.toml').unlink()
        self.before = self.snapshot()
        self.check_native_consent_lifecycle()
        restored = tomllib.loads((self.runtime / 'config.toml').read_text())
        self.assertEqual(set(restored), {'hooks'})
        self.assertFalse((self.state / 'backups/config.toml').exists())

    def test_absent_baseline_rollback_records_open_writer_generation(self):
        config = self.runtime / 'config.toml'
        config.unlink()
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        installed = config.read_bytes()
        with config.open('ab') as writer:
            rolled = self.success(self.operation('rollback', digest))
            retained = Path(rolled['rollback_retained_generation_path'])
            self.assertEqual(retained.read_bytes(), installed)
            writer.write(b'\n# late absent-baseline writer\n')
            writer.flush()
        self.assertFalse(config.exists())
        self.assertTrue(retained.read_bytes().endswith(b'# late absent-baseline writer\n'))
        repeated = self.success(self.operation('rollback', digest))
        self.assertTrue(repeated['rollback_retained_generation_changed'])
        self.assertEqual(repeated['rollback_retained_generation_path'], str(retained))
        self.assertFalse(config.exists())
        retained.chmod(0o644)
        for contents in (installed, installed + b'late edit'):
            retained.write_bytes(contents)
            refused = self.packaged_operation('rollback', digest)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('Managed copy conflict preserved', refused.stdout)
        retained.chmod(0o600)
        replacement = self.home / 'foreign-config.toml'
        replacement.write_bytes(retained.read_bytes())
        replacement.replace(retained)
        refused = self.packaged_operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Managed copy conflict preserved', refused.stdout)
        self.assertFalse(config.exists())

        journal = self.state / 'rollback-copy-publication-config.toml.json'
        journal.unlink()
        retained.unlink()
        refused = self.packaged_operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Missing config rollback journal', refused.stdout)
        self.assertFalse(config.exists())

        receipt = self.state / 'result.json'
        record = json.loads(receipt.read_bytes())
        del record['rollback_retained_generation_path']
        self.assertIn('config.toml', record['inverse_copies'])
        receipt.write_text(json.dumps(record))
        refused = self.packaged_operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Missing managed copy journal', refused.stdout)
        self.assertFalse(config.exists())

    def test_applied_config_exchange_requires_both_recovery_fields(self):
        (self.runtime / 'config.toml').unlink()
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        receipt = self.state / 'result.json'
        original = receipt.read_bytes()
        fields = ('retained_generation_path', 'staged_config_identity')
        installer = self.import_installer(self.payload)
        plan = json.loads((self.state / 'plan.json').read_bytes())
        for missing in ((fields[0],), (fields[1],), fields):
            with self.subTest(missing=missing):
                record = json.loads(original)
                for field in missing:
                    del record[field]
                receipt.write_text(json.dumps(record))
                if missing == fields:
                    # Historical receipts remain readable for inspection.
                    self.assertEqual(installer.load_result(self.state, plan), record)
                for action in ('check', 'rollback'):
                    refused = self.packaged_operation(action, digest)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertRegex(refused.stdout, 'Applied config exchange lacks|Invalid staged config')
        receipt.write_bytes(original)
        self.success(self.operation('rollback', digest))

    def test_preserving_rollback_retains_open_native_writer_and_retry_path(self):
        config = self.runtime / 'config.toml'
        config.unlink()
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        data = tomllib.loads(config.read_text())
        key = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        data['hooks'] = {'state': {key: {'trusted_hash': 'sha256:' + 'a' * 64}}}
        config.write_text(GEN.toml_document(data))
        observed = config.read_bytes()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        arguments = ('rollback', '--state-dir', self.state, '--plan-digest', digest,
                     '--desktop-review-sha256', pin)
        with config.open('ab') as writer:
            rolled = self.success(self.run_cli(*arguments))
            retained = Path(rolled['rollback_retained_generation_path'])
            self.assertEqual(retained.read_bytes(), observed)
            writer.write(b'\n# late native rollback writer\n')
            writer.flush()
        self.assertTrue(retained.read_bytes().endswith(b'# late native rollback writer\n'))
        self.assertEqual(set(tomllib.loads(config.read_text())), {'hooks'})
        receipt = self.state / ('desktop-' + pin + '-result.json')
        saved = receipt.read_bytes()
        invalid = json.loads(saved)
        invalid['rollback_retained_generation_path'] = str(self.home / 'outside.toml')
        receipt.write_text(json.dumps(invalid))
        current = config.read_bytes()
        self.assertNotEqual(self.run_cli(*arguments).returncode, 0)
        self.assertEqual(config.read_bytes(), current)
        receipt.write_bytes(saved)
        retried = self.success(self.run_cli(*arguments))
        self.assertTrue(retried['rollback_retained_generation_changed'])
        self.assertEqual(receipt.read_bytes(), saved)
        self.assertEqual(retried['rollback_retained_generation_path'], str(retained))
        self.assertEqual(config.read_bytes(), current)

    def test_absent_config_review_rejects_empty_and_non_consent_deltas(self):
        path = self.runtime / 'config.toml'
        path.unlink()
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        installed = path.read_bytes()
        self.assertNotEqual(self.operation('prepare-desktop-review', digest).returncode, 0)
        self.assertFalse((self.state / 'desktop-review.json').exists())
        data = tomllib.loads(path.read_text())
        data.setdefault('desktop', {})['selected-avatar-id'] = 'independent-avatar'
        path.write_text(GEN.toml_document(data))
        observed = path.read_bytes()
        self.assertNotEqual(self.operation('prepare-desktop-review', digest).returncode, 0)
        self.assertEqual(path.read_bytes(), observed)
        self.assertFalse((self.state / 'desktop-review.json').exists())
        path.write_bytes(installed)
        self.success(self.operation('rollback', digest))
        self.assertFalse(path.exists())

    def test_empty_file_baseline_allows_reviewed_desktop_preference(self):
        path = self.runtime / 'config.toml'
        path.write_text('')
        self.before = self.snapshot()
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        data = tomllib.loads(path.read_text())
        data.setdefault('desktop', {})['selected-avatar-id'] = 'independent-avatar'
        path.write_text(GEN.toml_document(data))
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        arguments = ('--state-dir', self.state, '--plan-digest', digest,
                     '--desktop-review-sha256', pin)
        self.success(self.run_cli('check', *arguments))
        self.success(self.run_cli('rollback', *arguments))
        self.assertEqual(tomllib.loads(path.read_text()),
                         {'desktop': {'selected-avatar-id': 'independent-avatar'}})

    def test_native_consent_survives_reviewed_update_and_rollback(self):
        self.check_reviewed_native_update()

    def test_incremental_native_consent_review_after_reviewed_update(self):
        path = self.runtime / 'config.toml'
        first_digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first_digest))
        data = tomllib.loads(path.read_text())
        previous = {'user:' + str(self.runtime / 'hooks.json') + ':stop:0:0':
                    {'trusted_hash': 'sha256:' + 'a' * 64}}
        data['hooks'] = {'state': previous}
        path.write_text(GEN.toml_document(data))
        pin = self.success(self.operation('prepare-desktop-review', first_digest))['review_sha256']
        self.second_installation()
        digest = self.success(self.run_cli('prepare', '--home', self.home,
            '--state-dir', self.state, '--bindings', self.bindings,
            '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--previous-desktop-review-sha256', pin))['plan_digest']
        self.success(self.operation('apply', digest))
        data = tomllib.loads(path.read_text())
        key = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        expected = previous | {key: {'trusted_hash': 'sha256:' + 'b' * 64}}
        data['hooks']['state'] = expected
        path.write_text(GEN.toml_document(data))
        proposal = self.success(self.operation('prepare-desktop-review', digest))
        arguments = ('--state-dir', self.state, '--plan-digest', digest,
                     '--desktop-review-sha256', proposal['review_sha256'])
        self.success(self.run_cli('check', *arguments))
        second_state, second_payload = self.state, self.payload
        self.state = self.home / 'installation/three'
        self.payload = self.state / 'payload'
        values = json.loads(self.bindings.read_text())
        self.bindings.write_text(json.dumps({key: value.replace(str(second_payload), str(self.payload))
                                            for key, value in values.items()}))
        third = self.success(self.run_cli('prepare', '--home', self.home,
            '--state-dir', self.state, '--bindings', self.bindings,
            '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--previous-desktop-review-sha256', proposal['review_sha256']))['plan_digest']
        self.success(self.operation('apply', third))
        self.success(self.operation('check', third))
        self.assertEqual(tomllib.loads(path.read_text())['hooks']['state'], expected)
        self.success(self.operation('rollback', third))
        self.state, self.payload = second_state, second_payload
        self.success(self.run_cli('rollback', *arguments))
        self.assertEqual(tomllib.loads(path.read_text())['hooks']['state'], expected)

    def test_complete_revocation_of_updated_consent_survives_reviewed_rollback(self):
        self.check_reviewed_native_update(revoke=True)

    def test_complete_revocation_survives_subsequent_update(self):
        self.check_reviewed_native_update(revoke=True, next_update=True)

    def test_omitted_native_state_revocation_survives_subsequent_update(self):
        self.check_reviewed_native_update(revoke=True, next_update=True, omit=True)

    def test_updated_native_consent_blocks_drift_repair_without_writes(self):
        self.check_reviewed_native_update(repair_drift=True)

    def test_fresh_native_consent_after_complete_revocation_is_reviewed(self):
        self.check_reviewed_native_update(revoke=True, next_update=True, renew=True)

    def check_reviewed_native_update(self, *, revoke=False, next_update=False, renew=False,
                                    omit=False, repair_drift=False):
        first_digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first_digest))
        path = self.runtime / 'config.toml'
        data = tomllib.loads(path.read_text())
        key = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        consent = {key: {'enabled': True, 'trusted_hash': 'sha256:' + 'a' * 64}}
        data['hooks'] = {'state': consent}
        path.write_text(GEN.toml_document(data))
        observed = path.read_bytes()
        pin = self.success(self.operation('prepare-desktop-review', first_digest))['review_sha256']
        first_state, first_payload = self.state, self.payload
        self.second_installation()
        next_digest = self.success(self.run_cli('prepare', '--home', self.home,
            '--state-dir', self.state, '--bindings', self.bindings,
            '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--previous-desktop-review-sha256', pin))['plan_digest']
        self.success(self.operation('apply', next_digest))
        self.success(self.operation('check', next_digest))
        self.assertEqual(tomllib.loads(path.read_text())['hooks']['state'], consent)
        if repair_drift:
            clean = path.read_bytes()
            identity = path.stat().st_ino
            backup = self.home / 'tmp/native-repair-backup.toml'
            command = [sys.executable, '-B',
                str(self.payload / 'codex/scripts/repair-runtime-config-drift.py'),
                '--config-path', str(path), '--repair', '--json', '--backup-path', str(backup)]
            correct = subprocess.run(command, env=self.installed_env(), cwd=self.payload,
                capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(correct.returncode, 0, correct.stdout + correct.stderr)
            self.assertEqual(path.read_bytes(), clean)
            self.assertEqual(path.stat().st_ino, identity)
            changed = tomllib.loads(path.read_text())
            changed['approval_policy'] = 'never'
            path.write_text(GEN.toml_document(changed))
            drifted = path.read_bytes()
            rejected = subprocess.run(command, env=self.installed_env(), cwd=self.payload,
                capture_output=True, text=True, timeout=60, check=False)
            self.assertNotEqual(rejected.returncode, 0, rejected.stdout + rejected.stderr)
            self.assertIn('native_hook_consent_preservation_required', rejected.stdout)
            self.assertEqual(path.read_bytes(), drifted)
            self.assertFalse(backup.exists())
            path.write_bytes(clean)
        if revoke:
            updated = tomllib.loads(path.read_text())
            if omit:
                updated['hooks'].pop('state')
            else:
                updated['hooks']['state'] = {}
            path.write_text(GEN.toml_document(updated))
            revoked_pin = self.success(self.operation('prepare-desktop-review', next_digest))['review_sha256']
            args = ('--state-dir', self.state, '--plan-digest', next_digest,
                    '--desktop-review-sha256', revoked_pin)
            self.success(self.run_cli('check', *args))
            if next_update:
                second_state, second_payload = self.state, self.payload
                self.state = self.home / 'installation/three'
                self.payload = self.state / 'payload'
                values = json.loads(self.bindings.read_text())
                self.bindings.write_text(json.dumps({key: value.replace(str(second_payload), str(self.payload))
                                                    for key, value in values.items()}))
                third_digest = self.success(self.run_cli('prepare', '--home', self.home,
                    '--state-dir', self.state, '--bindings', self.bindings,
                    '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
                    '--previous-desktop-review-sha256', revoked_pin))['plan_digest']
                self.success(self.operation('apply', third_digest))
                self.success(self.operation('check', third_digest))
                self.assertEqual(tomllib.loads(path.read_text()).get('hooks', {}).get('state'),
                                 None if omit else {})
                if renew:
                    fresh = {key: {'enabled': True, 'trusted_hash': 'sha256:' + 'b' * 64}}
                    updated = tomllib.loads(path.read_text())
                    updated['hooks']['state'] = fresh
                    path.write_text(GEN.toml_document(updated))
                    self.assertNotEqual(self.operation('check', third_digest).returncode, 0)
                    fresh_pin = self.success(self.operation('prepare-desktop-review', third_digest))['review_sha256']
                    fresh_args = ('--state-dir', self.state, '--plan-digest', third_digest,
                                  '--desktop-review-sha256', fresh_pin)
                    self.success(self.run_cli('check', *fresh_args))
                    self.success(self.run_cli('rollback', *fresh_args))
                    self.assertEqual(tomllib.loads(path.read_text())['hooks']['state'], fresh)
                    return
                self.success(self.operation('rollback', third_digest))
                self.assertEqual(tomllib.loads(path.read_text()).get('hooks', {}).get('state'),
                                 None if omit else {})
                self.state, self.payload = second_state, second_payload
            self.success(self.run_cli('rollback', *args))
            self.assertEqual(tomllib.loads(path.read_text()).get('hooks', {}).get('state'),
                             None if omit else {})
            return
        self.success(self.operation('rollback', next_digest))
        self.assertEqual(path.read_bytes(), observed)
        self.state, self.payload = first_state, first_payload
        self.success(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', first_digest, '--desktop-review-sha256', pin))

    def check_native_consent_lifecycle(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        path = self.runtime / 'config.toml'
        data = tomllib.loads(path.read_text())
        key = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        data['hooks'] = {'state': {key: {'enabled': True, 'trusted_hash': 'sha256:' + 'a' * 64}}}
        path.write_text(GEN.toml_document(data))
        observed = path.read_bytes()
        records = {name: ((self.state / name).read_bytes() if (self.state / name).exists() else None)
                   for name in ('plan.json', 'result.json', 'backups/config.toml')}
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        for mode in ('--check', '--repair'):
            projection = subprocess.run(['bash', str(self.payload / 'scripts/link-configs.sh'),
                mode, '--scope', 'codex', '--codex-home', str(self.runtime)],
                env=self.installed_env(), cwd=self.payload, text=True, capture_output=True,
                timeout=60, check=False)
            self.assertNotEqual(projection.returncode, 0, projection.stdout + projection.stderr)
            self.assertEqual(path.read_bytes(), observed)
        proposal = self.success(self.operation('prepare-desktop-review', digest))
        self.assertEqual(proposal['changed_paths'], [['hooks', 'state']])
        pin = proposal['review_sha256']
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        arguments = ('--state-dir', self.state, '--plan-digest', digest,
                     '--desktop-review-sha256', pin)
        self.success(self.run_cli('check', *arguments))
        path.write_bytes(observed.replace(b'a' * 64, b'b' * 64))
        changed = path.read_bytes()
        self.assertNotEqual(self.run_cli('check', *arguments).returncode, 0)
        self.assertEqual(path.read_bytes(), changed)
        path.write_bytes(observed)
        self.success(self.run_cli('check', *arguments))
        self.success(self.run_cli('rollback', *arguments))
        self.assertEqual(tomllib.loads(path.read_text())['hooks']['state'], data['hooks']['state'])
        for name in ('plan.json', 'result.json', 'backups/config.toml'):
            actual = (self.state / name).read_bytes() if (self.state / name).exists() else None
            self.assertEqual(actual, records[name])

    def desktop_restart(self):
        path = self.runtime / 'config.toml'
        data = tomllib.loads(path.read_text())
        data['notify'] = [str(self.home / 'app/notify'), 'done']
        data['mcp_servers']['node_repl'] = {
            'command': str(self.home / 'app/node'), 'args': [],
            'env': {'CODEX_HOME': str(self.runtime), 'TRUSTED_SERVICES': 'synthetic'}}
        data['desktop']['selected-avatar-id'] = 'synthetic-new-avatar'
        data['marketplaces']['openai-bundled'].pop('last_updated', None)
        for name in ('computer-use', 'unified-computer-use', 'computer-history'):
            data['plugins'][name + '@openai-bundled'] = {'enabled': True}
        path.write_text(GEN.toml_document(data))
        return path.read_bytes()

    def test_reviewed_desktop_restart_check_and_preserving_rollback(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        receipt = (self.state / 'result.json').read_bytes()
        backup = (self.state / 'backups/config.toml').read_bytes()
        observed = self.desktop_restart()
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        proposal = self.success(self.operation('prepare-desktop-review', digest))
        pin = proposal['review_sha256']
        self.assertEqual(proposal['status'], 'proposal_only')
        # A proposal alone cannot clear the normal gate.
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        check = ('check', '--state-dir', self.state, '--plan-digest', digest, '--desktop-review-sha256', pin)
        self.success(self.run_cli(*check))
        slot = Path(json.loads(receipt)['retained_generation_path'])
        original = self.home / 'retained-original.toml'
        slot.rename(original)
        shutil.copy2(original, slot)
        self.assertNotEqual(self.run_cli(*check).returncode, 0)
        self.assertIn('Retained runtime configuration differs', (self.state / 'diagnostic.json').read_text())
        before_refusal = self.snapshot()
        rollback = ('rollback', '--state-dir', self.state, '--plan-digest', digest, '--desktop-review-sha256', pin)
        self.assertNotEqual(self.run_cli(*rollback).returncode, 0)
        self.assertIn('Retained runtime configuration differs', (self.state / 'diagnostic.json').read_text())
        self.assertEqual(self.snapshot(), before_refusal)
        original.replace(slot)
        self.success(self.run_cli(*check))
        env = self.installed_env() | {'DOTS_DESKTOP_REVIEW_STATE': str(self.state),
                                     'DOTS_DESKTOP_REVIEW_SHA256': pin}
        repair = subprocess.run([sys.executable, '-B', str(self.payload / 'codex/scripts/repair-runtime-config-drift.py'),
            '--config-path', str(self.runtime / 'config.toml'), '--repair', '--json'],
            env=env, cwd=self.payload, capture_output=True, text=True, timeout=30, check=False)
        self.assertNotEqual(repair.returncode, 0)
        self.assertEqual((self.runtime / 'config.toml').read_bytes(), observed)
        # SessionStart invokes ordinary repair without temporary review flags.
        # Neither that route nor the historical scrubber may erase Desktop.
        for script in ('repair-runtime-config-drift.py', 'scrub-computer-use-config.py'):
            ordinary = subprocess.run([sys.executable, '-B', str(self.payload / 'codex/scripts' / script),
                '--config-path', str(self.runtime / 'config.toml'), '--repair', '--json'],
                env=self.installed_env(), cwd=self.payload,
                capture_output=True, text=True, timeout=30, check=False)
            self.assertNotEqual(ordinary.returncode, 0, ordinary.stdout + ordinary.stderr)
            self.assertEqual((self.runtime / 'config.toml').read_bytes(), observed)
        self.assertNotEqual(self.operation('rollback', digest).returncode, 0)
        args = ('rollback', '--state-dir', self.state, '--plan-digest', digest,
                '--desktop-review-sha256', pin)
        self.success(self.run_cli(*args))
        restored = self.snapshot()
        for name, value in self.before.items():
            if name != 'config.toml':
                self.assertEqual(restored[name], value)
        expected = tomllib.loads(backup.decode())
        actual = tomllib.loads((self.runtime / 'config.toml').read_text())
        for key in ('approval_policy', 'permissions', 'hooks', 'default_permissions'):
            self.assertEqual(actual.get(key), expected.get(key))
        self.assertEqual(actual['mcp_servers']['node_repl']['command'], str(self.home / 'app/node'))
        self.assertEqual(actual['notify'], [str(self.home / 'app/notify'), 'done'])
        self.assertEqual((self.state / 'result.json').read_bytes(), receipt)
        self.assertEqual((self.state / 'backups/config.toml').read_bytes(), backup)
        self.success(self.run_cli(*args))

    def test_desktop_review_rejects_new_policy_or_changed_executable(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        observed = self.desktop_restart()
        config = self.runtime / 'config.toml'
        config.write_bytes(observed.replace(b'approval_policy = "on-request"', b'approval_policy = "never"'))
        self.assertNotEqual(self.operation('prepare-desktop-review', digest).returncode, 0)
        self.assertFalse((self.state / 'desktop-review.json').exists())
        config.write_bytes(observed)
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        config.write_bytes(observed.replace(b'/app/node', b'/app/unreviewed'))
        before = self.snapshot()
        for action in ('check', 'rollback'):
            result = self.run_cli(action, '--state-dir', self.state, '--plan-digest', digest,
                                  '--desktop-review-sha256', pin)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.snapshot(), before)
        config.write_bytes(observed)
        review = self.state / 'desktop-review.json'
        review.write_bytes(review.read_bytes() + b' ')
        self.assertNotEqual(self.run_cli('check', '--state-dir', self.state, '--plan-digest', digest,
                            '--desktop-review-sha256', pin).returncode, 0)

    def test_desktop_rollback_retry_and_concurrent_edit_preservation(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        # Unknown changes on any other target must block before restoration.
        target = self.runtime / 'AGENTS.md'
        original = target.read_bytes()
        target.chmod(0o600)
        target.write_text('concurrent operator change\n')
        current = self.snapshot()
        args = ('rollback', '--state-dir', self.state, '--plan-digest', digest,
                '--desktop-review-sha256', pin)
        self.assertNotEqual(self.run_cli(*args).returncode, 0)
        self.assertEqual(self.snapshot(), current)
        target.write_bytes(original)
        target.chmod(0o400)
        installer = self.import_installer(self.payload)
        load_module = installer.module
        exchanges = []

        def interrupt(name, path):
            result = load_module(name, path)
            if name == 'restoration_exchange':
                exchange = result._exchange_paths

                def fail_after_exchange(staged, destination):
                    exchange(staged, destination)
                    exchanges.append(destination)
                    raise OSError('synthetic interrupted restoration')

                result._exchange_paths = fail_after_exchange
            return result

        with mock.patch.dict(os.environ, self.installed_env(), clear=True):
            with mock.patch.object(sys, 'path', [str(self.payload / 'codex/scripts'), *sys.path]), \
                    mock.patch.object(installer, 'module', side_effect=interrupt), \
                    mock.patch.dict(sys.modules):
                sys.modules.pop('migration_scope', None)
                with self.assertRaisesRegex(OSError, 'synthetic interrupted'):
                    installer.restore(self.state, digest, pin)
        self.assertEqual(len(exchanges), 1)
        self.success(self.run_cli(*args))
        self.assertIn('node_repl', tomllib.loads((self.runtime / 'config.toml').read_text())['mcp_servers'])

    def test_partial_desktop_registration_requires_review_before_repair(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        installed = config.read_bytes()
        for kind in ('history', 'notify', 'computer-use'):
            with self.subTest(kind=kind):
                data = tomllib.loads(installed.decode())
                if kind == 'history':
                    data['plugins']['computer-history@openai-bundled'] = {'enabled': True}
                elif kind == 'notify':
                    data['notify'] = [str(self.home / 'app/desktop-notify'), 'done']
                else:
                    data['plugins']['computer-use@openai-bundled'] = {'enabled': True}
                config.write_text(GEN.toml_document(data))
                observed = config.read_bytes()
                result = subprocess.run([sys.executable, '-B',
                    str(self.payload / 'codex/scripts/repair-runtime-config-drift.py'),
                    '--config-path', str(config), '--repair', '--json'],
                    env=self.installed_env(), cwd=self.payload,
                    capture_output=True, text=True, timeout=30, check=False)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(config.read_bytes(), observed)

    def test_initial_prepare_cannot_discard_independent_desktop_registration(self):
        config = self.runtime / 'config.toml'
        data = tomllib.loads(config.read_text())
        data['plugins']['computer-history@openai-bundled'] = {'enabled': True}
        config.write_text(GEN.toml_document(data))
        before = self.snapshot()
        self.assertNotEqual(self.prepare().returncode, 0)
        self.assertEqual(self.snapshot(), before)

    def test_metadata_only_proposal_also_blocks_ordinary_repair(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        data = tomllib.loads(config.read_text())
        data['desktop']['selected-avatar-id'] = 'independent-avatar-change'
        config.write_text(GEN.toml_document(data))
        observed = config.read_bytes()
        self.success(self.operation('prepare-desktop-review', digest))
        for script in ('repair-runtime-config-drift.py', 'scrub-computer-use-config.py'):
            result = subprocess.run([sys.executable, '-B', str(self.payload / 'codex/scripts' / script),
                '--config-path', str(config), '--repair', '--json'],
                env=self.installed_env(), cwd=self.payload,
                capture_output=True, text=True, timeout=30, check=False)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(config.read_bytes(), observed)

    def helper_overlay_fixture(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        installer = self.import_installer(self.source_root)
        package = installer.read_json(self.payload / 'codex/.deployment.json')
        runtime = self.runtime

        def record(path):
            description = installer.describe(path)
            info = path.lstat() if description['kind'] != 'absent' else None
            identity = [info.st_dev, info.st_ino, info.st_mode & 0o7777] if info else None
            return {'description': description, 'identity': identity}

        parked = self.state / '.copy-helper'
        parked.mkdir()
        (parked / 'reference').write_text('previous fixture marker')
        shutil.copytree(runtime / 'scripts', parked / 'scripts')
        capsule = self.state / 'recovery/source'
        capsule.mkdir(parents=True)
        (capsule / 'fixture.py').write_text('# pinned fixture capsule\n')
        (capsule / 'fixture.py').chmod(0o400)
        capsule.chmod(0o500)
        observed_device = (runtime / '.dots-package.json').lstat().st_dev
        recorded_device = observed_device + 1

        def recorded(path):
            result = record(path)
            if result['identity']:
                result['identity'][0] = recorded_device
            if 'device' in result['description']:
                result['description']['device'] = recorded_device
            return result

        proof = {
            'schema_version': 'dots-helper-update/v1', 'mode': 'rehearsal',
            'home': str(self.home), 'state_dir': str(self.state),
            'package_sha256': package['package_digest'],
            'marker_sha256': hashlib.sha256((self.payload / 'codex/.deployment.json').read_bytes()).hexdigest(),
            'capsule_files': installer.SCOPE.fingerprint(capsule),
            'retained': package['retained'],
            'other_targets': {name: recorded(runtime / name) for name in package['before']
                              if name not in {'.dots-package.json', 'scripts'}},
            'pairs': {
                name: {'old': recorded(parked / name), 'new': recorded(runtime / leaf)}
                for name, leaf in (('scripts', 'scripts'), ('reference', '.dots-package.json'))
            },
        }
        installer.write(self.state / 'helper-plan.json', json.dumps(proof).encode(), 0o400)
        installer.save(self.state / 'helper-result.json', {
            'schema_version': proof['schema_version'], 'status': 'helper_updated',
            'full_runtime_acceptance': False, 'policy_drift': 'not_accepted',
            'normal_installation_lifecycle': 'blocked_helper_overlay',
        })
        (self.state / 'plan.json').rename(self.state / 'initial-plan-fixture.json')
        config = runtime / 'config.toml'
        live = tomllib.loads(config.read_text())
        live['mcp_servers']['node_repl'] = {'command': str(self.home / 'app/node'), 'enabled': False}
        live['mcp_servers']['fixture-local'] = dict(live['mcp_servers']['context7'])
        live['plugins']['unified-computer-use@openai-bundled'] = {'enabled': True}
        live['plugins']['codex-app-tools@openai-bundled'] = {'enabled': True}
        live['plugins']['computer-use@openai-bundled'] = {
            'enabled': False, 'settings': {'fixture_disabled_preference': True},
        }
        live['notify'] = ['/fixture/SkyComputerUseClient', 'synthetic-event']
        project = self.home / 'dev/example'
        project.mkdir(parents=True)
        live['projects'] = {str(project): {'trust_level': 'trusted'}}
        config.write_text(GEN.toml_document(live))
        sessions = runtime / 'sessions'
        sessions.mkdir(exist_ok=True)
        (sessions / 'fixture.jsonl').write_text('synthetic session')
        return proof, live

    def register_temporary_outputs(self, output):
        database = self.runtime / '.codex-global-state.sqlite'
        settings = {'projectless-thread-ids': ['fresh'], 'thread-project-assignments': {},
                    'electron-owner-value:thread-projectless-output-directories:fixture': {'fresh': str(output)}}
        with closing(sqlite3.connect(database)) as db:
            write_registrations(db, settings)
        return database

    def check_temporary_receipt(self, digest, original):
        project = self.home / 'Documents/Codex/2026-12-14/receipt-test'
        (project / 'outputs').mkdir(parents=True, mode=0o700)
        config = self.runtime / 'config.toml'
        changed = tomllib.loads(original.decode())
        changed['projects'][str(project)] = {'trust_level': 'trusted'}
        config.write_text(GEN.toml_document(changed))
        database = self.register_temporary_outputs(project / 'outputs')
        self.assertEqual(self.success(self.operation('check', digest))['temporary_projects'], 1)
        config.write_text(config.read_text() + '\nextra = true\n')
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        config.write_bytes(original)
        database.unlink()

    def runner_source(self, template):
        (self.source_root / 'codex/config.toml').write_text(template)
        self.source_git('add', 'codex/config.toml')
        self.source_git('-c', 'user.name=Dots Test', '-c', 'user.email=dots-test@example.invalid',
                        'commit', '-qm', 'fixture runner policy')
        self.source_revision = self.source_git('rev-parse', 'HEAD').decode().strip()
        self.source_tree = self.source_git('rev-parse', 'HEAD^{tree}').decode().strip()

    def runner_predecessor_servers(self, servers):
        installer = self.import_installer(self.source_root)
        policy = installer.module('runner_governance', self.source_root / 'codex/scripts/config_governance_policy.py')
        tools = {name: {'approval_mode': mode} for (service, name), mode in
                 policy.REQUIRED_MCP_TOOL_APPROVALS.items() if service == 'github'}
        servers['github'] = {'command': '/fixture/github', 'env_vars': ['FIXTURE'], 'tools': tools,
                             'required': False, 'startup_timeout_sec': 30}
        servers['repo-prompt'] = {'command': '/fixture/repompt', 'required': False, 'startup_timeout_sec': 30}
        servers['aikido']['command'] = '/fixture/aikido'
        servers['node_repl']['env'] = {
            'BROWSER_USE_CODEX_APP_VERSION': '1.0', 'NODE_REPL_TRUSTED_SERVICES': 'fixture-old',
        }

    def runner_bind_machine_policy(self, config):
        bindings = json.loads(self.bindings.read_text())
        bindings['reviewed_machine_policy'] = {k: config[k] for k in ('mcp_servers', 'projects')}
        self.bindings.write_text(json.dumps(bindings))

    def runner_predecessor(self):
        overlay, live = self.helper_overlay_fixture()
        original = self.state
        self.runner_predecessor_servers(live['mcp_servers'])
        self.second_installation()
        config = self.runtime / 'config.toml'
        config.write_text(GEN.toml_document(live))
        self.runner_bind_machine_policy(live)
        return self.runner_adopt(overlay, original, config)

    def runner_adopt(self, overlay, original, config):
        def sha(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()
        proof = self.home / 'helper-adoption.json'
        proof.write_text(json.dumps({
            'devices': {'recorded': overlay['pairs']['reference']['new']['identity'][0],
                        'observed': (self.runtime / '.dots-package.json').lstat().st_dev},
            'retire_legacy_notifier': True, 'bindings_sha256': sha(self.bindings),
            'plan_sha256': sha(original / 'helper-plan.json'), 'result_sha256': sha(original / 'helper-result.json'),
            'config_sha256': sha(config)}))
        digest = self.success(self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--mode', 'rehearsal', '--helper-adoption', proof))['plan_digest']
        self.success(self.operation('apply', digest))
        return digest

    def runner_providers(self, servers):
        selection = ['--account', 'fixture', 'run', '--environment', 'fixture']
        python = ['/usr/bin/python3', '-I', '-S', '-c', 'raise SystemExit(1)']
        for key in ('context7', 'linear', 'codex-repo'):
            variable = servers[key].pop('bearer_token_env_var')
            servers[key]['http_headers_helper'] = shlex.join([
                '/usr/bin/env', 'OP_BIOMETRIC_UNLOCK_ENABLED=true', '/opt/homebrew/bin/op',
                *selection, '--no-masking', '--', *python, variable])
        servers['aikido']['command'] = str(self.payload / 'codex/scripts/aikido-mcp.sh')
        args = [*selection, '--', *python, str(self.home), '/opt/homebrew/bin/github-mcp-server', 'stdio']
        servers['github'].update(command='/opt/homebrew/bin/op', args=args,
                                 env={'OP_BIOMETRIC_UNLOCK_ENABLED': 'true'}, env_vars=[])
        servers['tessl-docs'].update(url='https://mcp.eu.tessl.io/mcp', disabled_tools=['execute_write'])
        del servers['ditto-local'], servers['repo-prompt']
        servers['safari-mcp'] = {'command': '/usr/bin/safaridriver', 'args': ['--mcp']}

    def runner_observed(self, data):
        self.runner_providers(data['mcp_servers'])
        data['model'] = 'fixture-new-model'
        data['mcp_servers']['node_repl']['env'].update(
            BROWSER_USE_CODEX_APP_VERSION='2.0', NODE_REPL_TRUSTED_SERVICES='fixture-new')
        data['desktop']['selected-avatar-id'] = 'fixture-avatar-new'
        data['tui']['screen_reader_detection_done'] = True
        data['tui']['model_availability_nux']['gpt-6.1-sol'] = 1
        catalog = data['marketplaces']['openai-bundled']
        del catalog['last_revision'], catalog['last_updated']
        return self.runner_observed_projects(data['projects'])

    def runner_observed_projects(self, projects):
        additions = [str(self.home / 'Documents' / str(i)) for i in range(4)]
        for path in additions:
            Path(path).mkdir(parents=True)
            projects[path] = {'trust_level': 'trusted'}
        projects[str(self.home)] = {'trust_level': 'trusted'}
        return additions

    def runner_proof(self, baseline, digest, config, additions, successor):
        original = tomllib.loads(baseline)
        catalogs = {name: {k: original['marketplaces'][name][k] for k in ('source', 'last_revision')}
                    for name in ('openai-bundled', 'openai-primary-runtime')}
        def sha(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()
        return {'reference_sha256': sha(self.runtime / '.dots-package.json'), 'plan_sha256': digest,
                'observed_config_sha256': sha(config), 'baseline_config': baseline,
                'source_revision': self.source_revision, 'reviewed_source_tree': self.source_tree,
                'additional_projects': additions, 'bindings_sha256': sha(self.bindings),
                'runner_successor': successor,
                'studio': {'catalogs': catalogs, 'desktop_paths': [['model'], ['mcp_servers', 'node_repl']],
                           'retire_legacy_notifier': False}}

    RUNNER_HOSTS = ('cloud-images.ubuntu.com', 'keyserver.ubuntu.com', 'osv-vulnerabilities.storage.googleapis.com',
                    'ports.ubuntu.com', 'mcp.eu.tessl.io')

    def runner_select_installation(self, name):
        self.state = self.home / 'installation' / name
        self.payload = self.state / 'payload'

    def runner_apply_reviewed_update(self, digest, name):
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        self.runner_select_installation(name)
        update = self.success(self.prepare_reviewed_update(pin))['plan_digest']
        self.success(self.operation('apply', update))
        return update

    def runner_baseline(self, template, config):
        previous = template
        for host in self.RUNNER_HOSTS[:-1]:
            previous = previous.replace(f'"{host}" = "allow"\n', '')
        self.runner_source(previous)
        digest = self.runner_predecessor()
        avatar = tomllib.loads(config.read_text())
        avatar['desktop']['selected-avatar-id'] = 'fixture-avatar'
        config.write_text(GEN.toml_document(avatar))
        return self.runner_apply_reviewed_update(digest, 'runner-baseline')

    def runner_replacement_evidence(self, template, config, digest):
        baseline = config.read_text()
        data = tomllib.loads(baseline)
        additions = self.runner_observed(data)
        self.check_runner_launcher(tomllib.loads(baseline)['mcp_servers'], data['mcp_servers'])
        config.write_text(GEN.toml_document(data))
        del data['projects'][str(self.home)]
        data['mcp_servers']['safari-mcp'].update(required=False, startup_timeout_sec=30)
        data['permissions']['workspace-net']['network']['domains'].update(dict.fromkeys(self.RUNNER_HOSTS, 'allow'))
        successor = hashlib.sha256(GEN.toml_document(json.loads(json.dumps(data, sort_keys=True))).encode()).hexdigest()
        self.runner_bind_machine_policy(data)
        self.runner_source(template)
        proof = self.runner_proof(baseline, digest, config, additions, successor)
        evidence = self.home / 'runner-proof.json'
        evidence.write_text(json.dumps(proof))
        return data, evidence, successor

    def check_runner_launcher(self, old, new):
        installer = self.import_installer(self.source_root)
        compat = installer.module('runner_compat', self.source_root / 'codex/scripts/desktop_compatibility.py')
        check = installer._generation.runner_provider_delta
        packaged = old | {'aikido': dict(new['aikido'])}
        check(packaged, new, compat, self.payload)
        wrong = dict(new['aikido'], command='/unreviewed/aikido-mcp.sh')
        with self.assertRaisesRegex(ValueError, 'predecessor Aikido'):
            check(old | {'aikido': wrong}, new | {'aikido': wrong}, compat, self.payload)
        with self.assertRaisesRegex(ValueError, 'provider change'):
            check(packaged, new | {'aikido': dict(new['aikido'], extra=True)}, compat, self.payload)

    def runner_prepare_replacement(self, evidence, successor):
        self.runner_select_installation('runner')
        args = ('prepare', '--home', self.home, '--state-dir', self.state, '--mode', 'rehearsal',
                '--bindings', self.bindings, '--reviewed-project-trust', evidence)
        before = self.snapshot()
        for extra in ((), ('--runner-successor-sha256', '0' * 64)):
            refusal = self.run_cli(*args, *extra)
            self.assertNotEqual(refusal.returncode, 0)
            self.assertFalse(self.state.exists())
        result = self.success(self.run_cli(*args, '--runner-successor-sha256', successor))
        return result['plan_digest'], before

    def assert_runner_config(self, installed, expected):
        expected['mcp_servers']['aikido']['command'] = str(self.payload / 'codex/scripts/aikido-mcp.sh')
        for key in ('projects', 'mcp_servers', 'desktop', 'marketplaces', 'model', 'tui', 'permissions'):
            self.assertEqual(installed[key], expected[key])

    def runner_resume_interrupted_apply(self, digest):
        self.interrupt_before_copy(digest)
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))

    def test_runner_machine_replacement(self):
        template = (self.source_root / 'codex/config.toml').read_text()
        config = self.runtime / 'config.toml'
        baseline = self.runner_baseline(template, config)
        expected, evidence, successor = self.runner_replacement_evidence(template, config, baseline)
        digest, before = self.runner_prepare_replacement(evidence, successor)
        self.runner_resume_interrupted_apply(digest)
        installed = tomllib.loads(config.read_text())
        self.assertNotIn(str(self.home), installed['projects'])
        self.assert_runner_config(installed, expected)
        self.runner_ordinary_update(installed, config)
        self.runner_timestamp_update(config, digest)
        self.runner_rollback(digest, before)
        self.success(self.operation('rollback', digest))

    def runner_rollback(self, digest, before):
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(before)

    def runner_timestamp_update(self, config, digest):
        original, raw = (self.state, self.payload), config.read_bytes()
        data = tomllib.loads(raw.decode())
        timestamp = '2026-07-04T17:07:48Z'
        data['marketplaces']['openai-bundled']['last_updated'] = timestamp
        config.write_text(GEN.toml_document(data))
        update = self.runner_apply_reviewed_update(digest, 'runner-timestamp')
        self.success(self.operation('check', update))
        self.assertEqual(tomllib.loads(config.read_text())['marketplaces']['openai-bundled']['last_updated'], timestamp)
        self.runner_followup_timestamp(config, update, timestamp)
        self.success(self.operation('rollback', update))
        self.assertEqual(tomllib.loads(config.read_text())['marketplaces']['openai-bundled']['last_updated'], timestamp)
        self.state, self.payload = original
        config.write_bytes(raw)

    def runner_followup_timestamp(self, config, update, timestamp):
        previous = self.state, self.payload
        bindings = self.bindings.read_bytes()
        self.runner_bind_machine_policy(tomllib.loads(config.read_text()))
        followup = self.runner_apply_reviewed_update(update, 'runner-followup')
        self.success(self.operation('check', followup))
        self.assertEqual(tomllib.loads(config.read_text())['marketplaces']['openai-bundled']['last_updated'], timestamp)
        self.success(self.operation('rollback', followup))
        self.bindings.write_bytes(bindings)
        self.state, self.payload = previous

    def runner_ordinary_update(self, installed, config):
        original = self.state, self.payload
        self.runner_bind_machine_policy(installed)
        self.runner_select_installation('runner-ordinary')
        before = self.snapshot()
        plan = self.success(self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--mode', 'rehearsal', '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid'))
        digest = plan['plan_digest']
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        after = tomllib.loads(config.read_text())
        self.assert_runner_config(after, installed)
        self.runner_rollback(digest, before)
        self.state, self.payload = original

    def interrupt_before_copy(self, combined):
        interruption = """
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import os, sys
spec = spec_from_file_location('interrupted_studio', Path(sys.argv[1]))
installer = module_from_spec(spec)
spec.loader.exec_module(installer)
installer.publish_copy = lambda *args, **kwargs: os._exit(87)
installer.apply(Path(sys.argv[2]), sys.argv[3])
"""
        stopped = subprocess.run([sys.executable, '-B', '-c', interruption,
            str(self.payload / 'codex/scripts/install-codex.py'), str(self.state), combined],
            cwd=self.payload, env=self.installed_env(), capture_output=True, text=True, timeout=90, check=False)
        self.assertEqual(stopped.returncode, 87, stopped.stdout + stopped.stderr)

    def test_studio_combined_update_interruption_rerun_and_rollback(self):
        overlay, live = self.helper_overlay_fixture()
        helper_state = self.state
        config = self.runtime / 'config.toml'
        live['mcp_servers']['node_repl']['env'] = {
            'BROWSER_USE_CODEX_APP_VERSION': '1.0', 'NODE_REPL_TRUSTED_SERVICES': 'fixture-old',
        }
        config.write_text(GEN.toml_document(live))
        self.second_installation()
        bindings = json.loads(self.bindings.read_bytes())
        bindings['reviewed_machine_policy'] = {key: live[key] for key in ('mcp_servers', 'projects')}
        self.bindings.write_text(json.dumps(bindings))

        def sha(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()

        pins = self.home / 'helper-adoption.json'
        pins.write_text(json.dumps({
            'devices': {'recorded': overlay['pairs']['reference']['new']['identity'][0],
                        'observed': (self.runtime / '.dots-package.json').lstat().st_dev},
            'retire_legacy_notifier': True, 'bindings_sha256': sha(self.bindings),
            'plan_sha256': sha(helper_state / 'helper-plan.json'),
            'result_sha256': sha(helper_state / 'helper-result.json'), 'config_sha256': sha(config),
        }))
        digest = self.success(self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
            '--mode', 'rehearsal', '--helper-adoption', pins))['plan_digest']
        self.success(self.operation('apply', digest))
        avatar = 'independently-reviewed-avatar'
        avatar_config = tomllib.loads(config.read_text())
        avatar_config.setdefault('desktop', {})['selected-avatar-id'] = avatar
        config.write_text(GEN.toml_document(avatar_config))
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        self.state = self.home / 'installation/with-reviewed-avatar'
        self.payload = self.state / 'payload'
        digest = self.success(self.prepare_reviewed_update(pin))['plan_digest']
        self.success(self.operation('apply', digest))
        adopted_state = self.state
        baseline = config.read_text()
        observed = tomllib.loads(baseline)
        self.assertEqual(observed['desktop']['selected-avatar-id'], avatar)
        observed['model'] = 'fixture-studio-model'
        observed['model_reasoning_effort'] = 'low' if observed['model_reasoning_effort'] != 'low' else 'high'
        observed['mcp_servers']['node_repl']['env']['BROWSER_USE_CODEX_APP_VERSION'] = '2.0'
        observed['mcp_servers']['node_repl']['env']['NODE_REPL_TRUSTED_SERVICES'] = 'fixture-new'
        audio = {'SKY_ENABLE_AUDIO': '1', 'NODE_REPL_ENABLE_AUDIO': '1',
                 'SKY_AUDIO_MODEL_ALLOWLIST': '["gpt-6.3-astra"]'}
        observed['mcp_servers']['node_repl']['env'].update(audio)
        observed['notify'] = ['/fixture/SkyComputerUseClient', 'turn-ended']
        observed['plugins']['computer-history@openai-bundled'] = {'enabled': False}
        desktop_instructions = {
            'git-commit-instructions': 'Fixture commit instructions.',
            'git-pr-instructions': 'Fixture pull request instructions.',
            'code-review-local-instructions': 'Fixture local review instructions.',
        }
        observed['desktop'].update(desktop_instructions)
        desktop_preferences = {
            'microphoneInputDeviceId': 'fixture-microphone',
            'autoInstallUpdatesWhenIdle': False,
            'toys-audio-visualizer-enabled': True,
            'git-pull-request-merge-method': 'squash',
        }
        desktop_preferences.update({'conversationDetailMode': 'STEPS_PROSE',
                                    'daybreak-enabled': {'accountId': 'fixture', 'userId': 'user', 'enabled': False}})
        observed['desktop'].update(desktop_preferences)
        private = self.home / '.local/share/no-ai-slop-private'
        private.mkdir(parents=True, exist_ok=True)
        observed['marketplaces']['no-ai-slop-private'] = {'source_type': 'local', 'source': str(private)}
        observed['plugins']['no-ai-slop@no-ai-slop-private'] = {'enabled': True}
        old_catalog = Path(observed['marketplaces']['openai-bundled']['source'])
        signed_catalog = self.home / '.codex/.tmp/bundled-marketplaces/openai-bundled'
        signed_catalog.parent.mkdir(parents=True, exist_ok=True)
        if signed_catalog.exists():
            parked_catalog = self.home / 'prior-native-bundled-catalog'
            signed_catalog.rename(parked_catalog)
            if old_catalog == signed_catalog:
                old_catalog = parked_catalog
        shutil.copytree(old_catalog, signed_catalog)
        (signed_catalog / 'fixture-update.txt').write_text('verified fixture catalog')
        primary = Path(observed['marketplaces']['openai-primary-runtime']['source'])
        (primary / 'fixture-update.txt').write_text('verified fixture primary runtime')
        catalogs = {
            'openai-bundled': {'source': str(signed_catalog), 'last_revision': IDENTITY.marketplace_tree_revision(signed_catalog)},
            'openai-primary-runtime': {'source': str(primary), 'last_revision': IDENTITY.marketplace_tree_revision(primary)},
        }
        for name in catalogs:
            observed['marketplaces'][name].pop('last_revision')
        config.write_text(GEN.toml_document(observed))
        observed_bytes = config.read_bytes()
        bindings['reviewed_machine_policy'] = {key: observed[key] for key in ('mcp_servers', 'projects')}
        bindings['value_0077'] = str(signed_catalog)
        bindings['value_0178'] = catalogs['openai-bundled']['last_revision']
        bindings['value_0180'] = catalogs['openai-primary-runtime']['last_revision']
        self.bindings.write_text(json.dumps(bindings))
        revision = subprocess.check_output(['git','rev-parse','HEAD'], cwd=self.source_root, env=self.env,
                                           text=True).strip()
        trust_proof = self.home / 'studio-review.json'
        proof = {
            'reference_sha256': sha(self.runtime / '.dots-package.json'), 'plan_sha256': digest,
            'baseline_config': baseline, 'observed_config_sha256': sha(config), 'bindings_sha256': sha(self.bindings),
            'additional_projects': [], 'source_revision': revision,
            'studio': {'catalogs': catalogs, 'retire_legacy_notifier': True,
                       'desktop_paths': [['model'], ['model_reasoning_effort'], ['mcp_servers', 'node_repl'],
                                         ['plugins', 'computer-history@openai-bundled'],
                                         *[['desktop', name] for name in desktop_instructions | desktop_preferences],
                                         ['plugins', 'no-ai-slop@no-ai-slop-private'],
                                         ['marketplaces', 'no-ai-slop-private']]},
        }
        self.state = self.home / 'installation/studio-update'
        self.payload = self.state / 'payload'
        args = ('prepare', '--home', self.home, '--state-dir', self.state,
                '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
                '--mode', 'rehearsal', '--reviewed-project-trust', trust_proof, '--source-revision', revision)
        trust_proof.write_text(json.dumps({key: value for key, value in proof.items() if key != 'studio'}))
        refusal = self.run_cli(*args)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn('Reviewed project additions must be explicit and unique', refusal.stdout)
        self.assertFalse(self.state.exists())
        altered = tomllib.loads(observed_bytes.decode())
        altered['marketplaces']['no-ai-slop-private']['source'] = str(self.home)
        config.write_text(GEN.toml_document(altered))
        trust_proof.write_text(json.dumps(proof | {'observed_config_sha256': sha(config)}))
        refusal = self.run_cli(*args)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn('private marketplace', refusal.stdout)
        self.assertFalse(self.state.exists())
        for change in ({'SKY_ENABLE_AUDIO': '0'}, {'EXTRA': '1'},
                       {'SKY_AUDIO_MODEL_ALLOWLIST': '["other"]'}, {'NODE_REPL_ENABLE_AUDIO': None}):
            altered = tomllib.loads(observed_bytes.decode())
            env = altered['mcp_servers']['node_repl']['env']
            env.update(change)
            if None in change.values():
                del env['NODE_REPL_ENABLE_AUDIO']
            config.write_text(GEN.toml_document(altered))
            trust_proof.write_text(json.dumps(proof | {'observed_config_sha256': sha(config)}))
            refusal = self.run_cli(*args)
            self.assertNotEqual(refusal.returncode, 0)
            self.assertIn('known Desktop environment values', refusal.stdout)
            self.assertFalse(self.state.exists())
        consent = tomllib.loads(observed_bytes.decode())
        consent.setdefault('hooks', {})['state'] = {
            str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0': {'trusted_hash': 'sha256:' + 'a' * 64},
        }
        config.write_text(GEN.toml_document(consent))
        trust_proof.write_text(json.dumps(proof | {'observed_config_sha256': sha(config)}))
        refusal = self.run_cli(*args)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn('separate native hook consent review', refusal.stdout)
        self.assertFalse(self.state.exists())
        self.assertEqual(tomllib.loads(config.read_text()), consent)
        altered = tomllib.loads(observed_bytes.decode())
        altered['mcp_servers']['node_repl']['env']['UNREVIEWED_ENV'] = 'fixture'
        config.write_text(GEN.toml_document(altered))
        trust_proof.write_text(json.dumps(proof | {'observed_config_sha256': sha(config)}))
        refusal = self.run_cli(*args)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn('only the known Desktop environment values', refusal.stdout)
        self.assertFalse(self.state.exists())
        config.write_bytes(observed_bytes)
        trust_proof.write_text(json.dumps(proof))
        before = self.snapshot()
        combined = self.success(self.run_cli(*args))['plan_digest']
        self.assert_restored_snapshot(before)
        policy_fixture = tomllib.loads((adopted_state / 'payload/codex/config.toml').read_text())
        for name, selection in catalogs.items():
            policy_fixture['marketplaces'][name].update(selection)
        installer = self.import_installer(self.payload)
        with self.assertRaisesRegex(ValueError, 'Policy source differs'):
            installer.verify_instruction_policy({'config': GEN.toml_document(policy_fixture)},
                                                adopted_state, self.payload, studio_catalogs=catalogs)
        policy_fixture['shell_environment_policy']['set']['CODEX_POLICY_SOURCE'] = str(self.payload / 'codex')
        installer.verify_instruction_policy({'config': GEN.toml_document(policy_fixture)},
                                            adopted_state, self.payload, studio_catalogs=catalogs)
        revised = policy_fixture | {'desktop': policy_fixture['desktop'] | {'git-pr-instructions': 'Reviewed text'}}
        with mock.patch.object(installer, 'studio_shared_defaults', return_value=revised):
            installer.verify_instruction_policy({'config': GEN.toml_document(revised)}, adopted_state,
                                                self.payload, studio_catalogs=catalogs, studio_shared=True,
                                                use_shared_pr_instructions=True)
            installer.verify_instruction_policy({'config': GEN.toml_document(policy_fixture)}, adopted_state,
                                                self.payload, studio_catalogs=catalogs, studio_shared=True)
            with self.assertRaisesRegex(ValueError, 'differs from signed shared policy'):
                installer.verify_instruction_policy({'config': GEN.toml_document(policy_fixture)}, adopted_state,
                                                    self.payload, studio_catalogs=catalogs, studio_shared=True,
                                                    use_shared_pr_instructions=True)
        policy_fixture['project_doc_max_bytes'] += 1
        with self.assertRaisesRegex(ValueError, 'Rendered policy changed'):
            installer.verify_instruction_policy({'config': GEN.toml_document(policy_fixture)},
                adopted_state, self.payload, studio_catalogs=catalogs)
        self.assertEqual((self.state / 'backups/config.toml').read_bytes(), observed_bytes)
        self.assertEqual((self.state / 'backups/.dots-package.json').read_bytes(),
                         before['.dots-package.json'][1])
        catalog_file = signed_catalog / 'fixture-update.txt'
        pinned_bytes = catalog_file.read_bytes()
        catalog_file.write_text('changed after preparation')
        refusal = self.operation('apply', combined)
        self.assertNotEqual(refusal.returncode, 0)
        self.assert_restored_snapshot(before)
        self.assertIn('marketplace', (self.state / 'diagnostic.json').read_text())
        catalog_file.write_bytes(pinned_bytes)
        self.interrupt_before_copy(combined)
        self.success(self.operation('apply', combined))
        self.success(self.operation('apply', combined))
        self.success(self.operation('check', combined))
        installed = tomllib.loads(config.read_text())
        for key in ('mcp_servers', 'projects', 'model', 'model_reasoning_effort'):
            self.assertEqual(installed[key], observed[key])
        self.assertEqual(installed['desktop']['selected-avatar-id'], avatar)
        for name, value in (desktop_instructions | desktop_preferences).items():
            self.assertEqual(installed['desktop'][name], value)
        freshness = subprocess.run(
            [sys.executable, '-B', str(self.source_root / 'scripts/check-public-guidance.py'),
             '--runtime-home', str(self.runtime)],
            cwd=self.source_root, env=self.env, text=True, capture_output=True, timeout=30, check=False,
        )
        self.assertEqual(freshness.returncode, 0, freshness.stdout + freshness.stderr)
        for name, pin in catalogs.items():
            self.assertEqual({k: installed['marketplaces'][name][k] for k in pin}, pin)
        self.assertNotIn('notify', installed)
        self.assertNotIn('state', installed.get('hooks', {}))
        self.assertEqual((self.runtime / 'auth.json').read_bytes(), before['auth.json'][1])
        self.assertEqual((self.runtime / 'sessions/fixture.jsonl').read_text(), 'synthetic session')
        local_policy = json.loads((self.payload / 'codex/.machine-policy.json').read_bytes())
        prior_model = tomllib.loads((adopted_state / 'payload/codex/config.toml').read_text())['model']
        model_row = next(row for row in local_policy['desktop'] if row['path'] == ['model'])
        self.assertEqual(model_row['before'], {'present': True, 'value': prior_model})
        local_canonical = (self.payload / 'codex/config.toml').read_text()
        parsed_canonical = tomllib.loads(local_canonical)
        compat = installer.module('studio_update_instructions', self.payload / 'codex/scripts/desktop_compatibility.py')
        installer.verify_instruction_prompts(parsed_canonical, installed, compat, local_policy['desktop'])
        with self.assertRaisesRegex(ValueError, 'Installed instruction differs.*git-pr-instructions'):
            installer.verify_instruction_prompts(parsed_canonical, installed, compat, [])
        approved_model = 'fixture-next-approved-model'
        prompt = 'git-pr-instructions'
        converged = parsed_canonical | {'desktop': parsed_canonical['desktop'] | {prompt: desktop_instructions[prompt]}}
        next_prompt = {'present': True, 'value': 'New reviewed PR instructions.'}
        renderer = installer.module('studio_fixture_policy', self.source_root / 'scripts/generate-codex-policy.py')
        template = renderer.load_bundle()['config']
        approved = {name: installed[name] for name in ('mcp_servers', 'projects')}
        _, refreshed = installer.selected_machine_policy(GEN.toml_document(converged), template, None,
            (local_policy, converged), approved, desktop_review={'changes': [
                {'path': ['model'], 'after': {'present': True, 'value': approved_model}},
                {'path': ['desktop', prompt], 'after': next_prompt}]},
        )
        machine = installer.SCOPE._load_sibling('installation_machine')
        shared = proof['studio'] | {'reconcile_shared_defaults': True, 'use_shared_pr_instructions': True}
        with self.assertRaisesRegex(ValueError, 'without a local edit'):
            machine.validate_studio_selection(shared)
        shared['desktop_paths'] = []
        machine.validate_studio_selection(shared)
        selection = {'desktop': list(local_policy['desktop'])}
        machine.apply_review(selection, {'projects': {}}, {'additional_projects': [], 'studio': shared}, {})
        self.assertEqual(selection['desktop'], [row for row in local_policy['desktop']
                                                if row['path'] != ['desktop', prompt]])
        self.assertLess(len(selection['desktop']), len(local_policy['desktop']))
        refreshed_model = next(row for row in refreshed['desktop'] if row['path'] == ['model'])
        self.assertEqual(refreshed_model['after'], {'present': True, 'value': approved_model})
        self.assertEqual(refreshed_model['before'], model_row['before'])
        refreshed_prompt = next(row for row in refreshed['desktop'] if row['path'] == ['desktop', prompt])
        self.assertEqual(refreshed_prompt['before'], compat.get(converged, ('desktop', prompt)))
        self.assertEqual(refreshed_prompt['after'], next_prompt)
        installed_raw = config.read_bytes()
        self.assertEqual(installed['marketplaces']['no-ai-slop-private'], observed['marketplaces']['no-ai-slop-private'])
        self.assertEqual(installed['plugins']['no-ai-slop@no-ai-slop-private'], {'enabled': True})
        removed = ('code-review-local-instructions', 'autoInstallUpdatesWhenIdle',
                   'toys-audio-visualizer-enabled', 'git-pull-request-merge-method')
        reset = installed | {'desktop': {key: value for key, value in installed['desktop'].items()
                                        if key not in removed}}
        changed = installed | {'desktop': installed['desktop'] | {'autoInstallUpdatesWhenIdle': True}}
        config.write_text(GEN.toml_document(changed))
        refusal = self.operation('prepare-desktop-review', combined)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn('Desktop delta contains an unreviewable policy change',
                      (self.state / 'diagnostic.json').read_text())
        self.assertFalse((self.state / 'desktop-review.json').exists())
        config.write_text(GEN.toml_document(reset))
        with self.assertRaisesRegex(ValueError, 'unreviewable policy change'):
            compat.delta(installed_raw.decode(), config.read_text())
        proposal = self.success(self.operation('prepare-desktop-review', combined))
        self.assertEqual(proposal['changed_paths'], [['desktop', key] for key in removed])
        self.assertEqual(tomllib.loads(config.read_text()), reset)
        config.write_bytes(installed_raw)
        self.check_temporary_receipt(combined, installed_raw)
        canonical_conflicts = (
            parsed_canonical | {'model': 'fixture-conflicting-canonical-model'},
            parsed_canonical | {'desktop': parsed_canonical['desktop'] | {
                'selected-avatar-id': 'fixture-conflicting-canonical-avatar'}},
        )
        for conflicting in canonical_conflicts:
            with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
                  self.assertRaisesRegex(ValueError, 'New canonical policy conflicts with approved Desktop state')):
                installer.update_desktop_text(GEN.toml_document(conflicting), config.read_text())
        self.success(self.operation('rollback', combined))
        self.success(self.operation('rollback', combined))
        self.assert_restored_snapshot(before)
        self.assertEqual(json.loads((self.runtime / '.dots-package.json').read_bytes())['state_dir'], str(adopted_state))

        self.check_failed_studio_recovery(args, proof, trust_proof, sha)

    def interrupt_studio_publication(self, digest):
        script = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('failed_studio', sys.argv[1])
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
publish = installer.projector
def interrupt(*args, **kwargs):
    publish(*args, **kwargs)
    raise ValueError('fixture failure after publication')
installer.projector = interrupt
installer.apply(Path(sys.argv[2]), sys.argv[3])
"""
        self.assert_publication_failure(script, digest)

    def assert_publication_failure(self, script, digest):
        failure = subprocess.run([sys.executable, '-B', '-c', script,
            str(self.payload / 'codex/scripts/install-codex.py'), str(self.state), digest],
            cwd=self.payload, env=self.installed_env(), capture_output=True, text=True, timeout=120, check=False)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn('fixture failure after publication', failure.stderr)
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'failed')

    def reset_fixture_microphone(self):
        config = self.runtime / 'config.toml'
        baseline = config.read_text()
        current = tomllib.loads(baseline)
        self.assertEqual(current['desktop'].pop('microphoneInputDeviceId'), 'fixture-microphone')
        config.write_text(GEN.toml_document(current))
        return baseline

    def recovery_proof(self, proof, sha, baseline):
        plan = json.loads((self.state / 'plan.json').read_bytes())
        result = json.loads((self.state / 'result.json').read_bytes())
        installer = self.import_installer(self.payload)
        records = {key: installer.describe(self.runtime / key) for key in plan['expected']}
        pin = hashlib.sha256(json.dumps([result, records], sort_keys=True).encode()).hexdigest()
        config = self.runtime / 'config.toml'
        return dict(proof, reference_sha256=sha(self.runtime / '.dots-package.json'),
                    plan_sha256=sha(self.state / 'plan.json'), failed_snapshot_sha256=pin,
                    reviewed_source_tree=json.loads((self.state / 'origin.json').read_bytes())['tree'],
                    baseline_config=baseline,
                    observed_config_sha256=sha(config), studio=dict(proof['studio'], retire_legacy_notifier=False,
                    desktop_paths=[['desktop', 'microphoneInputDeviceId']]))

    def check_failed_studio_recovery(self, args, proof, trust_proof, sha):
        self.state = self.home / 'installation/failed-update'
        self.payload = self.state / 'payload'
        trust_proof.write_text(json.dumps(proof))
        digest = self.success(self.run_cli(*args[:4], self.state, *args[5:]))['plan_digest']
        self.interrupt_studio_publication(digest)
        baseline = self.reset_fixture_microphone()
        receipt = self.state / 'result.json'
        original = receipt.read_bytes()
        recovery = self.recovery_proof(proof, sha, baseline)
        self.state = self.home / 'installation/recovered-update'
        self.payload = self.state / 'payload'
        self.verify_recovery_cli((*args[:4], self.state, *args[5:]), recovery, trust_proof, receipt)
        self.assertEqual(receipt.read_bytes(), original)

    def verify_recovery_cli(self, args, recovery, trust_proof, receipt):
        original = receipt.read_bytes()
        before = self.snapshot()
        trust_proof.write_text(json.dumps(recovery | {'failed_snapshot_sha256': '0' * 64}))
        refusal = self.run_cli(*args)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn('Interrupted publication snapshot changed', refusal.stdout)
        self.assertEqual(receipt.read_bytes(), original)
        self.assert_restored_snapshot(before)
        trust_proof.write_text(json.dumps(recovery))
        digest = self.success(self.run_cli(*args))['plan_digest']
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        self.assertNotIn('microphoneInputDeviceId', tomllib.loads((self.runtime / 'config.toml').read_text())['desktop'])

    def test_helper_adoption_preserves_policy_through_interruption_update_and_rollback(self):
        evidence, live = self.helper_overlay_fixture()
        original_state = self.state
        baseline = self.snapshot()
        self.second_installation()
        pins = self.home / 'helper-adoption.json'
        device = evidence['pairs']['reference']['new']['identity'][0]
        def sha(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()

        bindings = json.loads(self.bindings.read_text())
        session_root = self.home / 'dev/session-evidence/sessions'
        session_root.mkdir(parents=True)
        bindings['value_0006'] = str(session_root)
        bindings['reviewed_machine_policy'] = {name: live[name] for name in ('mcp_servers', 'projects')}
        self.bindings.write_text(json.dumps(bindings))
        proof = {
            'devices': {'recorded': device, 'observed': (self.runtime / '.dots-package.json').lstat().st_dev},
            'retire_legacy_notifier': True,
            'bindings_sha256': sha(self.bindings),
            'plan_sha256': sha(original_state / 'helper-plan.json'),
            'result_sha256': sha(original_state / 'helper-result.json'),
            'config_sha256': sha(self.runtime / 'config.toml'),
        }
        args = ('prepare', '--home', self.home, '--state-dir', self.state,
                '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
                '--mode', 'rehearsal', '--helper-adoption', pins)
        installer = self.import_installer(self.source_root)
        with self.assertRaisesRegex(ValueError, 'reference disappeared'):
            installer.installed_machine_policy(self.home / 'missing', verified_reference=b'preceding reference')
        config = self.runtime / 'config.toml'
        original = config.read_bytes()
        observation = tomllib.loads(original.decode())
        observation['mcp_servers']['aikido']['command'] = (
            str(original_state / 'payload/codex/scripts') + '/./aikido-mcp.sh')
        config.write_text(GEN.toml_document(observation))
        try:
            moved_toolchain = {'schema_version': 1, 'payload_sha256': 'f' * 64}
            with (mock.patch.object(installer, 'hook_toolchain_snapshot', return_value=moved_toolchain),
                  self.assertRaisesRegex(ValueError, 'Preserved helper Aikido launcher requires')):
                installer.checked_helper_overlay(self.home, 'rehearsal', proof | {'config_sha256': sha(config)})
            other_scripts = self.home / 'installation/retained-other/payload/codex/scripts'
            other_scripts.mkdir(parents=True)
            (other_scripts / '.hook-toolchain.json').write_text(json.dumps(moved_toolchain))
            observation['mcp_servers']['aikido']['command'] = str(other_scripts / 'aikido-mcp.sh')
            config.write_text(GEN.toml_document(observation))
            with self.assertRaisesRegex(ValueError, 'launcher must be executable'):
                installer.checked_helper_overlay(self.home, 'rehearsal', proof | {'config_sha256': sha(config)})
            launcher = other_scripts / 'aikido-mcp.sh'
            launcher.write_text('#!/bin/sh\nexit 0\n')
            launcher.chmod(0o700)
            with self.assertRaisesRegex(ValueError, 'Preserved helper Aikido launcher requires'):
                installer.checked_helper_overlay(self.home, 'rehearsal', proof | {'config_sha256': sha(config)})
        finally:
            config.write_bytes(original)
        pins.write_text(json.dumps(proof | {'config_sha256': '0' * 64}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Pinned live configuration changed', refused.stdout)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.snapshot(), baseline)
        pins.write_text(json.dumps(proof | {'retire_legacy_notifier': False}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Notifier needs an explicitly reviewed retirement', refused.stdout)
        config = self.runtime / 'config.toml'
        original = config.read_bytes()
        hook_state = tomllib.loads(original.decode())
        hook_state.setdefault('hooks', {})['state'] = {}
        config.write_text(GEN.toml_document(hook_state))
        pins.write_text(json.dumps(proof | {'config_sha256': sha(config)}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('separate native hook consent evidence', refused.stdout)
        config.write_bytes(original)
        pins.write_text(json.dumps(proof | {'bindings_sha256': '0' * 64}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Helper adoption bindings changed', refused.stdout)
        self.assertFalse(self.state.exists())
        pins.write_text(json.dumps(proof))
        digest = self.success(self.run_cli(*args))['plan_digest']
        self.assertEqual(self.snapshot(), baseline)
        self.assertEqual((self.state / 'backups/.dots-package.json').read_bytes(),
                         baseline['.dots-package.json'][1])
        backup = self.state / 'backups/config.toml'
        backup.write_text('damaged rollback backup')
        refused = self.operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.snapshot(), baseline)
        self.assertIn('Managed rollback backup changed: config.toml',
                      (self.state / 'diagnostic.json').read_text())
        backup.write_bytes(baseline['config.toml'][1])
        interruption = """
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import os, sys
spec = spec_from_file_location('interrupted_installer', Path(sys.argv[1]))
module = module_from_spec(spec)
spec.loader.exec_module(module)
module.publish_copy = lambda *args, **kwargs: os._exit(87)
module.apply(Path(sys.argv[2]), sys.argv[3])
"""
        stopped = subprocess.run([sys.executable, '-B', '-c', interruption,
            str(self.payload / 'codex/scripts/install-codex.py'), str(self.state), digest],
            cwd=self.payload, env=self.installed_env(), capture_output=True, text=True, timeout=90)
        self.assertEqual(stopped.returncode, 87, stopped.stdout + stopped.stderr)
        receipt = json.loads((self.state / 'result.json').read_text())
        self.assertEqual(receipt['status'], 'applying')
        self.assertNotEqual((self.runtime / 'config.toml').read_bytes(), baseline['config.toml'][1])
        override = self.runtime / 'AGENTS.override.md'
        override.write_text('concurrent instruction override')
        refused = self.operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(override.read_text(), 'concurrent instruction override')
        override.unlink()
        self.success(self.operation('apply', digest))
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        actual = tomllib.loads((self.runtime / 'config.toml').read_text())
        for table in ('mcp_servers', 'projects'):
            self.assertEqual(actual[table], live[table])
        self.assertNotIn('state', actual.get('hooks', {}))
        self.assertNotIn('notify', actual)
        for plugin in ('computer-use@openai-bundled', 'unified-computer-use@openai-bundled'):
            self.assertEqual(actual['plugins'][plugin], live['plugins'][plugin])
        self.assertEqual((self.runtime / 'sessions/fixture.jsonl').read_text(), 'synthetic session')
        self.assertEqual((self.runtime / 'auth.json').read_bytes(), baseline['auth.json'][1])

        policy_path = self.payload / installer.MACHINE_POLICY
        held_policy = self.home / 'held-machine-policy.json'
        directory_mode = policy_path.parent.stat().st_mode & 0o777
        policy_path.parent.chmod(directory_mode | 0o200)
        policy_path.rename(held_policy)
        policy_path.parent.chmod(directory_mode)
        try:
            with self.assertRaisesRegex(ValueError, 'package changed'):
                installer.installed_machine_policy(self.home)
        finally:
            policy_path.parent.chmod(directory_mode | 0o200)
            held_policy.rename(policy_path)
            policy_path.parent.chmod(directory_mode)

        adopted_state, adopted_payload = self.state, self.payload
        self.state = self.home / 'installation/three'
        self.payload = self.state / 'payload'
        def git(*args):
            return subprocess.check_output(['git', '-C', str(self.source_root), *args],
                                           env=self.env, text=True, timeout=15).strip()

        old_revision = git('rev-parse', 'HEAD')
        git('remote', 'add', 'origin', 'https://github.com/jscraik/dots.git')
        git('update-ref', 'refs/remotes/origin/main', old_revision)
        unchanged = ('prepare-instruction-update', '--home', self.home, '--state-dir', self.state,
                     '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
                     '--mode', 'rehearsal', '--source-revision', old_revision)
        with installer.installation_lock(self.home):
            refused = self.run_cli(*unchanged)
            self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.success(self.run_cli(*unchanged))['status'], 'unchanged')
        git('remote', 'set-url', 'origin', 'https://github.com/jscraik/dots-fork')
        self.assertNotEqual(self.run_cli(*unchanged).returncode, 0)
        git('remote', 'set-url', 'origin', 'https://github.com/jscraik/dots')
        self.assertEqual(self.success(self.run_cli(*unchanged))['status'], 'unchanged')
        lock = self.home / '.local/state/dots/installation.lock'
        parked_lock = lock.with_name('installation.lock.parked')
        lock.rename(parked_lock)
        try:
            refused = self.run_cli(*unchanged)
            self.assertNotEqual(refused.returncode, 0)
            self.assertFalse(lock.exists())
        finally:
            parked_lock.rename(lock)
        self.assertFalse(self.state.exists())
        config = self.runtime / 'config.toml'
        registered = config.read_bytes()
        revoked = tomllib.loads(registered.decode())
        plugin = 'unified-computer-use@openai-bundled'
        revoked['plugins'][plugin]['enabled'] = False
        revoked['plugins']['codex-app-tools@openai-bundled']['enabled'] = False
        config.write_text(GEN.toml_document(revoked))
        successor = self.home / 'installation/reviewed-revocation'
        upgrade = ('prepare', '--home', self.home, '--state-dir', successor, '--bindings', self.bindings,
                   '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal', '--source-revision', old_revision)
        self.assertNotEqual(self.run_cli(*upgrade).returncode, 0)
        self.assertFalse(successor.exists())
        review = self.success(self.run_cli('prepare-desktop-review', '--state-dir', adopted_state,
                                          '--plan-digest', digest))['review_sha256']
        upgrade_plan = self.success(self.run_cli(*upgrade, '--previous-desktop-review-sha256', review))['plan_digest']
        upgrade_options = ('--state-dir', successor, '--plan-digest', upgrade_plan)
        self.success(self.run_cli('apply', *upgrade_options))
        self.success(self.run_cli('check', *upgrade_options))
        current_state = tomllib.loads(config.read_text())
        for table in ('mcp_servers', 'projects', 'plugins'):
            self.assertEqual(current_state[table], revoked[table])
        self.success(self.run_cli('rollback', *upgrade_options))
        self.assertFalse(tomllib.loads(config.read_text())['plugins'][plugin]['enabled'])
        config.write_bytes(registered)
        compact = self.source_root / 'codex/instructions/compact-prompt.md'
        with compact.open('a') as stream:
            stream.write('\nReviewed fixture instruction update.\n')
        git('add', 'codex/instructions/compact-prompt.md')
        git('-c', 'user.name=Dots Test', '-c', 'user.email=dots-test@example.invalid',
            'commit', '-qm', 'reviewed fixture instructions')
        revision = git('rev-parse', 'HEAD')
        git('update-ref', 'refs/remotes/origin/main', revision)
        update = self.success(self.run_cli('prepare-instruction-update', '--home', self.home,
            '--state-dir', self.state, '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
            '--mode', 'rehearsal', '--source-revision', revision))['plan_digest']
        self.success(self.operation('apply', update))
        current = tomllib.loads((self.runtime / 'config.toml').read_text())
        self.assertEqual(current['mcp_servers'], live['mcp_servers'])
        self.assertEqual(current['projects'], live['projects'])
        self.assertEqual(current['plugins']['computer-use@openai-bundled'],
                         live['plugins']['computer-use@openai-bundled'])
        self.assertIn('Reviewed fixture instruction update.',
                      (self.runtime / 'instructions/compact-prompt.md').read_text())
        self.success(self.operation('check', update))
        freshness = subprocess.run(
            [sys.executable, '-B', str(self.source_root / 'scripts/check-public-guidance.py'),
             '--runtime-home', str(self.runtime)], cwd=self.source_root, capture_output=True,
            text=True, timeout=60, check=False)
        self.assertEqual(freshness.returncode, 0, freshness.stdout + freshness.stderr)
        self.success(self.operation('rollback', update))
        self.assertEqual((self.runtime / 'config.toml').read_bytes(), registered)

        config = self.runtime / 'config.toml'
        previous_config = config.read_bytes()
        project = self.home / 'dev/example/native-only'
        project.mkdir()
        git('init', '-q', str(project))
        new_config = tomllib.loads(previous_config.decode())
        new_config['projects'][str(project)] = {'trust_level': 'trusted'}
        config.write_text(GEN.toml_document(new_config))
        prior_bindings = self.bindings.read_bytes()
        bindings['reviewed_machine_policy']['projects'] = new_config['projects']
        self.bindings.write_text(json.dumps(bindings))
        self.state = self.home / 'installation/project-rebaseline'
        self.payload = self.state / 'payload'
        trust_proof = self.home / 'project-trust.json'
        trust = {'reference_sha256': sha(self.runtime / '.dots-package.json'), 'plan_sha256': digest,
                 'baseline_config': previous_config.decode(),
                 'observed_config_sha256': sha(config), 'bindings_sha256': sha(self.bindings),
                 'additional_projects': [str(project)], 'source_revision': revision}
        args = ('prepare', '--home', self.home, '--state-dir', self.state,
                '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
                '--mode', 'rehearsal', '--reviewed-project-trust', trust_proof, '--source-revision', revision)
        trust_proof.write_text(json.dumps(trust | {'source_revision': old_revision}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Reviewed project trust must pin the exact source revision', refused.stdout)
        self.assertFalse(self.state.exists())
        trust_proof.write_text(json.dumps(trust | {'additional_projects': [str(self.home / 'dev/example')]}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('cannot replace an existing entry', refused.stdout)
        self.assertFalse(self.state.exists())
        trust_proof.write_text(json.dumps(trust | {'additional_projects': [str(project) + '/']}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('existing canonical home workspace', refused.stdout)
        self.assertFalse(self.state.exists())
        drifted = new_config | {'model': 'unreviewed-replacement'}
        config.write_text(GEN.toml_document(drifted))
        trust_proof.write_text(json.dumps(trust | {'observed_config_sha256': sha(config)}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('exceed the reviewed project additions', refused.stdout)
        self.assertFalse(self.state.exists())
        config.write_text(GEN.toml_document(new_config))
        trust_only_state = self.home / 'installation/project-trust-only'
        git('switch', '--detach', '-q', old_revision)
        trust_proof.write_text(json.dumps(trust | {'source_revision': old_revision}))
        overlapping = project / 'private-install'
        refused = self.run_cli(*args[:4], overlapping, *args[5:-1], old_revision)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Select an installation state outside every native-only project', refused.stdout)
        self.assertFalse(overlapping.exists())
        regular_binding = self.bindings.read_bytes()
        overlap_config = tomllib.loads(previous_config.decode())
        native_session_project = str(session_root.parent)
        overlap_config['projects'][native_session_project] = {'trust_level': 'trusted'}
        config.write_text(GEN.toml_document(overlap_config))
        overlap_bindings = json.loads(regular_binding)
        overlap_bindings['reviewed_machine_policy']['projects'] = overlap_config['projects']
        self.bindings.write_text(json.dumps(overlap_bindings))
        trust_proof.write_text(json.dumps(trust | {'source_revision': old_revision,
            'observed_config_sha256': sha(config), 'bindings_sha256': sha(self.bindings),
            'additional_projects': [native_session_project]}))
        refused = self.run_cli(*args[:4], trust_only_state, *args[5:-1], old_revision)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Bound session-evidence root overlaps a native-only project', refused.stdout)
        self.assertFalse(trust_only_state.exists())
        config.write_text(GEN.toml_document(new_config))
        self.bindings.write_bytes(regular_binding)
        trust_proof.write_text(json.dumps(trust | {'source_revision': old_revision}))
        self.success(self.run_cli(*args[:4], trust_only_state, *args[5:-1], old_revision))
        self.assertNotIn('Reviewed fixture instruction update.', (
            trust_only_state / 'payload/codex/instructions/compact-prompt.md').read_text())
        git('switch', '--detach', '-q', revision)
        trust_proof.write_text(json.dumps(trust))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('requires the predecessor source or an explicitly reviewed replacement tree', refused.stdout)
        self.assertFalse(self.state.exists())
        trust_proof.write_text(json.dumps(trust | {'reviewed_source_tree': git('rev-parse', old_revision + '^{tree}')}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('requires the predecessor source or an explicitly reviewed replacement tree', refused.stdout)
        self.assertFalse(self.state.exists())
        trust_proof.write_text(json.dumps(trust | {'bindings_sha256': '0' * 64, 'reviewed_source_tree': git('rev-parse', 'HEAD^{tree}')}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Reviewed project trust bindings changed', refused.stdout)
        self.assertFalse(self.state.exists())
        trust_proof.write_text(json.dumps(trust | {'reviewed_source_tree': git('rev-parse', 'HEAD^{tree}'),
                                                  'hook_event_directory': str(project)}))
        rebaseline = self.success(self.run_cli(*args))['plan_digest']
        machine_policy = json.loads((self.payload / 'codex/.machine-policy.json').read_text())
        self.assertEqual(machine_policy['hook_event_directory'], str(project))
        origin = self.state / 'origin.json'
        original_origin = origin.read_bytes()
        original_runtime = self.snapshot()
        origin.write_text(json.dumps(json.loads(original_origin) | {'tree': '0' * 40}))
        refused = self.packaged_operation('apply', rebaseline)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Reviewed project trust source differs from its prepared revision', refused.stdout)
        self.assertEqual(self.snapshot(), original_runtime)
        origin.write_bytes(original_origin)
        rendered = (self.payload / 'codex/config.toml').read_text()
        unexpected_prompt = tomllib.loads(rendered)
        unexpected_prompt['project_doc_max_bytes'] += 1
        with self.assertRaisesRegex(ValueError, 'Rendered policy changed'):
            installer.verify_instruction_policy({'config': GEN.toml_document(unexpected_prompt)},
                adopted_state, self.payload, project_additions=[str(project)])
        worktree = self.runtime / 'worktrees/native-only/project'
        worktree.parent.mkdir(parents=True)
        git('-C', str(project), '-c', 'user.name=Dots Test', '-c', 'user.email=dots-test@example.invalid',
            'commit', '--no-gpg-sign', '--allow-empty', '-qm', 'synthetic project')
        git('-C', str(project), 'worktree', 'add', '--detach', '-q', str(worktree), 'HEAD')
        (worktree / '.tmp').mkdir()
        before_rebaseline = self.snapshot()
        stopped = subprocess.run([sys.executable, '-B', '-c', interruption,
            str(self.payload / 'codex/scripts/install-codex.py'), str(self.state), rebaseline],
            cwd=self.payload, env=self.installed_env(), capture_output=True, text=True, timeout=90)
        self.assertEqual(stopped.returncode, 87, stopped.stdout + stopped.stderr)
        self.success(self.operation('apply', rebaseline))
        self.success(self.operation('apply', rebaseline))
        self.success(self.operation('check', rebaseline))
        self.assertEqual(tomllib.loads(config.read_text())['projects'], new_config['projects'])
        deploy_scope = self.import_installer(self.payload).SCOPE
        with mock.patch.object(deploy_scope, 'ROOT', self.payload):
            context = json.loads((self.payload / 'codex/.deployment.json').read_text())
            self.assertNotIn(project, deploy_scope.helper_project_roots(new_config, context))
            for output in (False, True):
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, 'leaves the deployment'):
                    deploy_scope.require_path(project, output=output, data=context)
                resource = worktree / '.tmp/receipt.json' if output else worktree
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, 'not a trusted project'):
                    deploy_scope.require_repository_path(worktree, resource, output=output, data=context)
        self.success(self.operation('rollback', rebaseline))
        self.assert_restored_snapshot(before_rebaseline)
        git('-C', str(project), 'worktree', 'remove', '--force', str(worktree))
        worktree.parent.rmdir()
        worktree.parent.parent.rmdir()
        config.write_bytes(previous_config)
        self.bindings.write_bytes(prior_bindings)

        self.state, self.payload = adopted_state, adopted_payload
        self.success(self.packaged_operation('rollback', digest))
        original_receipt = (adopted_state / 'result.json').read_bytes()
        self.success(self.packaged_operation('rollback', digest))
        self.assertEqual((adopted_state / 'result.json').read_bytes(), original_receipt)
        self.assert_restored_snapshot(baseline)
        self.assertEqual((self.runtime / 'sessions/fixture.jsonl').read_text(), 'synthetic session')

        prior = {'state_dir': str(adopted_state), 'plan_sha256': digest,
                 'result_sha256': sha(adopted_state / 'result.json')}
        self.state = self.home / 'installation/retry'
        self.payload = self.state / 'payload'
        args = ('prepare', '--home', self.home, '--state-dir', self.state,
                '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
                '--mode', 'rehearsal', '--helper-adoption', pins, '--source-revision', revision)
        pins.write_text(json.dumps(proof | {'rollback': prior | {'result_sha256': '0' * 64}}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Rollback result digest mismatch', refused.stdout)
        self.assertFalse(self.state.exists())
        config = self.runtime / 'config.toml'
        replacement = self.home / 'config-replacement.toml'
        shutil.copy2(config, replacement)
        replacement.replace(config)
        pins.write_text(json.dumps(proof | {'rollback': prior}))
        refused = self.run_cli(*args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Config identity changed without new project trust records', refused.stdout)
        self.assertFalse(self.state.exists())
        after_rollback = tomllib.loads(config.read_text())
        added_project = self.home / 'dev/new-trust'
        added_project.mkdir()
        after_rollback['projects'][str(added_project)] = {'trust_level': 'trusted'}
        config.write_text(GEN.toml_document(after_rollback))
        bindings['reviewed_machine_policy']['projects'] = after_rollback['projects']
        self.bindings.write_text(json.dumps(bindings))
        retry_proof = proof | {'rollback': prior, 'config_sha256': sha(config), 'bindings_sha256': sha(self.bindings)}
        pins.write_text(json.dumps(retry_proof))
        retry_baseline = self.snapshot()
        retry = self.success(self.run_cli(*args))['plan_digest']
        self.assert_restored_snapshot(retry_baseline)
        self.success(self.operation('apply', retry))
        self.success(self.operation('check', retry))
        self.assertEqual(tomllib.loads(config.read_text())['projects'], after_rollback['projects'])
        retry_scope = self.import_installer(self.payload).SCOPE
        with mock.patch.object(retry_scope, 'ROOT', self.payload):
            context = json.loads((self.payload / 'codex/.deployment.json').read_text())
            self.assertNotIn(added_project, retry_scope.helper_project_roots(after_rollback, context))
        binding = original_state / 'payload/codex/scripts/.hook-toolchain.json'
        self.assertTrue(binding.is_file())
        installer.verify_preserved_aikido(after_rollback, self.home, json.loads(binding.read_bytes()))
        with self.assertRaisesRegex(ValueError, 'Preserved helper Aikido launcher requires'):
            installer.verify_preserved_aikido(after_rollback, self.home, moved_toolchain)
        self.success(self.operation('rollback', retry))
        self.assert_restored_snapshot(retry_baseline)

        retry_receipt = {'state_dir': str(self.state), 'plan_sha256': retry,
                         'result_sha256': sha(self.state / 'result.json')}
        pins.write_text(json.dumps(retry_proof | {'rollback': retry_receipt}))
        self.state = self.home / 'installation/second-retry'
        self.payload = self.state / 'payload'
        repeat_args = (*args[:4], self.state, *args[5:])
        repeated = self.success(self.run_cli(*repeat_args))['plan_digest']
        repeat_policy = json.loads((self.payload / 'codex/.machine-policy.json').read_text())
        self.assertEqual(set(repeat_policy['native_only_projects']), {str(added_project), str(self.home / 'dev/example')})
        self.success(self.operation('apply', repeated))
        self.success(self.operation('rollback', repeated))
        self.assert_restored_snapshot(retry_baseline)

    def test_cutover_repeat_and_exact_managed_rollback(self):
        config = self.runtime / 'config.toml'
        original = config.read_text().replace('model_verbosity = "medium"', 'model_verbosity = "high"', 1)
        desktop = '[plugins."computer-use@openai-bundled"]\nenabled = false\n'
        config.write_text(original.replace('\n[desktop]\n', '\n' + desktop + '\n[desktop]\n', 1))
        self.before = self.snapshot()
        prepared = self.success(self.prepare())
        self.assertEqual(prepared['status'], 'prepared')
        self.assertEqual(self.snapshot(), self.before, 'Preparation must not install')
        origin = json.loads((self.state / 'origin.json').read_text())
        self.assertEqual(origin['revision'], self.source_revision)
        self.assertEqual(origin['tree'], self.source_tree)
        self.assertEqual(origin['files'], json.loads(
            (self.payload / 'codex/.public-source.json').read_text()))
        digest = prepared['plan_digest']
        applied = self.success(self.run_cli('apply', '--state-dir', self.state, '--plan-digest', digest))
        self.assertEqual(applied['status'], 'applied')
        self.assertFalse((self.runtime / 'scripts').is_symlink())
        self.assertFalse((self.runtime / 'model-catalogs').is_symlink())
        for name in ('hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'):
            self.assertTrue((self.runtime / name).is_dir())
            for source in (self.payload / 'codex' / name).rglob('*'):
                if source.is_file():
                    copied = self.runtime / name / source.relative_to(self.payload / 'codex' / name)
                    self.assertFalse(copied.is_symlink())
                    self.assertFalse(copied.samefile(source))
                    self.assertEqual(copied.read_bytes(), source.read_bytes())
        self.assertFalse((self.runtime / 'config.toml').is_symlink())
        self.assertFalse((self.runtime / 'hooks.json').is_symlink())
        installed = tomllib.loads(config.read_text())
        self.assertEqual(installed['model_verbosity'], 'high')
        self.assertEqual(installed['plugins']['computer-use@openai-bundled'],
                         tomllib.loads(desktop)['plugins']['computer-use@openai-bundled'])
        first = self.snapshot()
        self.success(self.run_cli('check', '--state-dir', self.state, '--plan-digest', digest))
        self.success(self.run_cli('apply', '--state-dir', self.state, '--plan-digest', digest))
        self.assertEqual(self.snapshot(), first)
        event = self.fixture.payload | {'transcript_path': str(self.runtime / 'sessions/synthetic.jsonl')}
        for command, decision in (('git status --short', None), ('git push --no-verify origin topic', 'deny'),
                                  ('gh pr create --base main', 'deny')):
            event['tool_input'] = {'command': command}
            hook = 'pr-readiness-guard.sh' if command.startswith('gh pr') else 'pre-tool-use-dispatch.sh'
            checked = subprocess.run(['bash', str(self.runtime / 'hooks' / hook)],
                input=json.dumps(event), env=self.installed_env(), cwd=self.payload,
                text=True, capture_output=True, timeout=20, check=False)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            actual = json.loads(checked.stdout).get('hookSpecificOutput', {}).get('permissionDecision')
            self.assertEqual(actual, decision)
        rolled = self.success(self.run_cli('rollback', '--state-dir', self.state, '--plan-digest', digest))
        self.assertEqual(rolled['status'], 'rolled_back')
        self.assert_restored_snapshot(self.before)
        self.success(self.run_cli('rollback', '--state-dir', self.state, '--plan-digest', digest))

    def second_installation(self):
        old = self.payload
        self.state = self.home / 'installation/two'
        self.payload = self.state / 'payload'
        values = json.loads(self.bindings.read_text())
        self.bindings.write_text(json.dumps({key: value.replace(str(old), str(self.payload))
                                            for key, value in values.items()}))

    def import_installer(self, root):
        spec = importlib.util.spec_from_file_location('copy_installation_probe', root / 'codex/scripts/install-codex.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        return installer

    def assert_source_isolation(self):
        bundle = getattr(type(self), '_source_bundle', None)
        sibling = self.home / 'sibling-source'
        self.clone_source(bundle or self.source_git('bundle', 'create', '-', '--branches', 'HEAD'), sibling)
        self.assertFalse((sibling / '.git/objects/info/alternates').exists())
        self.assertEqual(subprocess.check_output(['git', 'remote'], cwd=sibling, env=self.env, timeout=15), b'')
        head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=sibling, env=self.env, timeout=15)
        self.assertEqual(head.decode().strip(), self.source_revision)
        (sibling / 'codex/scripts/install-codex.py').write_text('changed in sibling\n')
        subprocess.run(['git', 'branch', 'sibling-only'], cwd=sibling, env=self.env, timeout=15, check=True)
        self.assertEqual(self.source_git('status', '--porcelain'), b'')
        self.assertEqual(self.source_git('branch', '--list', 'sibling-only'), b'')

    def test_source_candidate_requires_clean_exact_head_and_reads_git_objects(self):
        self.assert_source_isolation()
        installer = self.import_installer(self.source_root)
        source = self.home / 'reviewed-source'
        (source / 'scripts').mkdir(parents=True)
        (source / 'scripts/install-codex.py').write_text('reviewed installer\n')
        policy = source / 'policy.txt'
        reviewed = b'reviewed policy\n'
        policy.write_bytes(reviewed)
        subprocess.run(['git', 'init', '-q', str(source)], env=self.env,
            capture_output=True, timeout=15, check=True)
        subprocess.run(['git', '-C', str(source), 'add', '.'], env=self.env,
            capture_output=True, timeout=15, check=True)
        subprocess.run(['git', '-C', str(source), '-c', 'user.name=Dots Test',
            '-c', 'user.email=dots-test@example.invalid', 'commit', '-qm', 'reviewed'], env=self.env,
            capture_output=True, timeout=15, check=True)
        revision = subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'], env=self.env,
            text=True, capture_output=True, timeout=15, check=True).stdout.strip()
        candidate = installer.source_candidate(source, revision)
        rows = {row['path']: row for row in candidate['files']}
        self.assertEqual(candidate['revision'], revision)
        self.assertEqual(candidate['tree'], subprocess.run(
            ['git', '-C', str(source), 'rev-parse', f'{revision}^{{tree}}'], env=self.env,
            text=True, capture_output=True, timeout=15, check=True).stdout.strip())
        policy.write_text('dirty worktree policy\n')
        self.assertEqual(installer.source_blob(source, rows['policy.txt']), reviewed)
        with self.assertRaisesRegex(ValueError, 'no tracked or untracked changes'):
            installer.source_candidate(source, revision)
        policy.write_bytes(reviewed)
        untracked = source / 'scripts/untracked-policy.py'
        untracked.write_text('unreviewed policy\n')
        with self.assertRaisesRegex(ValueError, 'no tracked or untracked changes'):
            installer.source_candidate(source, revision)
        untracked.unlink()
        policy.write_text('next reviewed policy\n')
        subprocess.run(['git', '-C', str(source), 'add', 'policy.txt'], env=self.env,
            capture_output=True, timeout=15, check=True)
        subprocess.run(['git', '-C', str(source), '-c', 'user.name=Dots Test',
            '-c', 'user.email=dots-test@example.invalid', 'commit', '-qm', 'next'], env=self.env,
            capture_output=True, timeout=15, check=True)
        replacement = subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'], env=self.env,
            text=True, capture_output=True, timeout=15, check=True).stdout.strip()
        subprocess.run(['git', '-C', str(source), 'reset', '--hard', '-q', revision], env=self.env,
            capture_output=True, timeout=15, check=True)
        subprocess.run(['git', '-C', str(source), 'replace', revision, replacement], env=self.env,
            capture_output=True, timeout=15, check=True)
        replaced = installer.source_candidate(source, revision)
        self.assertEqual(replaced['tree'], candidate['tree'])
        self.assertEqual(installer.source_blob(source,
            {row['path']: row for row in replaced['files']}['policy.txt']), reviewed)
        subprocess.run(['git', '-C', str(source), 'replace', '-d', revision], env=self.env,
            capture_output=True, timeout=15, check=True)
        subprocess.run(['git', '-C', str(source), 'checkout', '-q', replacement], env=self.env,
            capture_output=True, timeout=15, check=True)
        with self.assertRaisesRegex(ValueError, 'must equal the checked-out HEAD'):
            installer.source_candidate(source, revision)

    def test_prepare_requires_explicit_source_revision(self):
        result = self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            source_pin=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('source revision', result.stdout)
        self.assertFalse(self.state.exists())

    def test_copy_publication_rejects_edit_after_apply_preflight(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.second_installation()
        self.success(self.prepare())
        installer = self.import_installer(self.payload)
        target = self.runtime / 'AGENTS.md'
        plan = json.loads((self.state / 'plan.json').read_text())
        before, expected = (plan[key]['AGENTS.md'] for key in ('before', 'expected'))
        target.chmod(0o600)
        target.write_text('Concurrent local edit must survive.\n')
        with mock.patch.dict(os.environ, self.installed_env(), clear=True):
            with self.assertRaisesRegex(ValueError, 'changed after preparation'):
                installer.publish_copy(self.state, {'name': 'AGENTS.md', 'source': 'codex/AGENTS.md'},
                                       expected, before, None)
        self.assertEqual(target.read_text(), 'Concurrent local edit must survive.\n')

    def test_apply_rejects_an_equivalent_directory_replaced_after_prepare(self):
        first = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first))
        self.second_installation()
        digest = self.success(self.prepare())['plan_digest']
        target = self.runtime / 'instructions'
        parked = self.home / 'prepared-instructions'
        mode = target.stat().st_mode & 0o777
        target.chmod(mode | 0o200)
        target.rename(parked)
        parked.chmod(mode)
        shutil.copytree(parked, target)
        inode = target.stat().st_ino
        refused = self.packaged_operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Managed target changed after preparation: instructions', refused.stdout)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertNotEqual(parked.stat().st_ino, inode)

    def test_prepare_rejects_drift_during_package_assembly(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.second_installation()
        installer = self.import_installer(self.source_root)
        source_candidate = installer.source_candidate
        target = self.runtime / 'AGENTS.md'
        def change_after_initial_check(source, revision):
            result = source_candidate(source, revision)
            target.chmod(0o600)
            target.write_text('Edit during preparation must survive.\n')
            return result
        arguments = SimpleNamespace(home=self.home, mode='rehearsal', state_dir=self.state,
                                    bindings=self.bindings, braid_bin=self.fixture.bin / 'braid',
                                    source_revision=self.source_revision,
                                    previous_desktop_review_sha256=None)
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(
                installer, 'source_candidate', side_effect=change_after_initial_check):
            with self.assertRaisesRegex(ValueError, 'Preparation refused'):
                installer.assemble(arguments)
        self.assertEqual(target.read_text(), 'Edit during preparation must survive.\n')
        diagnostic = json.loads((self.state / 'diagnostic.json').read_text())
        self.assertIn('Runtime drift', diagnostic['stdout'])
        self.assertFalse((self.state / 'plan.json').exists())

    def test_absent_target_recovery_preserves_a_racing_directory_edit(self):
        installer = self.import_installer(ROOT)
        directory = self.home / 'tmp/model-catalogs'
        directory.mkdir()
        (directory / 'original.json').write_text('original')
        before = installer.describe(directory)
        recovery = self.home / 'tmp/recovery'
        recovery.mkdir()
        rename = installer.rename_absent
        def concurrent_write(source, destination):
            (source / 'new-local.json').write_text('must survive')
            rename(source, destination)
        with mock.patch.object(installer, 'rename_absent', side_effect=concurrent_write):
            with self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved'):
                installer.retire_created_target(directory, recovery, before)
        journal = recovery / 'rollback-copy-publication.json'
        self.assertTrue(journal.is_file())
        self.assertFalse(directory.exists())
        with self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved'):
            installer.recover_copied_publication(
                recovery, directory.parent, {directory.name: before},
                {directory.name: {'kind': 'absent'}}, rollback=True)
        self.assertTrue(journal.is_file())
        held = list(recovery.glob('.restore-created-*/model-catalogs'))
        self.assertEqual(len(held), 1)
        self.assertEqual((held[0] / 'new-local.json').read_text(), 'must survive')
        self.assertEqual((held[0] / 'original.json').read_text(), 'original')
        self.fixture.assert_preserved(self)

    def test_copies_preserve_nested_directory_modes(self):
        installer = self.import_installer(ROOT)
        source = self.home / 'tmp/source/scripts'
        nested = source / 'nested'
        nested.mkdir(parents=True)
        source.chmod(0o700)
        nested.chmod(0o700)
        (nested / 'data.txt').write_text('synthetic')
        target = self.home / 'tmp/destination/scripts'
        target.parent.mkdir()
        installer.copy_resource(source, target)
        self.assertEqual(installer.describe(source), installer.describe(target))
        self.assertEqual((target / 'nested').stat().st_mode & 0o777, 0o700)

    def test_linux_rename_modes_are_journalled_and_restored_on_error(self):
        installer = self.import_installer(ROOT)
        state = self.home / 'tmp/linux-rename'
        staged = state / '.copy-test/scripts'
        target = self.home / 'tmp/runtime/scripts'
        staged.mkdir(parents=True)
        target.mkdir(parents=True)
        staged.chmod(0o500)
        target.chmod(0o500)
        with mock.patch.object(installer.sys, 'platform', 'linux'):
            with self.assertRaisesRegex(RuntimeError, 'synthetic failure'):
                with installer.renameable_directories(state, staged, target):
                    self.assertEqual(staged.stat().st_mode & 0o777, 0o700)
                    self.assertEqual(target.stat().st_mode & 0o777, 0o700)
                    self.assertTrue((state / 'rename-modes.json').exists())
                    raise RuntimeError('synthetic failure')
        self.assertEqual(staged.stat().st_mode & 0o777, 0o500)
        self.assertEqual(target.stat().st_mode & 0o777, 0o500)
        self.assertFalse((state / 'rename-modes.json').exists())
        self.fixture.assert_preserved(self)

    @unittest.skipUnless(sys.platform == 'darwin' or sys.platform.startswith('linux'),
                         'Atomic directory exchange is supported on macOS and Linux')
    def test_killed_directory_swap_recovers_modes_before_and_after_exchange(self):
        installer = self.import_installer(ROOT)
        for phase in ('before', 'after'):
            with self.subTest(phase=phase):
                state = self.home / 'tmp' / phase
                staged = state / '.copy-kill/scripts'
                runtime = self.home / 'tmp' / ('runtime-' + phase)
                target = runtime / 'scripts'
                staged.mkdir(parents=True)
                target.mkdir(parents=True)
                (staged / 'identity.txt').write_text('new')
                (target / 'identity.txt').write_text('old')
                staged.chmod(0o500)
                target.chmod(0o500)
                probe = """import ctypes, importlib.util, os, signal, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('rename_kill_probe', sys.argv[1])
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
state, staged, target = map(Path, sys.argv[2:5])
with installer.renameable_directories(state, staged, target):
    if sys.argv[5] == 'after':
        library = ctypes.CDLL(None, use_errno=True)
        if sys.platform == 'darwin':
            rename = library.renamex_np
            rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            result = rename(os.fsencode(staged), os.fsencode(target), 2)
        else:
            rename = library.renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            result = rename(-100, os.fsencode(staged), -100, os.fsencode(target), 2)
        assert result == 0
    os.kill(os.getpid(), signal.SIGKILL)
"""
                result = subprocess.run([sys.executable, '-B', '-c', probe,
                    str(ROOT / 'codex/scripts/install-codex.py'), str(state), str(staged), str(target), phase],
                    env=self.env, text=True, capture_output=True, timeout=20, check=False)
                self.assertEqual(result.returncode, -9, result.stdout + result.stderr)
                self.assertEqual(staged.stat().st_mode & 0o777, 0o700)
                self.assertEqual(target.stat().st_mode & 0o777, 0o700)
                self.assertTrue((state / 'rename-modes.json').exists())
                installer.recover_rename_permissions(state, runtime)
                self.assertEqual(staged.stat().st_mode & 0o777, 0o500)
                self.assertEqual(target.stat().st_mode & 0o777, 0o500)
                self.assertEqual((target / 'identity.txt').read_text(), 'new' if phase == 'after' else 'old')
                self.assertFalse((state / 'rename-modes.json').exists())

    def test_child_python_ignores_virtual_environment_launcher(self):
        installer = self.import_installer(ROOT)
        launcher = self.home / 'venv-python'
        launcher.symlink_to(sys.executable)
        protected = '/opt/dots-hook-tools/' + 'a' * 64 + '/bin'
        with (mock.patch.object(sys, 'executable', str(launcher)),
              mock.patch.object(installer, 'hook_toolchain_snapshot', return_value={'bin_dir': protected})):
            self.assertEqual(installer.protected_python_command('selected.py'),
                             [protected + '/python3', '-I', '-B', 'selected.py'])

    def test_copied_helpers_resolve_the_installed_source(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        environment = self.installed_env()
        environment.pop('CODEX_CONFIG_SOURCE_ROOT', None)
        environment.pop('CODEX_VALIDATION_PYTHON', None)
        # Exercise a mise-only installation without the optional named venv.
        known_python = self.home / '.local/share/mise/installs/python/3.14.4/bin/python3'
        known_python.parent.mkdir(parents=True)
        known_python.write_text('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' "$@"\n')
        known_python.chmod(0o700)
        shadow = self.home / 'untrusted-tools'
        shadow.mkdir()
        marker = self.home / 'untrusted-tool-ran'
        for name in ('python3', 'dirname', 'git', 'jq'):
            shim = shadow / name
            shim.write_text('#!/bin/sh\n/usr/bin/touch ' + shlex.quote(str(marker)) + '\nexit 75\n')
            shim.chmod(0o700)
        environment['PATH'] = str(shadow) + ':' + environment['PATH']
        commands = [
            [sys.executable, '-B', str(self.runtime / 'scripts/validate-codex-config.py')],
            [sys.executable, '-B', str(self.runtime / 'scripts/validate-execpolicy-rules.py'), '--static-only'],
            ['/bin/bash', '-p', str(self.runtime / 'scripts/audit-codex-symlinks.sh')],
            ['/bin/bash', '-p', str(self.runtime / 'scripts/reconcile-config-projection.sh'), '--check', '--scope', 'codex'],
        ]
        for command in commands:
            with self.subTest(command=command):
                result = subprocess.run(command, env=environment, cwd=self.home / 'tmp',
                    text=True, capture_output=True, timeout=60, check=False)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(marker.exists())
                self.assertFalse(list((self.runtime / 'scripts').rglob('*.pyc')))
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before)

    def test_reviewed_desktop_update_preserves_accepted_state_and_rollback(self):
        first_digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first_digest))
        first_state = self.state
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', first_digest))['review_sha256']
        self.assertNotEqual(self.operation('check', first_digest).returncode, 0)
        observed = self.snapshot()
        self.second_installation()
        result = self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
            '--mode', 'rehearsal', '--previous-desktop-review-sha256', pin)
        digest = self.success(result)['plan_digest']
        self.assertEqual(self.snapshot(), observed)
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        current = tomllib.loads((self.runtime / 'config.toml').read_text())
        previous = tomllib.loads(observed['config.toml'][1].decode())
        for key in ('notify', 'mcp_servers', 'desktop', 'plugins', 'marketplaces'):
            if key == 'mcp_servers':
                self.assertEqual(current[key]['node_repl'], previous[key]['node_repl'])
            else:
                self.assertEqual(current[key], previous[key])
        config = self.runtime / 'config.toml'
        accepted = config.read_bytes()
        pending = self.state / 'desktop-review.json'
        pending.write_text('{}')
        command = [sys.executable, '-B', str(self.payload / 'codex/scripts/repair-runtime-config-drift.py'),
                   '--config-path', str(config), '--repair', '--json']
        result = subprocess.run(command, cwd=self.payload, env=self.installed_env(),
                                capture_output=True, text=True, timeout=30, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(config.read_bytes(), accepted)
        pending.unlink()
        current['notify'].append('unapproved-newer-registration')
        config.write_text(GEN.toml_document(current))
        newer = config.read_bytes()
        result = subprocess.run(command, cwd=self.payload, env=self.installed_env(),
                                capture_output=True, text=True, timeout=30, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(config.read_bytes(), newer)
        config.write_bytes(accepted)
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(observed)
        self.success(self.run_cli('check', '--state-dir', first_state,
            '--plan-digest', first_digest, '--desktop-review-sha256', pin))

    def test_empty_followup_review_preserves_effective_desktop_state(self):
        first = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', first))['review_sha256']
        self.second_installation()
        prepared = self.success(self.run_cli('prepare', '--home', self.home,
            '--state-dir', self.state, '--bindings', self.bindings,
            '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--previous-desktop-review-sha256', pin))
        second = prepared['plan_digest']
        self.success(self.operation('apply', second))
        reviewed = self.success(self.operation('prepare-desktop-review', second))
        self.assertEqual(reviewed['changed_paths'], [])
        previous = (self.runtime / 'config.toml').read_text()
        old_payload = self.payload
        self.state = self.home / 'installation/three'
        self.payload = self.state / 'payload'
        values = json.loads(self.bindings.read_text())
        self.bindings.write_text(json.dumps({key:value.replace(str(old_payload), str(self.payload))
                                            for key,value in values.items()}))
        third = self.success(self.run_cli('prepare', '--home', self.home,
            '--state-dir', self.state, '--bindings', self.bindings,
            '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--previous-desktop-review-sha256', reviewed['review_sha256']))['plan_digest']
        self.success(self.operation('apply', third))
        self.success(self.operation('check', third))
        installer = self.import_installer(self.payload)
        compat = installer.module('third_generation_compat', self.payload / 'codex/scripts/desktop_compatibility.py')
        expected = tomllib.loads(previous.replace(str(old_payload), str(self.payload)))
        actual = tomllib.loads((self.runtime / 'config.toml').read_text())
        self.assertTrue(compat.equal(actual, expected), 'An empty follow-up review must retain all accepted Desktop values and absences')
        preserved = self.snapshot()
        for name in ('config.toml', '.deployment.json'):
            path = old_payload / 'codex' / name
            raw, mode = path.read_bytes(), path.stat().st_mode & 0o777
            try:
                path.chmod(0o600)
                if name == 'config.toml':
                    path.write_bytes(raw + b'\n# tampered prior canonical input\n')
                else:
                    marker = json.loads(raw)
                    marker['files'] = []
                    path.write_text(json.dumps(marker))
                with mock.patch.dict(os.environ, self.installed_env(), clear=True):
                    with self.assertRaisesRegex(ValueError, 'Previous Desktop (canonical input|package inventory) changed'):
                        installer.packaged_previous_review()
                self.assertEqual(self.snapshot(), preserved)
            finally:
                path.write_bytes(raw)
                path.chmod(mode)

    def test_reviewed_update_restart_review_uses_overlay_baseline(self):
        first_digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first_digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', first_digest))['review_sha256']
        previous = self.snapshot()
        self.second_installation()
        digest = self.success(self.prepare_reviewed_update(pin))['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        reformatted = config.read_bytes() + b'\n# Desktop formatting only\n'
        changed = tomllib.loads(reformatted.decode())
        changed['sandbox_mode'] = 'read-only'
        config.write_text(GEN.toml_document(changed))
        semantic_drift = self.snapshot()
        self.assertNotEqual(self.operation('prepare-desktop-review', digest).returncode, 0)
        self.assertFalse((self.state / 'desktop-review.json').exists())
        self.assertEqual(self.snapshot(), semantic_drift)
        config.write_bytes(reformatted)
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        proposal = self.success(self.operation('prepare-desktop-review', digest))
        self.assertEqual(proposal['changed_paths'], [])
        self.assertEqual(config.read_bytes(), reformatted)
        rollback = json.loads((self.state / 'desktop-review.json').read_text())['rollback']
        self.assertEqual(tomllib.loads(rollback), tomllib.loads(previous['config.toml'][1].decode()))
        previous['config.toml'] = ('file', rollback.encode())
        review = proposal['review_sha256']
        self.success(self.run_cli('check', '--state-dir', self.state, '--plan-digest', digest,
                                 '--desktop-review-sha256', review))
        config.write_text(GEN.toml_document(changed))
        semantic_drift = self.snapshot()
        self.assertNotEqual(self.run_cli('check', '--state-dir', self.state, '--plan-digest', digest,
                                        '--desktop-review-sha256', review).returncode, 0)
        self.assertNotEqual(self.run_cli('rollback', '--state-dir', self.state, '--plan-digest', digest,
                                        '--desktop-review-sha256', review).returncode, 0)
        self.assertEqual(self.snapshot(), semantic_drift)
        config.write_bytes(reformatted)
        self.success(self.run_cli('rollback', '--state-dir', self.state, '--plan-digest', digest,
                                 '--desktop-review-sha256', review))
        self.assert_restored_snapshot(previous)

    def formatting_review_args(self, digest):
        import hashlib
        plan = json.loads((self.state / 'plan.json').read_text())
        return ('prepare-formatting-review', '--state-dir', self.state, '--plan-digest', digest,
                '--package-digest', plan['package_digest'], '--expected-config-sha256',
                plan['expected']['config.toml']['sha256'], '--observed-config-sha256',
                hashlib.sha256((self.runtime / 'config.toml').read_bytes()).hexdigest())

    def test_external_formatting_review_pins_chain_and_refusals(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        prior_state = self.state
        self.second_installation()
        digest = self.success(self.prepare_reviewed_update(pin))['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        config.write_bytes(config.read_bytes() + b'\n# harmless formatting\n')
        formatted = config.read_bytes()
        config_mode = config.stat().st_mode & 0o777
        args = self.formatting_review_args(digest)

        def refused(arguments=args):
            before = self.snapshot()
            result = self.run_cli(*arguments)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertFalse((self.state / 'desktop-review.json').exists())
            self.assertEqual(self.snapshot(), before)

        for index in (4, 6, 8, 10):
            with self.subTest(pin_index=index):
                changed = list(args)
                changed[index] = '0' * 64
                refused(changed)
        data = tomllib.loads(formatted.decode())
        data['features']['multi_agent_v2']['enabled'] = 1  # Python bool == int must not clear a policy change.
        config.write_text(GEN.toml_document(data))
        refused(self.formatting_review_args(digest))
        config.write_bytes(formatted)
        review = prior_state / 'desktop-review.json'
        original = review.read_bytes()
        review.write_bytes(original + b'\n')
        refused()
        review.write_bytes(original)
        plan_alias = self.home / 'shared-plan.json'
        os.link(self.state / 'plan.json', plan_alias)
        refused()
        plan_alias.unlink()
        config.unlink()
        config.symlink_to(self.home / 'other-config.toml')
        (self.home / 'other-config.toml').write_bytes(formatted)
        refused()
        config.unlink()
        config.write_bytes(formatted)
        config.chmod(config_mode)
        proposal = self.success(self.run_cli(*args))
        self.assertEqual(proposal['changed_paths'], [])
        self.assertEqual(config.read_bytes(), formatted)
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        self.success(self.run_cli('check', '--state-dir', self.state, '--plan-digest', digest,
                                 '--desktop-review-sha256', proposal['review_sha256']))

    def test_external_formatting_review_rechecks_late_evidence(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        prior_state = self.state
        self.second_installation()
        digest = self.success(self.prepare_reviewed_update(pin))['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        config.write_bytes(config.read_bytes() + b'\n# formatting\n')
        options = self.formatting_review_args(digest)
        arguments = SimpleNamespace(plan_digest=options[4], package_digest=options[6],
                                    expected_config_sha256=options[8], observed_config_sha256=options[10])
        installer = self.import_installer(self.source_root)
        verify = installer.verified_public_payload
        for path in (config, self.runtime / 'AGENTS.md', self.state / 'plan.json',
                     self.state / 'result.json', prior_state / 'desktop-review.json',
                     self.payload / 'codex/.deployment.json', self.payload / 'README.md'):
            with self.subTest(path=path.name):
                original, mode = path.read_bytes(), path.stat().st_mode & 0o777
                calls = []

                def race(*args, **kwargs):
                    result = verify(*args, **kwargs)
                    calls.append(None)
                    if len(calls) == 2:
                        path.chmod(0o600)
                        path.write_bytes(original + b'\n')
                        path.chmod(mode)
                    return result

                try:
                    with mock.patch.dict(os.environ, self.installed_env(), clear=True), \
                            mock.patch.object(installer, 'verified_public_payload', side_effect=race):
                        with self.assertRaises(ValueError):
                            installer.prepare_formatting_review(arguments, self.state)
                    self.assertEqual(len(calls), 2)
                    self.assertFalse((self.state / 'desktop-review.json').exists())
                    self.assertEqual(path.read_bytes(), original + b'\n')
                finally:
                    path.chmod(0o600)
                    path.write_bytes(original)
                    path.chmod(mode)

    def test_external_presentation_review_preserves_only_selected_themes(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        self.second_installation()
        digest = self.success(self.prepare_reviewed_update(pin))['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        data = tomllib.loads(config.read_text())
        data['desktop'].pop('appearanceDarkChromeTheme', None)
        data['desktop'].pop('appearanceDarkCodeThemeId')
        config.write_text(GEN.toml_document(data))
        selected = config.read_bytes()

        def arguments():
            options = list(self.formatting_review_args(digest))
            options[0] = 'prepare-presentation-review'
            return options

        self.assertNotEqual(self.run_cli(*self.formatting_review_args(digest)).returncode, 0)
        for section, key, value in (('plugins', 'computer-history@openai-bundled', {'enabled': False}),
                                    (None, 'sandbox_mode', 'read-only')):
            changed = tomllib.loads(selected.decode())
            target = changed if section is None else changed[section]
            target[key] = value
            config.write_text(GEN.toml_document(changed))
            snapshot = self.snapshot()
            self.assertNotEqual(self.run_cli(*arguments()).returncode, 0)
            self.assertFalse((self.state / 'desktop-review.json').exists())
            self.assertEqual(self.snapshot(), snapshot)
        config.write_bytes(selected)
        snapshot = self.snapshot()
        proposal = self.success(self.run_cli(*arguments()))
        self.assertTrue(proposal['changed_paths'])
        self.assertTrue(all(path in [['desktop', 'appearanceDarkChromeTheme'],
                                    ['desktop', 'appearanceDarkCodeThemeId']]
                            for path in proposal['changed_paths']))
        self.assertEqual(self.snapshot(), snapshot)
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        self.success(self.run_cli('check', '--state-dir', self.state, '--plan-digest', digest,
                                 '--desktop-review-sha256', proposal['review_sha256']))
        self.assertEqual(config.read_bytes(), selected)

    def legacy_usage_binding(self, source):
        assembly = source / 'codex/scripts/installation_assembly.py'
        installer = source / 'codex/scripts/install-codex.py'
        normalisation = "effective_bindings['value_0007'] = str(usage_root.resolve())"
        self.assertEqual(assembly.read_text().count(normalisation), 1)
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (assembly, installer)}
        assembly.write_text(assembly.read_text().replace(normalisation, "effective_bindings['value_0007'] = str(usage_root)"))
        self.assertEqual(installer.read_text().count(before[assembly]), 1)
        installer.write_text(installer.read_text().replace(before[assembly], hashlib.sha256(assembly.read_bytes()).hexdigest()))
        manifest = source / 'codex/templates/projection-provenance.json'
        text = manifest.read_text()
        for path, digest in before.items():
            self.assertEqual(text.count(digest), 1)
            text = text.replace(digest, hashlib.sha256(path.read_bytes()).hexdigest())
        manifest.write_text(text)

    def legacy_reviewed_state(self):
        """Build two real old-policy generations, never copy caller runtime state."""
        self.require_operator_toolchain()
        source = self.home / 'legacy-source'
        source.mkdir()
        installer = self.import_installer(self.source_root)
        for row in installer.public_files(self.source_root):
            target = source / row['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.source_root / row['path'], target)
        # Historical generations used literal usage bindings. Do not silently
        # retrofit the new ordinary-prepare alias normalisation into the past.
        self.legacy_usage_binding(source)
        bundle_path = source / 'codex/templates/policy-bundle.json'
        bundle = json.loads(bundle_path.read_text())
        legacy = json.loads((ROOT / 'tests/fixtures/legacy-root-preferences.json').read_text())
        # Change the shared leaves in their owning file, keeping private slots disjoint.
        public_path = source / 'codex/config.toml'
        shared = tomllib.loads(public_path.read_text())
        shared['model'] = legacy['model']
        shared['model_reasoning_effort'] = legacy['model_reasoning_effort']
        shared['desktop'].update(legacy['desktop'])
        shared['desktop'].pop('autoArchiveAfterDays')
        public_path.write_text(GEN.toml_document(shared))
        bundle['config']['marketplaces']['openai-primary-runtime']['last_updated'] = '2026-07-04T17:07:48Z'
        for key in ('@local:value_0174', '@local:value_0175', '@local:value_0176', '@local:value_0177'):
            bundle['config']['projects'].pop(key)
        bundle_path.write_text(json.dumps(bundle))
        subprocess.run(['git', 'init', '-q', str(source)], env=self.env, check=True, capture_output=True)
        subprocess.run(['git', '-C', str(source), 'add', '.'], env=self.env, check=True, capture_output=True)
        subprocess.run(['git', '-C', str(source), '-c', 'user.name=Dots Test',
            '-c', 'user.email=dots-test@example.invalid', 'commit', '-qm', 'legacy installation source'],
            env=self.env, check=True, capture_output=True)
        legacy_revision = subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'],
            env=self.env, check=True, capture_output=True, text=True).stdout.strip()
        values = json.loads(self.bindings.read_text())
        projects = [values.pop(key) for key in ('value_0174', 'value_0175', 'value_0176', 'value_0177')]
        self.bindings.write_text(json.dumps(values))

        def source_cli(*args):
            self.require_operator_toolchain()
            if args and args[0] == 'prepare':
                args = (*args, '--source-revision', legacy_revision)
            return subprocess.run([sys.executable, '-B', str(source / 'codex/scripts/install-codex.py'),
                *map(str, args)], cwd=source, env=self.env, text=True, capture_output=True,
                timeout=180, check=False)

        digest = self.success(source_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal'))['plan_digest']
        self.success(self.packaged_operation('apply', digest))
        self.desktop_restart()
        config = self.runtime / 'config.toml'
        selected = tomllib.loads(config.read_text())
        selected['hooks'] = {'state': {
            str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0':
                {'enabled': True, 'trusted_hash': 'sha256:' + 'a' * 64},
            str(self.runtime / 'hooks.json') + ':session_start:0:0':
                {'enabled': True, 'trusted_hash': 'sha256:' + 'b' * 64},
        }}
        config.write_text(GEN.toml_document(selected))
        pin = self.success(self.packaged_operation('prepare-desktop-review', digest))['review_sha256']
        self.second_installation()
        digest = self.success(source_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--previous-desktop-review-sha256', pin))['plan_digest']
        self.success(self.packaged_operation('apply', digest))
        return digest, projects

    def packaged_operation(self, operation, digest):
        self.require_operator_toolchain()
        return subprocess.run([*fixture_installer(self.payload),
            operation, '--state-dir', str(self.state), '--plan-digest', digest], cwd=self.payload,
            env=self.installed_env(), text=True, capture_output=True, timeout=180, check=False)

    def test_policy_transition_preserves_selected_preferences_and_exact_rollback(self):
        import hashlib
        previous_digest, projects = self.legacy_reviewed_state()
        previous_state, previous_payload = self.state, self.payload
        config = self.runtime / 'config.toml'
        selected = tomllib.loads(config.read_text())
        selected['model'] = 'gpt-6-astra'
        selected['model_reasoning_effort'] = 'high'
        selected['desktop'].pop('appearanceDarkChromeTheme', None)
        selected['desktop']['appearanceDarkCodeThemeId'] = 'codex'
        selected['desktop']['autoArchiveAfterDays'] = 1
        del selected['marketplaces']['openai-primary-runtime']['last_updated']
        for project in projects:
            selected['projects'][project] = {'trust_level': 'trusted'}
        config.write_text(GEN.toml_document(selected))
        before = self.snapshot()
        previous_plan = json.loads((self.state / 'plan.json').read_text())
        self.state = self.home / 'installation/three'
        self.payload = self.state / 'payload'
        values = {key: value.replace(str(previous_payload), str(self.payload))
                  for key, value in json.loads(self.bindings.read_text()).items()}
        values.update(dict(zip(('value_0174', 'value_0175', 'value_0176', 'value_0177'), projects)))
        self.bindings.write_text(json.dumps(values))
        args = ('prepare-policy-update', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--bindings-sha256', hashlib.sha256(self.bindings.read_bytes()).hexdigest(),
            '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
            '--previous-plan-digest', previous_digest, '--previous-package-digest', previous_plan['package_digest'],
            '--previous-marker-sha256', hashlib.sha256((previous_payload / 'codex/.deployment.json').read_bytes()).hexdigest(),
            '--previous-expected-config-sha256', previous_plan['expected']['config.toml']['sha256'],
            '--previous-observed-config-sha256', hashlib.sha256(config.read_bytes()).hexdigest())
        for flag in ('--bindings-sha256', '--previous-plan-digest', '--previous-package-digest',
                     '--previous-marker-sha256', '--previous-expected-config-sha256',
                     '--previous-observed-config-sha256'):
            with self.subTest(wrong_pin=flag):
                changed = list(args)
                changed[changed.index(flag) + 1] = '0' * 64
                self.assertNotEqual(self.run_cli(*changed).returncode, 0)
                self.assertFalse(self.state.exists())
                self.assertEqual(self.snapshot(), before)
        selected_bytes = config.read_bytes()
        for mutation in ('extra-project', 'changed-trust', 'removed-trust', 'unselected-policy',
                         'archive-bool', 'archive-other-int', 'metadata-value', 'metadata-bool',
                         'metadata-source', 'metadata-type', 'metadata-other-marketplace'):
            with self.subTest(runtime_drift=mutation):
                drift = tomllib.loads(selected_bytes.decode())
                existing = next(path for path in drift['projects'] if path not in projects)
                if mutation == 'extra-project':
                    drift['projects'][str(self.home / 'unselected')] = {'trust_level': 'trusted'}
                elif mutation == 'changed-trust':
                    drift['projects'][existing]['trust_level'] = 'untrusted'
                elif mutation == 'removed-trust':
                    del drift['projects'][existing]
                elif mutation == 'archive-bool':
                    drift['desktop']['autoArchiveAfterDays'] = True
                elif mutation == 'archive-other-int':
                    drift['desktop']['autoArchiveAfterDays'] = 2
                elif mutation in ('metadata-value', 'metadata-bool'):
                    drift['marketplaces']['openai-primary-runtime']['last_updated'] = (
                        True if mutation == 'metadata-bool' else '2026-07-04T17:07:48Z')
                elif mutation == 'metadata-source':
                    drift['marketplaces']['openai-primary-runtime']['source'] += '/changed'
                elif mutation == 'metadata-type':
                    drift['marketplaces']['openai-primary-runtime']['source_type'] = 'git'
                elif mutation == 'metadata-other-marketplace':
                    other = next(key for key in drift['marketplaces'] if key != 'openai-primary-runtime')
                    drift['marketplaces'][other]['last_updated'] = '2026-07-04T17:07:48Z'
                else:
                    drift['approval_policy'] = 'never'
                config.write_text(GEN.toml_document(drift))
                changed = list(args)
                changed[-1] = hashlib.sha256(config.read_bytes()).hexdigest()
                snapshot = self.snapshot()
                self.assertNotEqual(self.run_cli(*changed).returncode, 0)
                self.assertFalse(self.state.exists())
                self.assertEqual(self.snapshot(), snapshot)
                config.write_bytes(selected_bytes)
        alias = self.home / 'config-hardlink'
        os.link(config, alias)
        self.assertNotEqual(self.run_cli(*args).returncode, 0)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.snapshot(), before)
        alias.unlink()
        installer = self.import_installer(self.source_root)
        generator = installer.module('transition_generation_race', self.source_root / 'scripts/generate-codex-policy.py')
        render = generator.render
        binding_bytes = self.bindings.read_bytes()
        def changed_bindings(path):
            rendered = render(path)
            path.write_bytes(binding_bytes + b' ')
            return rendered
        admission_args = SimpleNamespace(home=self.home, state_dir=self.state, mode='rehearsal',
            bindings=self.bindings, previous_desktop_review_sha256=None)
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(installer, 'module', return_value=generator), \
                mock.patch.object(generator, 'render', side_effect=changed_bindings), \
                self.assertRaisesRegex(ValueError, 'bindings changed during generation'):
            installer.assemble(admission_args, policy_update=True)
        self.bindings.write_bytes(binding_bytes)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.snapshot(), before)
        digest = self.success(self.run_cli(*args))['plan_digest']
        self.assertEqual(self.snapshot(), before)
        proof = json.loads((self.payload / 'codex/.policy-transition.json').read_text())
        canonical = tomllib.loads((self.payload / 'codex/config.toml').read_text())
        self.assertEqual(canonical['shell_environment_policy']['set']['CODEX_POLICY_SOURCE'],
                         str(self.payload / 'codex'))
        packaged = (self.payload / 'codex/config.toml').read_bytes()
        self.assertEqual(proof['canonical_sha256'], hashlib.sha256(packaged).hexdigest())
        for key, value in (('schema_version', True), ('previous', []), ('approved_projects', 'bad')):
            with self.subTest(malformed_proof=key), \
                    self.assertRaisesRegex(ValueError, 'Invalid canonical policy transition proof'):
                installer.validate_policy_transition(self.home, dict(proof, **{key: value}),
                    (self.payload / 'codex/config.toml').read_text())
        for value in ('malformed', []):
            with self.subTest(malformed_projects=value):
                malformed = dict(canonical, projects=value)
                raw = GEN.toml_document(malformed)
                bound = dict(proof, canonical_sha256=hashlib.sha256(raw.encode()).hexdigest())
                with mock.patch.dict(os.environ, self.env, clear=True), \
                        self.assertRaisesRegex(ValueError, 'project trust must be a table'):
                    installer.validate_policy_transition(self.home, bound, raw)
        for path in (config, self.runtime / '.dots-package.json', self.runtime / 'AGENTS.md', previous_state / 'result.json',
                     previous_payload / 'codex/.previous-desktop-review.json'):
            with self.subTest(apply_race=path.name):
                raw, metadata = path.read_bytes(), path.stat()
                path.chmod(0o600)
                path.write_bytes(raw + b'\n ')
                snapshot = self.snapshot()
                self.assertNotEqual(self.operation('apply', digest).returncode, 0)
                self.assertEqual(self.snapshot(), snapshot)
                path.write_bytes(raw)
                path.chmod(metadata.st_mode & 0o777)
                os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        # Fail at the existing real projector boundary, then retry the prepared
        # transition with its partially published config and managed resources.
        installer = self.import_installer(self.payload)
        with mock.patch.dict(
                os.environ, self.installed_env(), clear=True), mock.patch.dict(sys.modules), mock.patch.object(
                installer, 'projector', side_effect=ValueError('synthetic projector refusal')):
            sys.modules.pop('migration_scope', None)
            with self.assertRaisesRegex(ValueError, 'synthetic projector refusal'):
                installer.apply(self.state, digest)
        self.assertEqual(json.loads((self.state / 'result.json').read_text())['status'], 'failed')
        self.assertNotEqual(self.snapshot(), before)
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        actual = tomllib.loads(config.read_text())
        for key in ('model', 'model_reasoning_effort', 'desktop'):
            self.assertEqual(actual[key], selected[key])
        for project in projects:
            self.assertEqual(actual['projects'][project], selected['projects'][project])
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(before)
        old_check = subprocess.run([*fixture_installer(previous_payload),
            'check', '--state-dir', str(previous_state), '--plan-digest', previous_digest],
            cwd=previous_payload, env=self.env | {'CODEX_CONFIG_SOURCE_ROOT': str(previous_payload / 'codex')},
            text=True, capture_output=True, timeout=30, check=False)
        self.assertNotEqual(old_check.returncode, 0)

    def prepare_usage_policy_update(self, *, disable_hooks=False, additional_project=False,
                                   bind_additional_project=True, desktop_preferences=False):
        import hashlib
        shutil.rmtree((self.runtime / 'usage-data').resolve())
        previous_digest, projects = self.legacy_reviewed_state()
        previous_payload = self.payload
        previous_plan = json.loads((self.state / 'plan.json').read_text())
        config = self.runtime / 'config.toml'
        previous_config = config.read_bytes()
        selected = tomllib.loads(config.read_text())
        extra = str(self.home / 'Documents/Codex/another-workspace')
        if additional_project:
            Path(extra).mkdir(parents=True)
            selected['projects'][extra] = {'trust_level': 'trusted'}
        selected['model'] = 'gpt-6-astra'
        selected['model_reasoning_effort'] = 'high'
        selected['desktop'].pop('appearanceDarkChromeTheme', None)
        selected['desktop']['appearanceDarkCodeThemeId'] = 'codex'
        selected['desktop']['autoArchiveAfterDays'] = 1
        del selected['marketplaces']['openai-primary-runtime']['last_updated']
        for project in projects:
            selected['projects'][project] = {'trust_level': 'trusted'}
        if disable_hooks:
            for entry in selected['hooks']['state'].values():
                entry['enabled'] = False
        config.write_text(GEN.toml_document(selected))
        if desktop_preferences:
            selected['desktop']['git-commit-instructions'] = 'Use a specific subject.\nExplain the change.'
            selected['model'] = 'gpt-6-sol'
            selected['model_reasoning_effort'] = 'low'
            selected['desktop']['daybreak-enabled'] = {
                'accountId': 'synthetic-account', 'userId': 'synthetic-user', 'enabled': False}
            selected['sandbox_mode'] = 'workspace-write'
            selected['sandbox_workspace_write'] = {'network_access': True}
            config.write_text(GEN.toml_document(selected))
        before = self.snapshot()
        pins = ('--previous-plan-digest', previous_digest,
            '--previous-package-digest', previous_plan['package_digest'],
            '--previous-marker-sha256', hashlib.sha256((previous_payload / 'codex/.deployment.json').read_bytes()).hexdigest(),
            '--previous-observed-config-sha256', hashlib.sha256(config.read_bytes()).hexdigest())
        repair_state = self.home / 'retained-repair'
        if disable_hooks:
            # Reproduce the incident order: repair the expected generation,
            # then the operator disables hooks before preparing the update.
            config.write_bytes(previous_config)
            repair_pins = (*pins[:-1], hashlib.sha256(previous_config).hexdigest())
        else:
            repair_pins = pins
        self.success(self.run_cli('repair-usage-directory', '--home', self.home,
            '--state-dir', repair_state, '--mode', 'rehearsal', *repair_pins))
        if disable_hooks:
            proof = json.loads((repair_state / 'proof.json').read_text())
            self.assertEqual(proof['observed_config_sha256'], previous_plan['expected']['config.toml']['sha256'])
            config.write_text(GEN.toml_document(selected))
        (self.runtime / 'usage-data/new-log').write_text('retained after rollback')
        self.state = self.home / 'installation/three'
        self.payload = self.state / 'payload'
        values = {key: value.replace(str(previous_payload), str(self.payload))
                  for key, value in json.loads(self.bindings.read_text()).items()}
        values.update(dict(zip(('value_0174', 'value_0175', 'value_0176', 'value_0177'), projects)))
        if additional_project and bind_additional_project:
            values['additional_trusted_projects'] = [extra]
        self.bindings.write_text(json.dumps(values))
        digest = self.success(self.run_cli('prepare-policy-update', '--home', self.home,
            '--state-dir', self.state, '--mode', 'rehearsal', '--bindings', self.bindings,
            '--bindings-sha256', hashlib.sha256(self.bindings.read_bytes()).hexdigest(),
            '--braid-bin', self.fixture.bin / 'braid', *pins,
            '--previous-expected-config-sha256', previous_plan['expected']['config.toml']['sha256'],
            '--usage-directory-repair', repair_state / 'proof.json'))['plan_digest']
        return digest, before, repair_state

    def test_initial_install_refuses_unbound_partial_hook_disable(self):
        config = self.runtime / 'config.toml'
        selected = tomllib.loads(config.read_text())
        identity = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        other = 'user:' + str(self.runtime / 'hooks.json') + ':session_start:0:0'
        selected['hooks'] = {'state': {
            identity: {'trusted_hash': 'sha256:' + 'a' * 64, 'enabled': False},
            other: {'trusted_hash': 'sha256:' + 'b' * 64, 'enabled': True}}}
        config.write_text(GEN.toml_document(selected))
        before = self.snapshot()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['status'], 'blocked')
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.state / 'plan.json').exists())

    def test_initial_install_refuses_unbound_all_hook_disables(self):
        config = self.runtime / 'config.toml'
        selected = tomllib.loads(config.read_text())
        key = 'user:' + str(self.runtime / 'hooks.json') + ':pre_tool_use:0:0'
        selected['hooks'] = {'state': {
            key: {'trusted_hash': 'sha256:' + 'a' * 64, 'enabled': False}}}
        config.write_text(GEN.toml_document(selected))
        before = self.snapshot()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['status'], 'blocked')
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.state / 'plan.json').exists())

    def test_policy_update_preserves_current_desktop_preferences(self):
        digest, _before, _repair = self.prepare_usage_policy_update(
            disable_hooks=True, desktop_preferences=True)
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        actual = tomllib.loads((self.runtime / 'config.toml').read_text())
        self.assertEqual(actual['desktop']['git-commit-instructions'],
                         'Use a specific subject.\nExplain the change.')
        self.assertEqual(actual['model'], 'gpt-6-sol')
        self.assertEqual(actual['model_reasoning_effort'], 'low')
        self.assertEqual(actual['desktop']['daybreak-enabled'], {
            'accountId': 'synthetic-account', 'userId': 'synthetic-user', 'enabled': False})
        self.assertNotIn('sandbox_mode', actual)
        self.assertNotIn('sandbox_workspace_write', actual)
        self.assertEqual(actual['default_permissions'], 'workspace-net')
        self.assertTrue(all(row['enabled'] is False for row in actual['hooks']['state'].values()))

    def test_reviewed_hook_enablement_requires_pin_and_preserves_receipts(self):
        digest, _before, _repair = self.prepare_usage_policy_update(disable_hooks=True)
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        original = config.read_bytes()
        receipt = (self.state / 'result.json').read_bytes()
        selected = tomllib.loads(original.decode())
        identity = next(key for key in selected['hooks']['state'] if key.startswith(str(self.runtime / 'hooks.json') + ':'))
        selected['hooks']['state'][identity]['enabled'] = True
        config.write_text(GEN.toml_document(selected))
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        proposal = self.success(self.operation('prepare-desktop-review', digest))
        self.assertEqual(proposal['changed_paths'], [['hooks', 'state', identity, 'enabled']])
        pin = proposal['review_sha256']
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        self.success(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', pin))
        self.assertEqual((self.state / 'result.json').read_bytes(), receipt)
        accepted = config.read_bytes()
        selected['hooks']['state'][identity]['trusted_hash'] += '-changed'
        config.write_text(GEN.toml_document(selected))
        self.assertNotEqual(self.run_cli('check', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', pin).returncode, 0)
        config.write_bytes(original)
        self.success(self.operation('check', digest))
        config.write_bytes(accepted)
        first_state, first_payload, first_pin = self.state, self.payload, pin
        updates = []
        for generation in ('four', 'five'):
            old_payload = self.payload
            self.state = self.home / 'installation' / generation
            self.payload = self.state / 'payload'
            values = json.loads(self.bindings.read_text())
            self.bindings.write_text(json.dumps({key: value.replace(str(old_payload), str(self.payload))
                                                for key, value in values.items()}))
            next_digest = self.success(self.run_cli('prepare', '--home', self.home,
                '--state-dir', self.state, '--bindings', self.bindings,
                '--braid-bin', self.fixture.bin / 'braid', '--mode', 'rehearsal',
                '--previous-desktop-review-sha256', pin))['plan_digest']
            updates.append((self.state, self.payload, next_digest))
            self.success(self.operation('apply', next_digest))
            self.success(self.operation('check', next_digest))
            actual = tomllib.loads(config.read_text())['hooks']['state']
            self.assertTrue(actual[identity]['enabled'])
            self.assertTrue(all(row['enabled'] is False for key, row in actual.items() if key != identity))
            proposal = self.success(self.operation('prepare-desktop-review', next_digest))
            self.assertEqual(proposal['changed_paths'], [])
            pin = proposal['review_sha256']
        for state, payload, update_digest in reversed(updates):
            self.state, self.payload = state, payload
            self.success(self.operation('rollback', update_digest))
        self.state, self.payload = first_state, first_payload
        self.success(self.run_cli('rollback', '--state-dir', self.state,
            '--plan-digest', digest, '--desktop-review-sha256', first_pin))
        restored = tomllib.loads(config.read_text())['hooks']['state']
        self.assertTrue(restored[identity]['enabled'])
        self.assertEqual(restored[identity]['trusted_hash'], tomllib.loads(original.decode())['hooks']['state'][identity]['trusted_hash'])
        self.assertEqual((self.state / 'result.json').read_bytes(), receipt)

    def test_selected_additional_project_survives_disabled_hook_migration(self):
        digest, before, _repair_state = self.prepare_usage_policy_update(
            disable_hooks=True, additional_project=True)
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        config = tomllib.loads((self.runtime / 'config.toml').read_text())
        self.assertEqual(config['projects'][str(self.home / 'Documents/Codex/another-workspace')], {'trust_level': 'trusted'})
        self.assertTrue(all(value.get('enabled') is False for value in config['hooks']['state'].values()))
        self.success(self.packaged_operation('rollback', digest))
        self.assert_restored_snapshot(before)

    def test_unselected_additional_project_still_blocks_migration(self):
        with self.assertRaisesRegex(AssertionError, 'Desktop delta contains an unreviewable policy change'):
            self.prepare_usage_policy_update(disable_hooks=True, additional_project=True,
                                            bind_additional_project=False)

    def test_usage_policy_update_cancel_preserves_nonempty_logs(self):
        digest, before, repair_state = self.prepare_usage_policy_update()
        installer = self.import_installer(self.payload)
        sync = installer.sync_installation_directory

        def interrupt_receipt_sync(path):
            if path == self.state and json.loads((self.state / 'result.json').read_bytes())['status'] == 'restoring':
                raise OSError('restoring receipt sync interrupted')
            sync(path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=interrupt_receipt_sync),
              self.assertRaisesRegex(OSError, 'restoring receipt sync interrupted')):
            sys.modules.pop('migration_scope', None)
            installer.restore(self.state, digest)
        self.assertFalse((self.runtime / 'usage-data').is_symlink())
        self.assertEqual((self.runtime / 'usage-data/new-log').read_text(), 'retained after rollback')
        self.success(self.packaged_operation('rollback', digest))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((repair_state / 'usage-data/new-log').read_text(), 'retained after rollback')
        self.success(self.packaged_operation('rollback', digest))

    def test_usage_policy_update_preserves_disabled_hooks_through_apply_and_rollback(self):
        import hashlib
        digest, before, repair_state = self.prepare_usage_policy_update(disable_hooks=True)
        config = self.runtime / 'config.toml'
        original = tomllib.loads(config.read_text())
        states = original['hooks']['state']
        self.assertTrue(states)
        self.assertTrue(all(entry['enabled'] is False for entry in states.values()))
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        applied = tomllib.loads(config.read_text())
        self.assertTrue(applied['hooks']['state'])
        self.assertTrue(all(entry['enabled'] is False for entry in applied['hooks']['state'].values()))
        expected = json.loads((self.state / 'plan.json').read_text())['expected']['config.toml']
        self.assertEqual(hashlib.sha256(config.read_bytes()).hexdigest(), expected['sha256'])
        self.success(self.packaged_operation('rollback', digest))
        self.assert_restored_snapshot(before)
        self.assertEqual((repair_state / 'usage-data/new-log').read_text(), 'retained after rollback')

    def test_usage_policy_update_applied_rollback_is_replayable(self):
        digest, before, repair_state = self.prepare_usage_policy_update()
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        receipt = self.state / 'result.json'
        installer = self.import_installer(self.payload)
        write_receipt = installer.save
        restoring = None

        def preserve_restoring(path, record):
            nonlocal restoring
            if path == receipt and record['status'] == 'rolled_back':
                restoring = receipt.read_bytes()
            return write_receipt(path, record)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'save', side_effect=preserve_restoring)):
            sys.modules.pop('migration_scope', None)
            installer.restore(self.state, digest)
        self.assert_restored_snapshot(before)
        self.assertEqual((repair_state / 'usage-data/new-log').read_text(), 'retained after rollback')
        self.assertIsNotNone(restoring)
        retained = json.loads(restoring)['rollback_retained_generation_path']
        receipt.write_bytes(restoring)
        result = self.success(self.packaged_operation('rollback', digest))
        self.assertEqual(result['rollback_retained_generation_path'], retained)
        self.success(self.packaged_operation('rollback', digest))

    def test_reviewed_usage_rollback_recovery_retains_original_receipt(self):
        digest, _before, repair_state = self.prepare_usage_policy_update(disable_hooks=True)
        self.success(self.operation('apply', digest))
        original = (self.state / 'result.json').read_bytes()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        command = [sys.executable, '-B', str(self.payload / 'scripts/install-codex.py'),
                   'rollback', '--state-dir', str(self.state), '--plan-digest', digest,
                   '--desktop-review-sha256', pin]
        def rollback():
            return subprocess.run(command, cwd=self.payload, env=self.installed_env(),
                                  capture_output=True, text=True, timeout=180, check=False)
        self.success(rollback())
        recovery = self.state / ('desktop-' + pin + '-result.json')
        data = json.loads(recovery.read_text())
        data['status'] = 'restoring'
        recovery.write_text(json.dumps(data))
        self.success(rollback())
        self.assertEqual((self.state / 'result.json').read_bytes(), original)
        self.assertEqual((repair_state / 'usage-data/new-log').read_text(), 'retained after rollback')

    def prepare_reviewed_update(self, pin):
        return self.run_cli('prepare', '--home', self.home, '--state-dir', self.state,
            '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid',
            '--mode', 'rehearsal', '--previous-desktop-review-sha256', pin)

    def test_reviewed_update_rejects_wrong_pin_and_newer_runtime(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        self.second_installation()
        before = self.snapshot()
        self.assertNotEqual(self.prepare_reviewed_update('0' * 64).returncode, 0)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.snapshot(), before)
        path = self.runtime / 'config.toml'
        pinned = path.read_text()
        changed_plugin = tomllib.loads(pinned)
        changed_plugin['plugins']['computer-use@openai-bundled']['enabled'] = False
        path.write_text(GEN.toml_document(changed_plugin))
        changed = self.snapshot()
        self.assertNotEqual(self.prepare_reviewed_update(pin).returncode, 0)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.snapshot(), changed)
        path.write_text(pinned)
        data = tomllib.loads(path.read_text())
        data['notify'].append('unapproved-new-argument')
        path.write_text(GEN.toml_document(data))
        changed = self.snapshot()
        self.assertNotEqual(self.prepare_reviewed_update(pin).returncode, 0)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.snapshot(), changed)

    def test_reviewed_update_rejects_apply_race_reference_and_source_conflict(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        self.second_installation()
        update_digest = self.success(self.prepare_reviewed_update(pin))['plan_digest']
        installer = self.import_installer(self.payload)
        canonical = tomllib.loads((self.payload / 'codex/config.toml').read_text())
        canonical['desktop']['selected-avatar-id'] = 'conflicting-new-policy'
        with mock.patch.object(sys, 'path', [str(self.payload / 'codex/scripts'), *sys.path]), \
                mock.patch.dict(os.environ, self.installed_env(), clear=True), \
                mock.patch.dict(sys.modules):
            sys.modules.pop('migration_scope', None)
            with self.assertRaisesRegex(ValueError, 'conflicts'):
                installer.update_desktop_text(GEN.toml_document(canonical),
                    (self.runtime / 'config.toml').read_text())
        config = self.runtime / 'config.toml'
        raw = config.read_bytes()
        data = tomllib.loads(raw.decode())
        data['notify'].append('newer-runtime')
        config.write_text(GEN.toml_document(data))
        changed = self.snapshot()
        self.assertNotEqual(self.operation('apply', update_digest).returncode, 0)
        self.assertEqual(self.snapshot(), changed)
        config.write_bytes(raw)
        old_review = self.home / 'installation/one/desktop-review.json'
        review_raw = old_review.read_bytes()
        old_review.write_bytes(review_raw + b'\n')
        before = self.snapshot()
        self.assertNotEqual(self.operation('apply', update_digest).returncode, 0)
        self.assertEqual(self.snapshot(), before)
        old_review.write_bytes(review_raw)
        reference = self.runtime / '.dots-package.json'
        reference_raw = reference.read_bytes()
        reference.unlink()
        changed = self.snapshot()
        self.assertNotEqual(self.operation('apply', update_digest).returncode, 0)
        self.assertEqual(self.snapshot(), changed)
        reference.write_bytes(reference_raw)
        content = json.loads(reference.read_text())
        content['state_dir'] = str(self.home / 'installation/third')
        reference.write_text(json.dumps(content))
        changed = self.snapshot()
        self.assertNotEqual(self.operation('apply', update_digest).returncode, 0)
        self.assertEqual(self.snapshot(), changed)

    def test_previous_review_inventory_uses_the_validated_metadata_snapshot(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.desktop_restart()
        pin = self.success(self.operation('prepare-desktop-review', digest))['review_sha256']
        descriptor = {'state_dir': str(self.state), 'home': str(self.home),
                      'plan_digest': digest, 'review_sha256': pin}
        installer = self.import_installer(ROOT)
        loader = installer.load_previous_review

        def swap_after_validation(*args):
            validated = loader(*args)
            name = 'docs.config.toml'
            target = self.runtime / name
            raw = target.read_bytes()
            target.unlink()
            target.write_bytes(raw + b'\n# unreviewed managed edit\n')
            plan = json.loads((self.state / 'plan.json').read_text())
            result = json.loads((self.state / 'result.json').read_text())
            plan['expected'].pop(name)
            result['after'].pop(name)
            (self.state / 'plan.json').write_text(json.dumps(plan))
            (self.state / 'result.json').write_text(json.dumps(result))
            return validated

        with mock.patch.object(installer, 'load_previous_review', side_effect=swap_after_validation):
            with self.assertRaisesRegex(ValueError, 'Runtime drift'):
                installer.verify_previous(self.home, descriptor)

    def test_update_copies_new_version_then_restores_previous_runtime(self):
        first_digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first_digest))
        first_state = self.state
        first_snapshot = self.snapshot()
        first_inode = (self.runtime / 'config.toml').stat().st_ino
        first_slot = Path(json.loads((first_state / 'result.json').read_bytes())['retained_generation_path'])
        baseline_inode = first_slot.stat().st_ino
        self.second_installation()
        digest = self.success(self.prepare())['plan_digest']
        self.assertEqual(self.snapshot(), first_snapshot)
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        self.assertNotEqual((self.runtime / 'config.toml').read_bytes(), first_snapshot['config.toml'][1])
        self.assertEqual((self.runtime / 'scripts').is_symlink(), False)
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(first_snapshot)
        retained = {name: value for name, value in self.snapshot().items()
                    if value[0] == 'retained_generation'}
        self.success(self.run_cli('check', '--state-dir', first_state, '--plan-digest', first_digest))
        self.success(self.run_cli('rollback', '--state-dir', first_state, '--plan-digest', first_digest))
        # The predecessor rollback exchanges the config with its own slot.
        # The successor's retained generation stays untouched.
        retained[first_slot.parent.name] = ('retained_generation', first_slot.name, first_snapshot['config.toml'][1])
        self.assert_restored_snapshot(self.before | retained)
        self.assertEqual(first_slot.stat().st_ino, first_inode)
        self.assertEqual((self.runtime / 'config.toml').stat().st_ino, baseline_inode)

    def test_update_stops_on_directory_drift_and_keeps_private_state(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        changed = self.runtime / 'instructions/compact-prompt.md'
        changed.chmod(0o600)
        original = changed.read_bytes()
        changed.write_bytes(original + b'\nLocal change requiring review.\n')
        before = self.snapshot()
        self.second_installation()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Runtime drift', result.stdout)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.state.exists())
        self.fixture.assert_preserved(self)

    def test_runtime_and_recovery_do_not_need_source_checkout(self):
        digest = self.success(self.prepare())['plan_digest']
        origin = json.loads((self.state / 'origin.json').read_bytes())
        self.assertEqual(json.loads((self.payload / 'codex/.public-source.json').read_bytes()), origin['files'])
        self.assertTrue(any(row['path'] == 'tests/test_installation_route.py' for row in origin['files']))
        self.assertFalse((self.payload / 'tests').exists())
        helper_tests = self.payload / 'codex/scripts/tests'
        self.assertEqual({path.name for path in helper_tests.iterdir()}, {'fixtures', 'runtime_config_fixture.py'})
        fixture_path = 'codex/scripts/tests/fixtures/arbitration/competing-blocks.json'
        self.assertEqual((self.payload / fixture_path).read_bytes(), (ROOT / fixture_path).read_bytes())

        # Hide the reviewed Git checkout and the projection fixture before any
        # operation beyond prepare. Every later call uses the sealed package.
        for source in (self.source_root, self.fixture.repo):
            moved = source.with_name(source.name + '-unavailable')
            source.rename(moved)
            self.addCleanup(moved.rename, source)
        self.success(self.packaged_operation('apply', digest))
        self.success(self.packaged_operation('check', digest))
        for code_root in (self.payload / 'codex', self.runtime):
            with self.subTest(code_root=code_root):
                bundle_check = subprocess.run([sys.executable, '-B',
                    str(code_root / 'scripts/helper_fixture_scope.py'), '--verify-bundle', str(self.payload)],
                    env=self.installed_env(), cwd=self.payload, text=True, capture_output=True, timeout=30, check=False)
                self.assertEqual(bundle_check.returncode, 0, bundle_check.stdout + bundle_check.stderr)
        fixture_import = subprocess.run([sys.executable, '-B', '-c',
            'from codex.scripts.tests.runtime_config_fixture import create_runtime_checkout'],
            env=self.installed_env(), cwd=self.payload, text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(fixture_import.returncode, 0, fixture_import.stdout + fixture_import.stderr)
        event = self.fixture.payload | {'cwd': str(self.home / 'tmp')}
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(event), env=self.env, cwd=self.home / 'tmp',
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.success(self.packaged_operation('rollback', digest))
        self.assert_restored_snapshot(self.before)

    def test_copied_script_and_profile_hardlinks_are_rejected(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        target = self.runtime / 'docs.config.toml'
        target.unlink()
        os.link(self.payload / 'codex/docs.config.toml', target)
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        self.fixture.assert_preserved(self)

    def test_admission_diagnostics_keep_denial_without_private_resource_values(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        script = self.runtime / 'hooks/pre-tool-use-dispatch.sh'
        marker = 'private-diagnostic-sentinel'
        outside = str(self.home.parent / marker)
        cases = (
            ({'cwd': outside}, {}, 'stage=event; field=cwd'),
            ({}, {'CODEX_HOOK_USAGE_ROOT': outside},
             'stage=environment; field=CODEX_HOOK_USAGE_ROOT'),
            ({}, {'CODEX_PRIVATE_DIAGNOSTIC_SENTINEL': outside},
             'stage=environment; field=other_CODEX_path'),
            ({}, {'DOTS_PRIVATE_DIAGNOSTIC_SENTINEL': outside},
             'stage=environment; field=other_DOTS_path'),
            ({}, {'XDG_CACHE_HOME': outside},
             'stage=environment; field=XDG_CACHE_HOME'),
        )
        for event, environment, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                result = subprocess.run(['bash', str(script)],
                    input=json.dumps(self.fixture.payload | event),
                    env=self.installed_env() | environment, cwd=self.payload,
                    text=True, capture_output=True, timeout=20, check=False)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertIn(diagnostic, result.stderr)
                self.assertIn('error=ValueError', result.stderr)
                self.assertNotIn(marker, result.stderr)
                self.assertNotIn('CODEX_PRIVATE_DIAGNOSTIC_SENTINEL', result.stderr)
                self.assertNotIn('DOTS_PRIVATE_DIAGNOSTIC_SENTINEL', result.stderr)
                self.assertEqual(result.stderr,
                                 f'hook fixture admission failed: {diagnostic}; error=ValueError\n')
        result = subprocess.run(['bash', str(script)],
            input=json.dumps(self.fixture.payload), env=self.installed_env(),
            cwd=self.payload, text=True, capture_output=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertEqual(result.stderr, '')
        result = subprocess.run(['bash', str(script)], input='not-json',
            env=self.installed_env(), cwd=self.payload, text=True,
            capture_output=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, '')
        self.assertEqual(result.stderr,
                         'hook fixture admission failed: Expecting value: line 1 column 1 (char 0)\n')
        self.fixture.assert_preserved(self)

    def verify_linked_checkout(self, worktree):
        command = ['bash', str(self.runtime / 'scripts/verify-work.sh'), '--repo-root']
        def verify(root):
            return subprocess.run([*command, str(root)], env=self.installed_env(), cwd=worktree,
                                  capture_output=True, text=True, timeout=60, check=False)
        result = verify(worktree)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'[verify-work] repo root: {worktree}\n', result.stdout)
        self.assertIn('managed-worktree-diff', result.stdout)
        child = worktree / 'not-root'
        child.mkdir()
        self.assertNotEqual(verify(child).returncode, 0)
        (worktree / 'bad.txt').write_text('bad whitespace  \n')
        subprocess.run(['git', 'add', 'bad.txt'], cwd=worktree, env=self.env, check=True)
        self.assertNotEqual(verify(worktree).returncode, 0)

    def test_managed_worktree_of_allowed_project_is_admitted(self):
        project = self.home / 'dev/agent-skills'
        worktree = self.runtime / 'worktrees/saved-release-circleci/skills-sdk'
        worktree.parent.mkdir(parents=True)
        for args in (
            ['init', '-q', str(project)],
            ['-C', str(project), '-c', 'user.name=Fixture',
             '-c', 'user.email=fixture@example.invalid', '-c', 'commit.gpgsign=false',
             'commit', '--allow-empty', '-qm', 'synthetic baseline'],
            ['-C', str(project), 'worktree', 'add', '--detach', '-q', str(worktree), 'HEAD'],
        ):
            subprocess.run(['git', *args], env=self.env, check=True,
                           text=True, capture_output=True, timeout=20)
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.verify_linked_checkout(worktree)
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(self.fixture.payload | {'cwd': str(worktree)}),
            env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {}, result.stderr)
        for command, decision in (("gh api --method GET 'repos/example/repo/pulls?state=all' --jq '.[]|.number'", None),
                                  ('gh pr merge 93 --repo example/repo', 'deny')):
            event = self.fixture.payload | {'cwd': str(worktree), 'tool_name': 'Bash',
                                            'tool_input': {'command': command, 'workdir': str(worktree)}}
            result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
                input=json.dumps(event), env=self.installed_env(), cwd=self.payload,
                text=True, capture_output=True, timeout=30, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads(result.stdout).get('hookSpecificOutput', {})
            self.assertNotIn('handler failed', response.get('permissionDecisionReason', ''))
            self.assertEqual(response.get('permissionDecision'), decision)
        denied_command = self.fixture.payload | {
            'cwd': str(worktree),
            'tool_input': {'command': 'git commit --no-verify -m probe'},
        }
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(denied_command), env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(self.fixture.payload | {
                'cwd': str(worktree), 'transcript_path': str(self.runtime / 'sessions/synthetic.jsonl')}),
            env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {})
        scope = self.import_installer(self.payload).SCOPE
        context = json.loads((self.payload / 'codex/.deployment.json').read_bytes())
        with (mock.patch.object(scope, 'ROOT', self.payload),
              mock.patch.object(scope, 'native_only_roots', return_value=(worktree,)),
              self.assertRaisesRegex(ValueError, 'Native-only')):
            scope.require_event_directory(worktree, data=context)
        nested = worktree / 'nested'
        nested.mkdir()
        with (mock.patch.object(scope, 'ROOT', self.payload),
              mock.patch.object(scope, 'native_only_roots', return_value=(nested,))):
            self.assertEqual(scope.require_event_directory(worktree, data=context), worktree)
            with self.assertRaisesRegex(ValueError, 'native-only project'):
                scope.require_repository_path(worktree, nested, data=context)
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(self.fixture.payload | {'cwd': str(nested)}),
            env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {})
        event = self.fixture.payload | {'tool_input': self.fixture.payload['tool_input'] | {'cwd': str(nested)}}
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(event), env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        private = self.runtime / 'sessions'
        (worktree / 'escape').symlink_to(private, target_is_directory=True)
        forged = self.runtime / 'worktrees/forged/skills-sdk'
        forged.mkdir(parents=True)
        (forged / '.git').write_bytes((worktree / '.git').read_bytes())
        untrusted_project = self.home / 'untrusted'
        untrusted_project.mkdir()
        untrusted_tree = self.runtime / 'worktrees/untrusted/project'
        untrusted_tree.parent.mkdir(parents=True)
        for args in (
            ['init', '-q', str(untrusted_project)],
            ['-C', str(untrusted_project), '-c', 'user.name=Fixture',
             '-c', 'user.email=fixture@example.invalid', '-c', 'commit.gpgsign=false',
             'commit', '--allow-empty', '-qm', 'synthetic baseline'],
            ['-C', str(untrusted_project), 'worktree', 'add', '--detach', '-q', str(untrusted_tree), 'HEAD'],
        ):
            subprocess.run(['git', *args], env=self.env, check=True,
                           text=True, capture_output=True, timeout=20)
        for denied in (private, worktree / 'escape', worktree / '../skills-sdk', forged, untrusted_tree):
            with self.subTest(denied=denied):
                result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
                    input=json.dumps(self.fixture.payload | {'cwd': str(denied)}),
                    env=self.installed_env(), cwd=self.payload,
                    text=True, capture_output=True, timeout=30, check=False)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('stage=event; field=cwd; error=ValueError', result.stderr)
        event = self.fixture.payload | {'tool_input': self.fixture.payload['tool_input'] | {'workdir': str(forged)}}
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(event), env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('stage=event; field=tool_input.workdir; error=ValueError', result.stderr)
        gitdir = Path((worktree / '.git').read_text().strip().removeprefix('gitdir: '))
        common = gitdir / 'commondir'
        original_common = common.read_bytes()
        for invalid in (b'wrong\n', b'\xff\n', b'x' * 4097):
            common.write_bytes(invalid)
            result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
                input=json.dumps(self.fixture.payload | {'cwd': str(worktree)}),
                env=self.installed_env(), cwd=self.payload,
                text=True, capture_output=True, timeout=30, check=False)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        common.write_bytes(original_common)
        original_mode = gitdir.stat().st_mode & 0o777
        gitdir.chmod(original_mode | 0o020)
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(self.fixture.payload | {'cwd': str(worktree)}),
            env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        gitdir.chmod(original_mode)
        extra_link = self.home / 'tmp/worktree-marker-hardlink'
        os.link(worktree / '.git', extra_link)
        result = subprocess.run(['bash', str(self.runtime / 'hooks/pre-tool-use-dispatch.sh')],
            input=json.dumps(self.fixture.payload | {'cwd': str(worktree)}),
            env=self.installed_env(), cwd=self.payload,
            text=True, capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        extra_link.unlink()
        spec = importlib.util.spec_from_file_location('worktree_scope', self.payload / 'codex/scripts/deployment_scope.py')
        scope = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scope)
        with mock.patch.dict(os.environ, self.installed_env(), clear=True):
            for output in (False, True):
                with self.subTest(output=output), self.assertRaises(ValueError):
                    scope.require_path(worktree, output=output)
            original_read = scope.read_regular
            for mutation in ('nested-alias', 'nested-identity', 'metadata-mode',
                             'metadata-data', 'retained-alias'):
                with self.subTest(admission_race=mutation):
                    parked = worktree / 'nested-before-race'
                    parked_private = self.home / 'tmp/sessions-before-race'
                    swapped = False
                    def racing_read(path, *args, **kwargs):
                        nonlocal swapped
                        raw = original_read(path, *args, **kwargs)
                        if Path(path) == common and not swapped:
                            swapped = True
                            if mutation.startswith('nested-'):
                                nested.rename(parked)
                                if mutation == 'nested-alias':
                                    nested.symlink_to(private, target_is_directory=True)
                                else:
                                    nested.mkdir()
                            elif mutation == 'metadata-mode':
                                gitdir.chmod(original_mode | 0o020)
                            elif mutation == 'metadata-data':
                                common.write_bytes(b'../wrong\n')
                            else:
                                private.rename(parked_private)
                                private.symlink_to(nested, target_is_directory=True)
                        return raw
                    try:
                        with mock.patch.object(scope, 'read_regular', side_effect=racing_read), \
                                self.assertRaises(ValueError):
                            scope.require_event_directory(nested, data=scope.context())
                        self.assertTrue(swapped)
                    finally:
                        if swapped and mutation.startswith('nested-'):
                            if nested.is_symlink():
                                nested.unlink()
                            else:
                                nested.rmdir()
                            parked.rename(nested)
                        elif swapped and mutation == 'metadata-mode':
                            gitdir.chmod(original_mode)
                        elif swapped and mutation == 'metadata-data':
                            common.write_bytes(original_common)
                        elif swapped:
                            private.unlink()
                            parked_private.rename(private)
            original_identity = scope._event_directory_identity
            changed_baseline = False
            def unsafe_baseline(directory):
                nonlocal changed_baseline
                if directory == gitdir and not changed_baseline:
                    changed_baseline = True
                    gitdir.chmod(original_mode | 0o020)
                return original_identity(directory)
            try:
                with mock.patch.object(scope, '_event_directory_identity', side_effect=unsafe_baseline), \
                        self.assertRaises(ValueError):
                    scope.require_event_directory(nested, data=scope.context())
                self.assertTrue(changed_baseline)
            finally:
                gitdir.chmod(original_mode)
            self.assertEqual(scope.require_event_directory(nested, data=scope.context()), nested)
        self.fixture.assert_preserved(self)

    def test_changed_target_and_wrong_digest_leave_runtime_untouched(self):
        digest = self.success(self.prepare())['plan_digest']
        wrong = self.operation('apply', '0' * 64)
        self.assertNotEqual(wrong.returncode, 0)
        self.assertEqual(self.snapshot(), self.before)
        target = self.runtime / 'docs.config.toml'
        target.unlink()
        target.write_text('newer user-owned content\n')
        current = self.snapshot()
        refused = self.operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.snapshot(), current)

    def test_bound_session_storage_keeps_existing_permissions_and_local_state(self):
        values = json.loads(self.bindings.read_text())
        session_root = self.home / 'private-storage/sessions'
        values['value_0006'] = str(session_root)
        self.bindings.write_text(json.dumps(values))
        prepared = self.success(self.prepare())
        self.assertEqual(self.snapshot(), self.before)
        marker = json.loads((self.payload / 'codex/.deployment.json').read_text())
        self.assertEqual(marker['session_evidence_root'], str(session_root))
        canonical = tomllib.loads((self.payload / 'codex/config.toml').read_text())
        roots = canonical['permissions'][canonical['default_permissions']]['workspace_roots']
        self.assertIn(str(session_root), roots)
        self.assertNotIn(str(self.runtime / 'usage-data'), roots)
        self.assertIn(str((self.runtime / 'usage-data').resolve()), roots)
        self.assertTrue((self.runtime / 'usage-data').is_symlink())
        self.assertNotIn(str(self.home / '.local/share/codex-storage/sessions'), roots)
        digest = prepared['plan_digest']
        config = self.runtime / 'config.toml'
        original_config, original_inode = config.read_bytes(), config.stat().st_ino
        applied = self.success(self.operation('apply', digest))
        installed_config, installed_inode = config.read_bytes(), config.stat().st_ino
        retained = Path(applied['retained_generation_path'])
        self.assertEqual(retained.read_bytes(), original_config)
        result_path = self.state / 'result.json'
        recorded = result_path.read_bytes()
        for invalid in (None, str(self.home / 'outside.toml'),
                        str(retained.parent / '..' / retained.name),
                        str(retained.parent / 'unrecognised.toml')):
            with self.subTest(retained_path=invalid):
                result_data = json.loads(recorded)
                result_data['retained_generation_path'] = invalid
                result_path.write_text(json.dumps(result_data))
                self.assertNotEqual(self.operation('check', digest).returncode, 0)
                self.assertEqual(retained.read_bytes(), original_config)
        result_path.write_bytes(recorded)
        self.assertEqual(self.success(self.operation('check', digest))['retained_generation_path'], str(retained))
        self.assertEqual(self.success(self.operation('apply', digest))['retained_generation_path'], str(retained))
        self.assertFalse(session_root.exists(), 'Installation must not create or copy sessions')
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before)
        self.assertEqual((config.read_bytes(), config.stat().st_ino), (original_config, original_inode))
        self.assertEqual((retained.read_bytes(), retained.stat().st_ino), (installed_config, installed_inode))

    def test_bound_session_storage_cannot_escape_rehearsal_home(self):
        values = json.loads(self.bindings.read_text())
        values['value_0006'] = str(self.home.parent / 'outside/sessions')
        self.bindings.write_text(json.dumps(values))
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.snapshot(), self.before)
        self.assertFalse((self.home.parent / 'outside/sessions').exists())

    def test_packaged_helper_cannot_overwrite_bound_sessions_or_aliases(self):
        values = json.loads(self.bindings.read_text())
        session_root = self.home / 'dev/private-history/sessions'
        values['value_0006'] = str(session_root)
        self.bindings.write_text(json.dumps(values))
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        session_root.mkdir(parents=True)
        sentinel = session_root / 'synthetic-session.json'
        sentinel.write_bytes(b'local session must survive')
        alias = self.home / 'dev/session-evidence-alias'
        alias.symlink_to(session_root, target_is_directory=True)
        for target in (sentinel, alias / sentinel.name):
            result = subprocess.run([sys.executable, '-B',
                str(self.payload / 'codex/scripts/render-agent-artifact-summary.py'),
                '--root', str(self.payload / 'codex'), '--out', str(target)],
                env=self.installed_env(), cwd=self.payload, capture_output=True,
                text=True, timeout=15, check=False)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(sentinel.read_bytes(), b'local session must survive')
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before)

    def test_packaged_validator_discovers_its_source_without_environment_override(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        environment = self.installed_env()
        environment.pop('CODEX_CONFIG_SOURCE_ROOT', None)
        result = subprocess.run([sys.executable, '-B',
            str(self.payload / 'codex/scripts/validate-codex-config.py')],
            env=environment, cwd=self.payload, capture_output=True, text=True,
            timeout=20, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before)

    def test_rollback_cancels_an_unapplied_plan(self):
        digest = self.success(self.prepare())['plan_digest']
        result = self.success(self.operation('rollback', digest))
        self.assertEqual(result['writes'], 0)
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual(json.loads((self.state / 'result.json').read_text())['status'], 'rolled_back')
        self.assertNotEqual(self.operation('apply', digest).returncode, 0)
        self.assertEqual(self.snapshot(), self.before)

    def test_helpers_cannot_overwrite_control_or_retained_state(self):
        self.success(self.prepare())
        plan = self.state / 'plan.json'
        original_plan = plan.read_bytes()
        command = [sys.executable, '-B', str(self.payload / 'codex/scripts/render-agent-artifact-summary.py'),
                   '--root', str(self.payload / 'codex')]
        def render(target):
            return subprocess.run([*command, '--out', str(target)], env=self.installed_env(),
                cwd=self.payload, capture_output=True, text=True, timeout=15, check=False)
        for target in (plan, self.runtime / 'auth.json', self.runtime / 'sessions/synthetic.jsonl',
                       self.runtime / 'state.db'):
            before = target.read_bytes()
            result = render(target)
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(target.read_bytes(), before)
            publisher = subprocess.run([sys.executable, '-B',
                str(self.payload / 'codex/scripts/project-codex-hooks.py'), '--source',
                str(self.payload / 'codex/hooks/hooks.json'), '--target', str(target)],
                env=self.installed_env(), cwd=self.payload, capture_output=True, text=True, timeout=15, check=False)
            self.assertNotEqual(publisher.returncode, 0, publisher.stdout + publisher.stderr)
            self.assertEqual(target.read_bytes(), before)
        alias = self.home / 'tmp/control-alias.json'
        os.link(plan, alias)
        self.assertNotEqual(render(alias).returncode, 0)
        self.assertEqual(plan.read_bytes(), original_plan)
        alias.unlink()
        output = self.home / 'tmp/summary.md'
        result = render(output)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(output.is_file())
        probe = self.home / 'tmp/open-output.py'
        probe.write_text('''import importlib.util
import sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("output_probe", sys.argv[1])
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
try:
    with helper.fixture_open(Path(sys.argv[2]), sys.argv[3]) as stream:
        if sys.argv[3] == "r":
            stream.read(0)
except ValueError:
    raise SystemExit(3)
''')
        for mode, expected in (('r', 0), ('w', 3), ('a', 3), ('r+', 3), ('x', 3)):
            checked = subprocess.run([sys.executable, '-B', str(probe),
                str(self.payload / 'codex/scripts/helper_fixture_scope.py'), str(plan), mode],
                env=self.installed_env(), cwd=self.payload, capture_output=True, text=True, timeout=15, check=False)
            self.assertEqual(checked.returncode, expected, checked.stdout + checked.stderr)
            self.assertEqual(plan.read_bytes(), original_plan)
        result = subprocess.run([sys.executable, '-B', str(self.payload / 'codex/scripts/admit-hook-fixture.py'), '{}'],
            cwd=self.payload, env=self.installed_env() | {'CODEX_COMPACT_HOOK_LOG': str(plan)},
            capture_output=True, text=True, timeout=15, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(plan.read_bytes(), original_plan)
        default_log = self.runtime / 'usage-data/compact-hooks.jsonl'
        os.link(plan, default_log)
        result = subprocess.run([sys.executable, '-B', str(self.payload / 'codex/scripts/admit-hook-fixture.py'), '{}'],
            cwd=self.payload, env=self.installed_env(), capture_output=True, text=True, timeout=15, check=False)
        self.assertNotEqual(result.returncode, 0, 'Default output leaves must reject shared control inodes')
        self.assertEqual(plan.read_bytes(), original_plan)
        default_log.unlink()
        self.assertEqual(self.snapshot(), self.before)

    def test_rollback_retries_after_pre_exchange_interruption(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        stale_stage = self.state / 'restore-config.toml'
        original = (self.state / 'backups/config.toml').read_bytes()
        stale_stage.write_bytes(original)
        result_path = self.state / 'result.json'
        installer = self.import_installer(self.payload)
        load_module = installer.module

        def interrupt_restoration(name, path):
            if name == 'restoration_exchange':
                raise OSError('synthetic interruption before exchange')
            return load_module(name, path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'module', side_effect=interrupt_restoration),
              self.assertRaisesRegex(OSError, 'interruption before exchange')):
            sys.modules.pop('migration_scope', None)
            installer.restore(self.state, digest)
        raw = result_path.read_bytes()
        incomplete = json.loads(raw)
        del incomplete['inverse_copies']
        result_path.write_text(json.dumps(incomplete))
        snapshot = self.snapshot()
        self.assertNotEqual(self.operation('rollback', digest).returncode, 0)
        self.assertEqual(self.snapshot(), snapshot)
        result_path.write_bytes(raw)
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before)
        self.assertEqual(stale_stage.read_bytes(), original, 'Prior recovery material must be retained')
        self.success(self.operation('rollback', digest))

    def test_package_tampering_and_extra_module_are_refused(self):
        digest = self.success(self.prepare())['plan_digest']
        script = self.payload / 'codex/scripts/migration_scope.py'
        original = script.read_bytes()
        script.chmod(0o600)
        script.write_bytes(original + b'\nraise RuntimeError("must never execute")\n')
        self.assertNotEqual(self.operation('apply', digest).returncode, 0)
        self.assertEqual(self.snapshot(), self.before)
        script.write_bytes(original)
        script.chmod(0o400)
        directory = script.parent
        directory.chmod(0o700)
        (directory / 'json.py').write_text('raise RuntimeError("must never import")\n')
        directory.chmod(0o500)
        self.assertNotEqual(self.operation('apply', digest).returncode, 0)
        self.assertEqual(self.snapshot(), self.before)

    def test_newer_edit_and_incomplete_result_block_rollback(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        result_path = self.state / 'result.json'
        complete = result_path.read_bytes()
        result = json.loads(complete)
        result['after'] = {}
        result_path.write_text(json.dumps(result))
        current = self.snapshot()
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        self.assertNotEqual(self.operation('rollback', digest).returncode, 0)
        self.assertEqual(self.snapshot(), current)
        result_path.write_bytes(complete)
        with (self.runtime / 'config.toml').open('a') as stream:
            stream.write('\n# newer user edit\n')
        current = self.snapshot()
        self.assertNotEqual(self.operation('rollback', digest).returncode, 0)
        self.assertEqual(self.snapshot(), current)
        self.assertTrue((self.state / 'backups/config.toml').is_file())

    def test_installation_ignores_writable_path_shims(self):
        marker = self.home / 'path-shim-ran'
        body = '#!/bin/sh\nprintf reached > ' + shlex.quote(str(marker)) + '\nexit 75\n'
        for name in ('git', 'bash', 'python3'):
            shadow = self.fixture.bin / name
            shadow.write_text(body)
            shadow.chmod(0o700)
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        self.success(self.operation('rollback', digest))
        self.assertFalse(marker.exists())
        self.assert_restored_snapshot(self.before)

    def check_failed_apply_generation_retry(self, internal_failure, *, changed_retained=False):
        original = (self.runtime / 'config.toml').read_bytes()
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        load_module = installer.module

        def inject_module(name, path):
            loaded = load_module(name, path)
            if name == 'installation_repair' and internal_failure:
                publish = loaded._write_repair

                def fail_after_exchange(*args, **kwargs):
                    retained = publish(*args, **kwargs)
                    raise loaded.RepairPublicationError(retained)

                loaded._write_repair = fail_after_exchange
            return loaded

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'module', side_effect=inject_module),
              mock.patch.object(installer, 'projector', side_effect=ValueError('synthetic projector refusal'))):
            sys.modules.pop('migration_scope', None)
            with self.assertRaisesRegex(ValueError, 'retained generation remains at'):
                installer.apply(self.state, digest)
        failed = json.loads((self.state / 'result.json').read_text())
        self.assertEqual(failed['status'], 'failed')
        retained = Path(failed['retained_generation_path'])
        self.assertEqual(retained.read_bytes(), original)
        if changed_retained:
            mode = retained.lstat().st_mode & 0o7777
            retained.chmod(0o400)
            refused = self.packaged_operation('apply', digest)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('Retained runtime configuration differs', refused.stdout)
            self.assertEqual(json.loads((self.state / 'result.json').read_text()), failed)
            retained.chmod(mode)
            project = installer.projector

            def change_during_project(*args, **kwargs):
                project(*args, **kwargs)
                retained.chmod(0o400)

            with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
                  mock.patch.dict(sys.modules),
                  mock.patch.object(installer, 'projector', side_effect=change_during_project),
                  self.assertRaisesRegex(ValueError, 'Retained runtime configuration differs')):
                sys.modules.pop('migration_scope', None)
                installer.apply(self.state, digest)
            self.assertEqual(json.loads((self.state / 'result.json').read_text()), failed)
            self.assertEqual(retained.read_bytes(), original)
            return
        retried = self.success(self.operation('apply', digest))
        self.assertEqual(retried['retained_generation_path'], str(retained))
        self.assertEqual(self.success(self.operation('check', digest))['retained_generation_path'], str(retained))
        self.assertEqual(retained.read_bytes(), original)

    def check_config_exchange_dispute(self, changed_generation):
        config = self.runtime / 'config.toml'
        original = config.read_bytes()
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        original_load = installer.module

        def inject_native_save(name, path):
            loaded = original_load(name, path)
            if name != 'installation_repair':
                return loaded
            exchange = loaded._exchange_paths
            snapshot = loaded._repair_file_snapshot

            def replace_same_content(target):
                replacement = self.home / 'identical-config.toml'
                replacement.write_bytes(target.read_bytes())
                replacement.chmod(0o600)
                replacement.replace(target)

            def exchange_during_native_save(staged, target):
                if target == config and changed_generation == 'original':
                    with target.open('ab') as writer:
                        writer.write(b'\n# concurrent original config save\n')
                exchange(staged, target)
                if target == config and changed_generation == 'live':
                    replace_same_content(target)

            replaced_staging = False

            def substitute_after_snapshot(path):
                nonlocal replaced_staging
                recorded = snapshot(path)
                if changed_generation == 'staged' and not replaced_staging and path.name.startswith('generation-'):
                    replace_same_content(path)
                    replaced_staging = True
                return recorded

            loaded._exchange_paths = exchange_during_native_save
            loaded._repair_file_snapshot = substitute_after_snapshot
            return loaded

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'module', side_effect=inject_native_save),
              self.assertRaisesRegex(ValueError, 'retained generation remains at')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        failed = json.loads((self.state / 'result.json').read_bytes())
        self.assertEqual(failed['status'], 'failed')
        retained = Path(failed['retained_generation_path'])
        config_before_retry = config.read_bytes()
        if changed_generation != 'original':
            self.assertNotEqual(failed['staged_config_identity'][1], config.stat().st_ino)
            if changed_generation == 'staged':
                self.assertEqual(config_before_retry, original)
                self.assertNotEqual(failed['staged_config_identity'][1], retained.stat().st_ino)
            else:
                self.assertEqual(retained.read_bytes(), original)
            message = 'Staged runtime configuration identity differs'
        else:
            self.assertEqual(failed['staged_config_identity'][1], config.stat().st_ino)
            self.assertIn(b'# concurrent original config save', retained.read_bytes())
            message = 'Retained runtime configuration differs'
        retained_bytes = retained.read_bytes()
        for action in ('apply', 'rollback'):
            refused = self.packaged_operation(action, digest)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn(message, refused.stdout)
            self.assertIn(str(retained), refused.stdout)
            self.assertEqual(config.read_bytes(), config_before_retry)
            self.assertEqual(retained.read_bytes(), retained_bytes)
            self.assertEqual(json.loads((self.state / 'result.json').read_bytes()), failed)

    def test_config_retry_rejects_same_content_replacement_inode(self):
        self.check_config_exchange_dispute('live')

    def test_config_rollback_rejects_disputed_displaced_original(self):
        self.check_config_exchange_dispute('original')

    def test_config_retry_rejects_replaced_staging_after_publication_snapshot(self):
        self.check_config_exchange_dispute('staged')

    def check_interrupted_apply_generation(self, after_exchange, *, action='apply'):
        config = self.runtime / 'config.toml'
        original = config.read_bytes()
        digest = self.success(self.prepare())['plan_digest']
        child = '''import importlib.util,os,sys
from pathlib import Path
script = Path(sys.argv[1]); sys.path.insert(0, str(script.parent))
spec = importlib.util.spec_from_file_location("interrupted_install", script)
installer = importlib.util.module_from_spec(spec); spec.loader.exec_module(installer)
load_module = installer.module
def injected_module(name, path):
    loaded = load_module(name, path)
    if name == "installation_repair":
        exchange = loaded._exchange_paths
        def stop_at_syscall(first, second):
            if sys.argv[4] == "after":
                exchange(first, second)
            os._exit(73)
        loaded._exchange_paths = stop_at_syscall
    return loaded
installer.module = injected_module
installer.apply(Path(sys.argv[2]), sys.argv[3])
'''
        writer = os.open(config, os.O_WRONLY | os.O_APPEND)
        try:
            stopped = subprocess.run([sys.executable, '-B', '-c', child,
                str(self.payload / 'codex/scripts/install-codex.py'), str(self.state), digest,
                'after' if after_exchange else 'before'], env=self.installed_env(), cwd=self.payload,
                capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(stopped.returncode, 73, stopped.stdout + stopped.stderr)
            interrupted = json.loads((self.state / 'result.json').read_text())
            self.assertEqual(interrupted['status'], 'applying')
            slot = Path(interrupted['retained_generation_path'])
            self.assertTrue(slot.is_file())
            if after_exchange:
                self.assertEqual(slot.read_bytes(), original)
            else:
                self.assertEqual(config.read_bytes(), original)
            retried = self.success(self.operation(action, digest))
            retained = Path(retried['retained_generation_path'])
            if action == 'rollback':
                self.assertEqual(retried['status'], 'rolled_back')
                self.assertEqual(retained, slot)
                self.assertEqual(config.read_bytes(), original)
                self.assertTrue(slot.is_file())
                return
            if after_exchange:
                self.assertEqual(retained, slot)
            self.assertEqual(retained.read_bytes(), original)
            os.write(writer, b'\n# late held native writer\n')
            self.assertTrue(retained.read_bytes().endswith(b'# late held native writer\n'))
            self.assertNotIn(b'# late held native writer', config.read_bytes())
            for operation in ('check', 'apply'):
                refused = self.operation(operation, digest)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('Retained runtime configuration differs', (self.state / 'diagnostic.json').read_text())
        finally:
            os.close(writer)

    def test_instruction_tree_sync_precedes_applied_receipt(self):
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        original_sync, original_save = installer.sync_installation_directory, installer.save
        original_load, original_install, original_unlink = installer.module, installer.rename_absent, Path.unlink
        synced, instruction_exchange = [], []
        fail_parent_sync = True
        original_seal = installer.seal_copy_directory

        def record_seal(path, mode):
            original_seal(path, mode)
            synced.append(path)

        def record_publication(operation, staged, target):
            operation(staged, target)
            if target.name == 'instructions':
                instruction_exchange.append((len(synced), staged.parent, target.parent))

        def record_exchange(name, path):
            loaded = original_load(name, path)
            if name == 'installation_repair':
                exchange = loaded._exchange_paths
                loaded._exchange_paths = lambda staged, target: record_publication(exchange, staged, target)
            return loaded

        def record_sync(path):
            if fail_parent_sync and instruction_exchange and path == instruction_exchange[0][1]:
                raise OSError('synthetic staging parent sync failure')
            original_sync(path)
            synced.append(path)

        def verify_journal_removal(path, *args, **kwargs):
            if path == self.state / 'rename-modes.json' and instruction_exchange and path.exists():
                journal = json.loads(path.read_bytes())
                if any(Path(name).name == 'instructions' for row in journal['entries'] for name in row['paths']):
                    start, staging, runtime = instruction_exchange[0]
                    self.assertIn(staging, synced[start:])
                    self.assertIn(runtime, synced[start:])
            return original_unlink(path, *args, **kwargs)

        def check_sync_order(path, value):
            if path == self.state / 'result.json' and value['status'] == 'applied':
                self.assertEqual(len(instruction_exchange), 1)
                start, staging, runtime = instruction_exchange[0]
                copied = staging / 'instructions'
                self.assertLess(synced.index(copied / 'agents'), synced.index(copied))
                self.assertIn(staging, synced[start:])
                self.assertIn(runtime, synced[start:])
            original_save(path, value)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=record_sync),
              mock.patch.object(installer, 'seal_copy_directory', side_effect=record_seal),
              mock.patch.object(Path, 'unlink', autospec=True, side_effect=verify_journal_removal),
              mock.patch.object(installer, 'save', side_effect=check_sync_order),
              mock.patch.object(installer, 'module', side_effect=record_exchange),
              mock.patch.object(installer, 'rename_absent',
                                side_effect=lambda src, dst: record_publication(original_install, src, dst))):
            sys.modules.pop('migration_scope', None)
            with self.assertRaisesRegex(ValueError, 'staging parent sync failure'):
                installer.apply(self.state, digest)
            self.assertTrue((self.state / 'rename-modes.json').exists())
            self.assertTrue((self.runtime / 'instructions/agents').is_dir())
            fail_parent_sync = False
            self.assertEqual(installer.apply(self.state, digest)['status'], 'applied')
        self.assertFalse((self.state / 'rename-modes.json').exists())
        self.success(self.operation('check', digest))

    def test_disputed_regular_copy_remains_failed_on_retry(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        target.write_text('previous managed instructions\n')
        target.chmod(0o600)
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        original_load = installer.module
        foreign = b'concurrent local instructions\n'
        sync = installer.sync_installation_directory
        exchanged = False
        synced_after_exchange = set()

        def track_sync(path):
            sync(path)
            if exchanged:
                synced_after_exchange.add(path)
                if path == self.runtime:
                    writer.write(foreign)
                    writer.truncate()
                    writer.flush()
                    os.fsync(writer.fileno())

        def load_with_racing_writer(name, path):
            loaded = original_load(name, path)
            if name == 'installation_repair':
                exchange = loaded._exchange_paths

                def observe_exchange(staged, destination):
                    nonlocal exchanged
                    exchange(staged, destination)
                    if destination == target:
                        exchanged = True

                loaded._exchange_paths = observe_exchange
            return loaded

        with (target.open('r+b') as writer,
              mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'module', side_effect=load_with_racing_writer),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=track_sync),
              self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        journal = self.state / 'copy-publication.json'
        parked = Path(json.loads(journal.read_bytes())['staging']) / 'AGENTS.md'
        self.assertTrue({parked.parent, self.runtime} <= synced_after_exchange)
        self.assertEqual(parked.read_bytes(), foreign)
        refused = self.packaged_operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Managed copy conflict preserved', refused.stdout)
        self.assertTrue(journal.is_file())
        self.assertEqual(parked.read_bytes(), foreign)
        applied = target.read_bytes()
        blocked_rollback = self.packaged_operation('rollback', digest)
        self.assertNotEqual(blocked_rollback.returncode, 0)
        self.assertIn('Managed copy conflict preserved', blocked_rollback.stdout)
        self.assertIn(str(parked.parent), blocked_rollback.stdout)
        self.assertEqual(target.read_bytes(), applied)
        self.assertEqual(parked.read_bytes(), foreign)
        self.assertTrue(journal.is_file())
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'failed')

    def test_rollback_recovers_undisputed_copy_exchange(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        original = b'previous managed instructions\n'
        target.write_bytes(original)
        target.chmod(0o600)
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        journal = self.state / 'copy-publication.json'
        sync = installer.sync_installation_directory

        def interrupt_after_exchange(path):
            if (path.name.startswith('.copy-') and journal.is_file()
                    and json.loads(journal.read_bytes())['name'] == target.name):
                self.assertNotEqual(target.read_bytes(), original)
                raise OSError('synthetic interruption after managed copy exchange')
            sync(path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=interrupt_after_exchange),
              self.assertRaisesRegex((OSError, ValueError), 'interruption after managed copy exchange')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        parked = Path(json.loads(journal.read_bytes())['staging']) / target.name
        self.assertEqual(parked.read_bytes(), original)
        load_module = installer.module

        def interrupt_restoration(name, path):
            if name == 'restoration_exchange':
                raise OSError('synthetic interruption after restoring receipt')
            return load_module(name, path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'module', side_effect=interrupt_restoration),
              self.assertRaisesRegex(OSError, 'interruption after restoring receipt')):
            sys.modules.pop('migration_scope', None)
            installer.restore(self.state, digest)
        published = self.home / 'published-agents.md'
        replacement = self.home / 'foreign-agents.md'
        shutil.copy2(target, replacement)
        target.rename(published)
        replacement.rename(target)
        foreign_inode = target.stat().st_ino
        blocked = self.packaged_operation('rollback', digest)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('Managed copy conflict preserved', blocked.stdout)
        self.assertEqual(target.stat().st_ino, foreign_inode)
        published.replace(target)
        self.assertEqual(self.success(self.operation('rollback', digest))['status'], 'rolled_back')
        self.assertFalse(journal.exists())
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(parked.read_bytes(), original)

    def test_apply_rechecks_the_displaced_copy_after_projection(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        target.write_bytes(b'previous instructions\n')
        target.chmod(0o600)
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        projector = installer.projector
        receipt = self.state / 'copy-publication-AGENTS.md.json'

        def project_then_edit(*args, **kwargs):
            projector(*args, **kwargs)
            parked = Path(json.loads(receipt.read_bytes())['staging']) / target.name
            parked.write_bytes(b'late local edit\n')

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'projector', side_effect=project_then_edit),
              self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        self.assertTrue(receipt.is_file())
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'failed')

    def test_applied_check_requires_changed_copy_journal(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        target.write_text('prior instructions')
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        journal = self.state / 'copy-publication-AGENTS.md.json'
        parked = journal.rename(self.state / 'held-copy-journal')
        for action in ('check', 'rollback'):
            refused = self.packaged_operation(action, digest)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('Missing managed copy journal', refused.stdout)
        parked.rename(journal)
        self.success(self.operation('check', digest))
        self.success(self.operation('rollback', digest))
        journal.rename(parked)
        refused = self.packaged_operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Missing managed copy journal', refused.stdout)
        parked.rename(journal)
        self.success(self.operation('rollback', digest))

    def test_ordinary_rollback_retains_the_equivalent_live_generation(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        target.write_bytes(b'prior instructions')
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        equivalent = self.home / 'equivalent.md'
        shutil.copy2(target, equivalent)
        inode = equivalent.stat().st_ino
        equivalent.replace(target)
        self.success(self.operation('rollback', digest))
        journal = self.state / 'rollback-copy-publication-AGENTS.md.json'
        parked = Path(json.loads(journal.read_bytes())['staging']) / target.name
        self.assertEqual(parked.stat().st_ino, inode)
        self.assertEqual(target.read_bytes(), b'prior instructions')
        held = journal.rename(self.state / 'held-inverse-journal')
        refused = self.packaged_operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Missing managed copy journal', refused.stdout)
        self.assertEqual(parked.stat().st_ino, inode)
        held.rename(journal)
        self.success(self.operation('rollback', digest))

    def test_applied_rollback_preserves_an_edited_displaced_copy(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        target.write_text('previous instructions')
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        before = self.snapshot()
        receipt = self.state / 'copy-publication-AGENTS.md.json'
        parked = Path(json.loads(receipt.read_bytes())['staging']) / target.name
        parked.write_text('caller edit')
        self.assertNotEqual(self.operation('apply', digest).returncode, 0)
        self.assertNotEqual(self.operation('check', digest).returncode, 0)
        refused = self.operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(parked.read_text(), 'caller edit')
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'applied')

    def test_rollback_rechecks_completed_inverse_journal_on_retry(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        target.write_text('prior instructions')
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        published = target.read_bytes()
        mode = target.stat().st_mode & 0o777
        target.chmod(mode | 0o200)
        writer = self.enterContext(target.open('r+b', buffering=0))
        target.chmod(mode)

        def save_through_open_inode(content):
            writer.seek(0)
            writer.write(content)
            writer.truncate()

        installer = self.import_installer(self.payload)
        recover = installer.recover_copied_publication
        journal = installer.completed_copy_journal(self.state, target.name, rollback=True)
        parked = None

        def edit_displaced_after_exchange(*args, **kwargs):
            nonlocal parked
            result = recover(*args, **kwargs)
            if parked is None and journal.is_file():
                parked = Path(json.loads(journal.read_bytes())['staging']) / target.name
                save_through_open_inode(b'late caller edit')
            return result

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'recover_copied_publication', side_effect=edit_displaced_after_exchange),
              self.assertRaisesRegex(ValueError, 'Managed copy conflict preserved')):
            sys.modules.pop('migration_scope', None)
            installer.restore(self.state, digest)
        self.assertEqual(parked.read_text(), 'late caller edit')
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'restoring')
        self.assertNotEqual(self.operation('rollback', digest).returncode, 0)
        save_through_open_inode(published)
        self.success(self.operation('rollback', digest))
        self.assertEqual(target.read_text(), 'prior instructions')
        completed = (self.state / 'result.json').read_bytes()
        save_through_open_inode(b'edit after completed rollback')
        refused = self.operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Managed copy conflict preserved', (self.state / 'diagnostic.json').read_text())
        self.assertEqual((self.state / 'result.json').read_bytes(), completed)
        self.assertEqual(parked.read_bytes(), b'edit after completed rollback')
        self.assertEqual(target.read_text(), 'prior instructions')
        save_through_open_inode(published)
        self.success(self.operation('rollback', digest))
        forward = installer.completed_copy_journal(self.state, target.name)
        original = Path(json.loads(forward.read_bytes())['staging']) / target.name
        original.write_bytes(b'forward edit after completed rollback')
        refused = self.packaged_operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(str(original.parent), refused.stdout)
        self.assertEqual((self.state / 'result.json').read_bytes(), completed)
        self.assertEqual(original.read_bytes(), b'forward edit after completed rollback')

    def test_directory_rollback_preserves_changed_displaced_tree(self):
        target = self.runtime / 'instructions'
        self.assertTrue(target.is_symlink())
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        self.assertFalse(target.is_symlink())
        installer = self.import_installer(self.payload)
        journal = self.state / 'rollback-copy-publication.json'
        sync = installer.sync_installation_directory

        def interrupt_directory_rollback(path):
            if (path.name.startswith('.restore-') and journal.is_file()
                    and json.loads(journal.read_bytes())['name'] == target.name):
                self.assertTrue(target.is_symlink())
                raise OSError('synthetic rollback parent sync failure')
            sync(path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=interrupt_directory_rollback),
              self.assertRaisesRegex(OSError, 'rollback parent sync failure')):
            sys.modules.pop('migration_scope', None)
            installer.restore(self.state, digest)
        parked = Path(json.loads(journal.read_bytes())['staging']) / target.name / 'compact-prompt.md'
        original = parked.read_bytes()
        mode = parked.stat().st_mode & 0o777
        parked.chmod(mode | 0o200)
        parked.write_bytes(original + b'\nA concurrent save.\n')
        parked.chmod(mode)
        refused = self.packaged_operation('rollback', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Managed copy conflict preserved', refused.stdout)
        self.assertIn('A concurrent save.', parked.read_text())
        self.assertTrue(target.is_symlink())
        self.assertTrue(journal.is_file())
        parked.chmod(mode | 0o200)
        parked.write_bytes(original)
        parked.chmod(mode)
        self.assertEqual(self.success(self.operation('rollback', digest))['status'], 'rolled_back')
        self.assertFalse(journal.exists())

    def test_packaged_projector_rejects_invalid_inherited_installation_lock(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        before = self.snapshot()
        rejected = subprocess.run(['/bin/bash', str(self.payload / 'scripts/link-configs.sh'),
                                   '--repair', '--scope', 'codex'],
                                  cwd=self.payload, env=self.installed_env() | {'DOTS_INSTALLATION_LOCK_FD': '999'},
                                  text=True, capture_output=True, timeout=30, check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Invalid inherited installation lock', rejected.stdout + rejected.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_standalone_deployed_commands_preserve_installation_evidence(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        installer = self.import_installer(self.payload)
        with installer.installation_lock(self.home):
            self.assertNotEqual(self.operation('check', digest).returncode, 0)
        self.success(self.operation('check', digest))

        config = self.runtime / 'config.toml'
        original = config.read_bytes()
        inode = config.stat().st_ino
        observed = tomllib.loads(original.decode())
        observed['notify'] = ['/synthetic/SkyComputerUseClient']
        config.write_text(GEN.toml_document(observed))
        drifted = config.read_bytes()
        scrub = subprocess.run([sys.executable, '-B',
            str(self.payload / 'codex/scripts/scrub-computer-use-config.py'),
            '--config-path', str(config), '--repair', '--json'],
            cwd=self.payload, env=self.installed_env(), capture_output=True, text=True, timeout=60, check=False)
        self.assertNotEqual(scrub.returncode, 0)
        self.assertEqual(json.loads(scrub.stdout)["reason"], "config_parser_failed")
        self.assertEqual(config.read_bytes(), drifted)
        self.assertEqual(config.stat().st_ino, inode)
        config.write_bytes(original)

        parked = config.with_suffix('.parked')
        config.rename(parked)
        try:
            projection = subprocess.run(['/bin/bash', str(self.payload / 'scripts/link-configs.sh'),
                '--repair', '--scope', 'codex', '--codex-home', str(self.runtime)], cwd=self.payload, env=self.installed_env(),
                capture_output=True, text=True, timeout=60, check=False)
            self.assertNotEqual(projection.returncode, 0)
            self.assertIn('missing deployed config requires installer recovery', projection.stdout + projection.stderr)
            self.assertFalse(config.exists())
            direct = subprocess.run([sys.executable, '-B', str(self.payload / 'codex/scripts/admit-policy-fixture.py'),
                '--map', str(self.payload / 'codex/projection-map.json'), '--publish-initial-config'],
                cwd=self.payload, env=self.installed_env(), capture_output=True, text=True, timeout=60, check=False)
            self.assertNotEqual(direct.returncode, 0)
            self.assertIn('Deployed config publication requires installer apply or recovery', direct.stdout + direct.stderr)
            self.assertFalse(config.exists())
        finally:
            parked.rename(config)
        self.success(self.operation('check', digest))
        self.success(self.operation('rollback', digest))

    def test_config_exchange_stops_if_journal_cannot_be_synced(self):
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        target = self.runtime / 'config.toml'
        before, original = target.lstat(), target.read_bytes()
        sync_directory = installer.sync_installation_directory

        def fail_receipt_sync(path):
            if path == self.state:
                journal = json.loads((self.state / 'result.json').read_bytes())
                if 'retained_generation_path' in journal:
                    self.assertEqual(journal['status'], 'applying')
                    self.assertTrue(Path(journal['retained_generation_path']).is_file())
                    raise OSError('synthetic state directory sync failure')
            sync_directory(path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=fail_receipt_sync),
              self.assertRaisesRegex(ValueError, 'retained generation remains at')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(target.lstat().st_ino, before.st_ino)
        failed = json.loads((self.state / 'result.json').read_bytes())
        self.assertEqual(failed['status'], 'failed')
        self.assertTrue(Path(failed['retained_generation_path']).is_file())
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', wraps=sync_directory) as synced):
            sys.modules.pop('migration_scope', None)
            self.assertEqual(installer.apply(self.state, digest)['status'], 'applied')
        synced.assert_called_once_with(self.state)

    def test_first_config_install_waits_for_durable_applying_receipt(self):
        config = self.runtime / 'config.toml'
        hook = self.runtime / 'hooks.json'
        config.unlink()
        hook.unlink()
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        sync = installer.sync_installation_directory

        def fail_applying_sync(path):
            if path == self.state:
                receipt = json.loads((self.state / 'result.json').read_bytes())
                self.assertEqual(receipt['status'], 'applying')
                self.assertFalse(config.exists())
                raise OSError('synthetic initial applying receipt sync failure')
            sync(path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=fail_applying_sync),
              self.assertRaisesRegex(OSError, 'initial applying receipt sync failure')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        self.assertFalse(config.exists())
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'failed')
        self.success(self.operation('apply', digest))
        hook_inode = hook.stat().st_ino
        publisher = self.state / 'publisher-backups'
        self.assertEqual(json.loads((publisher / 'hooks-generation-identity.json').read_bytes())[1], hook_inode)
        self.success(self.operation('rollback', digest))
        self.assertFalse(config.exists())
        self.assertFalse(hook.exists())
        self.assertEqual((publisher / 'hooks-generation.json').stat().st_ino, hook_inode)

    def test_first_config_retry_rejects_foreign_canonical_inode(self):
        config = self.runtime / 'config.toml'
        config.unlink()
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        original_load = installer.module

        def load_with_racing_writer(name, path):
            loaded = original_load(name, path)
            if name == 'installation_repair':
                original_installer = loaded._installer

                def wrap_absent_rename():
                    repaired = original_installer()
                    rename = repaired.rename_absent

                    def race(source, target):
                        if target == config:
                            config.write_bytes(source.read_bytes())
                            config.chmod(0o600)
                        rename(source, target)

                    repaired.rename_absent = race
                    return repaired
                loaded._installer = wrap_absent_rename
            return loaded

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'module', side_effect=load_with_racing_writer),
              self.assertRaisesRegex(ValueError, 'retained generation remains at')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        failed = json.loads((self.state / 'result.json').read_bytes())
        self.assertEqual(failed['status'], 'failed')
        slot = Path(failed['retained_generation_path'])
        live = installer.describe(config)
        self.assertEqual(config.read_bytes(), slot.read_bytes())
        self.assertNotEqual(live['inode'], failed['staged_config_identity'][1])
        for action in ('apply', 'rollback'):
            refused = self.packaged_operation(action, digest)
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(installer.describe(config), live)
            self.assertEqual(json.loads((self.state / 'result.json').read_bytes()), failed)

    def test_successor_rollback_restores_predecessor_hook_and_config_inodes(self):
        config = self.runtime / 'config.toml'
        config.unlink()
        hook = self.runtime / 'hooks.json'
        hook.write_bytes(hook.read_bytes() + b'\n')
        original = hook.read_bytes()
        original_inode = hook.stat().st_ino
        first_state, first_payload = self.state, self.payload
        first = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', first))
        first_bytes, first_inode = hook.read_bytes(), hook.stat().st_ino
        first_config, first_config_inode = config.read_bytes(), config.stat().st_ino
        self.assertNotEqual(first_inode, original_inode)
        self.second_installation()
        template = self.source_root / 'codex/templates/hooks.json'
        with template.open('ab') as stream:
            stream.write(b'\n')
        git = ['git', '-C', str(self.source_root)]
        subprocess.run([*git, 'add', 'codex/templates/hooks.json'], env=self.env,
                       capture_output=True, timeout=15, check=True)
        subprocess.run([*git, '-c', 'user.name=Dots Test', '-c', 'user.email=dots-test@example.invalid',
                        'commit', '-qm', 'change successor hook formatting'], env=self.env,
                       capture_output=True, timeout=15, check=True)
        self.source_revision = subprocess.check_output(
            [*git, 'rev-parse', 'HEAD'], env=self.env, text=True, timeout=15).strip()
        second = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', second))
        self.assertNotEqual(hook.read_bytes(), first_bytes)
        self.assertNotEqual(hook.stat().st_ino, first_inode)
        self.assertNotEqual(config.stat().st_ino, first_config_inode)
        second_slot = self.state / 'publisher-backups/hooks-generation.json'
        parked_live = self.home / 'temporary-successor-hooks.json'
        hook.rename(parked_live)
        hook.write_bytes(first_bytes)
        hook.chmod(0o600)
        try:
            refused = self.packaged_operation('rollback', second)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('Hook generation conflict preserved', refused.stdout)
            self.assertEqual(second_slot.stat().st_ino, first_inode)
        finally:
            parked_live.replace(hook)
        parked_config = self.home / 'temporary-successor-config.toml'
        successor_config = config.read_bytes()
        config.rename(parked_config)
        try:
            for alternative in (first_config, successor_config):
                config.write_bytes(alternative)
                config.chmod(0o600)
                snapshot = self.snapshot()
                refused = self.packaged_operation('rollback', second)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('Staged runtime configuration identity differs', refused.stdout)
                self.assertEqual(self.snapshot(), snapshot)
        finally:
            parked_config.replace(config)
        self.success(self.operation('rollback', second))
        self.assertEqual(hook.read_bytes(), first_bytes)
        self.assertEqual(hook.stat().st_ino, first_inode)
        self.assertEqual(config.read_bytes(), first_config)
        self.assertEqual(config.stat().st_ino, first_config_inode)
        pin = second_slot.with_name('hooks-generation-identity.json')
        journal = self.state / 'rollback-copy-publication-hooks.json.json'
        saved = [(path, self.home / path.name) for path in (second_slot, pin, journal)]
        for path, held in saved:
            path.rename(held)
        refused = self.packaged_operation('rollback', second)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Missing displaced hook identity', refused.stdout)
        self.assertEqual(hook.stat().st_ino, first_inode)
        for path, held in saved:
            held.rename(path)
        self.success(self.operation('rollback', second))
        self.state, self.payload = first_state, first_payload
        self.success(self.packaged_operation('check', first))
        self.success(self.packaged_operation('rollback', first))
        self.assertEqual(hook.read_bytes(), original)
        self.assertEqual(hook.stat().st_ino, original_inode)
        self.assertFalse(config.exists())

    def test_failure_receipt_error_preserves_projector_error_and_recovery_path(self):
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        save = installer.save

        def save_except_failed(path, record):
            if record.get('status') == 'failed':
                raise OSError('fixture receipt failure')
            save(path, record)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'save', side_effect=save_except_failed),
              mock.patch.object(installer, 'projector', side_effect=ValueError('fixture projector failure')),
              self.assertRaises(ValueError) as failure):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        receipt = json.loads((self.state / 'result.json').read_bytes())
        self.assertEqual(receipt['status'], 'applying')
        self.assertTrue(Path(receipt['retained_generation_path']).is_file())
        for detail in ('fixture projector failure', receipt['retained_generation_path'], 'fixture receipt failure'):
            self.assertIn(detail, str(failure.exception))

    def test_instruction_freshness_accepts_applied_installation_inventory(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        result = subprocess.run(
            [sys.executable, '-B', str(self.source_root / 'scripts/check-public-guidance.py'), '--runtime-home', str(self.runtime)],
            cwd=self.source_root, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unsynced_config_slot_is_diagnostic_only(self):
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        target = self.runtime / 'config.toml'
        original = installer.describe(target)
        sync = installer.sync_installation_directory
        failed_slots = []

        def fail_slot_sync(path):
            if path.name.startswith('.config.toml.recovery-'):
                failed_slots.extend(path.iterdir())
                raise OSError('synthetic config slot sync failure')
            sync(path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=fail_slot_sync),
              self.assertRaisesRegex(ValueError, 'retained generation remains at')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        self.assertEqual(installer.describe(target), original)
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes()), {'status': 'failed', 'after': {}})
        self.assertEqual(len(failed_slots), 1)
        failed_slots[0].unlink()  # Rehearse the unsynced staging name being lost.
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))

    def test_regular_config_rollback_retries_parent_sync(self):
        target = self.runtime / 'config.toml'
        original = target.read_bytes()
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        installer = self.import_installer(self.payload)
        journal = self.state / 'rollback-copy-publication.json'
        sync = installer.sync_installation_directory
        fail = True
        synced = set()

        def sync_after_exchange(path):
            if journal.is_file():
                record = json.loads(journal.read_bytes())
                if record['name'] != target.name:
                    return sync(path)
                if fail and path == Path(record['staging']):
                    self.assertEqual(target.read_bytes(), original)
                    raise OSError('synthetic regular-file rollback sync failure')
                synced.add(path)
            sync(path)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'sync_installation_directory', side_effect=sync_after_exchange)):
            sys.modules.pop('migration_scope', None)
            with self.assertRaisesRegex(OSError, 'regular-file rollback sync failure'):
                installer.restore(self.state, digest)
            staging = Path(json.loads(journal.read_bytes())['staging'])
            self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'restoring')
            fail = False
            self.assertEqual(installer.restore(self.state, digest)['status'], 'rolled_back')
            self.assertTrue({staging, self.runtime} <= synced)
        self.assertFalse(journal.exists())
        self.assertEqual(target.read_bytes(), original)

    def test_live_and_retained_snapshots_remain_current_through_final_readback(self):
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        load = installer.module
        config = self.runtime / 'config.toml'
        hook = self.runtime / 'hooks.json'

        with config.open('ab') as writer:
            def inject_writer(name, path):
                loaded = load(name, path)
                if name == 'installation_repair':
                    snapshot = loaded._repair_file_snapshot

                    def save_during_hook_readback(target):
                        if target == hook:
                            writer.write(b'\n# retained config saved during hook readback\n')
                            writer.flush()
                        return snapshot(target)

                    loaded._repair_file_snapshot = save_during_hook_readback
                return loaded

            with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
                  mock.patch.dict(sys.modules),
                  mock.patch.object(installer, 'module', side_effect=inject_writer),
                  self.assertRaisesRegex(ValueError, 'Runtime file changed after verified readback')):
                sys.modules.pop('migration_scope', None)
                installer.apply(self.state, digest)
        failed = json.loads((self.state / 'result.json').read_bytes())
        self.assertEqual(failed['status'], 'failed')
        retained = Path(failed['retained_generation_path'])
        self.assertIn(b'# retained config saved during hook readback', retained.read_bytes())
        self.assertNotIn(b'# retained config saved during hook readback', config.read_bytes())

    def test_final_readback_rejects_changed_config_mode(self):
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        config = self.runtime / 'config.toml'
        project = installer.projector

        def change_published_mode(*args, **kwargs):
            project(*args, **kwargs)
            config.chmod(0o644)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'projector', side_effect=change_published_mode),
              self.assertRaisesRegex(ValueError, 'Published runtime configuration mode differs')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'failed')
        refused = self.packaged_operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)

    def test_unchanged_hook_replacement_blocks_before_any_publication(self):
        hook = self.runtime / 'hooks.json'
        digest = self.success(self.prepare())['plan_digest']
        expected = json.loads((self.state / 'plan.json').read_bytes())['expected']['hooks.json']
        self.assertEqual(hashlib.sha256(hook.read_bytes()).hexdigest(), expected['sha256'])
        replacement = self.home / 'identical-hooks.json'
        shutil.copy2(hook, replacement)
        replacement.replace(hook)
        before = self.snapshot()
        refused = self.operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Target changed after preparation', (self.state / 'diagnostic.json').read_text())
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'prepared')

    def test_first_hook_readback_requires_an_empty_recovery_slot(self):
        (self.runtime / 'hooks.json').unlink()
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        project = installer.projector
        slot = self.state / 'publisher-backups/hooks-generation.json'

        def project_then_fill_slot(*args, **kwargs):
            project(*args, **kwargs)
            slot.write_bytes(b'foreign')

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'projector', side_effect=project_then_fill_slot),
              self.assertRaisesRegex(ValueError, 'Retained runtime hooks')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        self.assertEqual(slot.read_bytes(), b'foreign')
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'failed')
        slot.unlink()
        self.success(self.operation('apply', digest))

    def test_hook_retry_rejects_byte_identical_live_replacement(self):
        hook = self.runtime / 'hooks.json'
        hook.write_bytes(hook.read_bytes() + b'\n')
        original = hook.read_bytes()
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        project = installer.projector

        def replace_hook_after_publication(*args, **kwargs):
            project(*args, **kwargs)
            replacement = self.home / 'identical-hooks.json'
            replacement.write_bytes(hook.read_bytes())
            replacement.chmod(0o600)
            replacement.replace(hook)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'projector', side_effect=replace_hook_after_publication),
              self.assertRaisesRegex(ValueError, 'Published runtime hook identity differs')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        slot = self.state / 'publisher-backups/hooks-generation.json'
        self.assertEqual(slot.read_bytes(), original)
        self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'failed')
        for action in ('apply', 'rollback'):
            refused = self.packaged_operation(action, digest)
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(slot.read_bytes(), original)
        retained = slot.with_name('removed-slot-for-rehearsal.json')
        slot.rename(retained)
        try:
            refused = self.packaged_operation('rollback', digest)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('Pinned hook recovery slot is missing', refused.stdout)
            self.assertEqual(retained.read_bytes(), original)
            pin = slot.with_name('hooks-generation-identity.json')
            parked_pin = pin.with_name('removed-pin-for-rehearsal.json')
            pin.rename(parked_pin)
            try:
                refused = self.packaged_operation('rollback', digest)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('Pinned hook recovery slot is missing', refused.stdout)
            finally:
                parked_pin.rename(pin)
        finally:
            retained.rename(slot)

    def test_applied_check_preserves_late_write_to_displaced_hook(self):
        hook = self.runtime / 'hooks.json'
        hook.write_bytes(hook.read_bytes() + b'\n')
        digest = self.success(self.prepare())['plan_digest']
        with hook.open('ab', buffering=0) as writer:
            self.success(self.operation('apply', digest))
            self.success(self.operation('check', digest))
            live = hook.read_bytes()
            writer.write(b'late native save')
            for action in ('check', 'apply'):
                refused = self.packaged_operation(action, digest)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('Hook generation conflict preserved', refused.stdout)
            self.assertEqual(hook.read_bytes(), live)
            slot = self.state / 'publisher-backups/hooks-generation.json'
            self.assertTrue(slot.read_bytes().endswith(b'late native save'))
            self.assertEqual(json.loads((self.state / 'result.json').read_bytes())['status'], 'applied')

    def test_hook_exchange_journal_preserves_conflict_on_retry(self):
        hook = self.runtime / 'hooks.json'
        hook.write_bytes(hook.read_bytes() + b'\n')
        old_hook = hook.read_bytes()
        old_mode = hook.lstat().st_mode & 0o7777
        digest = self.success(self.prepare())['plan_digest']
        slot = self.state / 'publisher-backups/hooks-generation.json'
        staged = (self.payload / 'codex/hooks/hooks.json').read_bytes()
        slot.write_bytes(staged)
        slot.chmod(0o400)
        refused = self.packaged_operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(hook.read_bytes(), old_hook)
        self.assertEqual(slot.read_bytes(), staged)
        self.assertEqual(slot.lstat().st_mode & 0o7777, 0o400)
        slot.chmod(0o600)
        installer = self.import_installer(self.payload)
        project = installer.projector

        def change_retained_hook(*args, **kwargs):
            project(*args, **kwargs)
            self.assertEqual(slot.read_bytes(), old_hook)
            slot.chmod(0o400)

        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'projector', side_effect=change_retained_hook),
              self.assertRaisesRegex(ValueError, 'Retained runtime hooks differ')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        result_file = self.state / 'result.json'
        self.assertEqual(json.loads(result_file.read_bytes())['status'], 'failed')
        refused = self.packaged_operation('apply', digest)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(json.loads(result_file.read_bytes())['status'], 'failed')
        self.assertEqual(slot.read_bytes(), old_hook)
        self.assertEqual(slot.lstat().st_mode & 0o7777, 0o400)
        live_hook = hook.read_bytes()
        rollback = self.packaged_operation('rollback', digest)
        self.assertNotEqual(rollback.returncode, 0)
        self.assertIn(f'Hook generation conflict preserved at {slot}', rollback.stdout)
        self.assertEqual(hook.read_bytes(), live_hook)
        self.assertEqual(slot.read_bytes(), old_hook)
        slot.chmod(old_mode)
        self.success(self.operation('apply', digest))
        self.success(self.operation('check', digest))
        self.assertEqual(slot.read_bytes(), old_hook)

    def test_retry_rejects_changed_retained_configuration(self):
        self.check_failed_apply_generation_retry(internal_failure=True, changed_retained=True)

    def test_interruption_before_exchange_keeps_recoverable_slot(self):
        self.check_interrupted_apply_generation(after_exchange=False)

    def test_interruption_after_exchange_keeps_recoverable_slot(self):
        self.check_interrupted_apply_generation(after_exchange=True)

    def test_config_rollback_recovers_undisputed_pre_exchange_interruption(self):
        self.check_interrupted_apply_generation(after_exchange=False, action='rollback')

    def test_config_rollback_recovers_undisputed_post_exchange_interruption(self):
        self.check_interrupted_apply_generation(after_exchange=True, action='rollback')

    def test_failed_apply_keeps_generation_across_successful_retry(self):
        self.check_failed_apply_generation_retry(internal_failure=False)

    def test_failed_exchange_keeps_generation_across_successful_retry(self):
        self.check_failed_apply_generation_retry(internal_failure=True)

    def test_standalone_repair_cannot_replace_installer_pinned_config(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        config = self.runtime / 'config.toml'
        approved = config.read_bytes()
        inode = config.stat().st_ino
        receipt = self.state / 'result.json'
        applied = receipt.read_bytes()
        self.assertIn('staged_config_identity', json.loads(applied))
        observed = tomllib.loads(approved.decode())
        observed['approval_policy'] = 'never'
        config.write_text(GEN.toml_document(observed))
        drifted = config.read_bytes()
        backup = self.home / 'tmp/repair-backup.toml'
        command = [sys.executable, '-B', str(self.payload / 'codex/scripts/repair-runtime-config-drift.py'),
                   '--config-path', config.name, '--repair', '--json', '--backup-path', str(backup)]
        result = subprocess.run(command, env=self.installed_env(), cwd=self.runtime,
            capture_output=True, text=True, timeout=60, check=False)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('installation_config_recovery_required', result.stdout)
        self.assertFalse(backup.exists())
        self.assertEqual(config.read_bytes(), drifted)
        self.assertEqual(config.stat().st_ino, inode)
        self.assertEqual(receipt.read_bytes(), applied)
        config.write_bytes(approved)
        self.success(self.operation('check', digest))
        self.success(self.operation('rollback', digest))

    def test_partial_rollback_preserves_unjournalled_config(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        receipt = self.state / 'result.json'
        receipt.write_text(json.dumps({'status': 'failed', 'after': {}}))
        current = self.snapshot()
        self.assertNotEqual(current['config.toml'], self.before['config.toml'])
        self.assertNotEqual(self.operation('rollback', digest).returncode, 0)
        self.assertIn('without a staged generation receipt', (self.state / 'diagnostic.json').read_text())
        self.assertEqual(self.snapshot(), current)
        self.assertEqual(json.loads(receipt.read_text())['status'], 'failed')

    def test_partial_cutover_rolls_back_without_resuming_activation(self):
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        with mock.patch.dict(
                os.environ, self.installed_env(), clear=True), mock.patch.dict(sys.modules), mock.patch.object(
                installer, 'projector', side_effect=ValueError('synthetic projector refusal')):
            sys.modules.pop('migration_scope', None)
            with self.assertRaisesRegex(ValueError, 'synthetic projector refusal'):
                installer.apply(self.state, digest)
        self.assertEqual(json.loads((self.state / 'result.json').read_text())['status'], 'failed')
        self.assertNotEqual(self.snapshot()['config.toml'], self.before['config.toml'])
        with mock.patch.dict(
                os.environ, self.installed_env(), clear=True), mock.patch.dict(sys.modules):
            sys.modules.pop('migration_scope', None)
            installer.restore(self.state, digest)
        self.assert_restored_snapshot(self.before)

    def test_partial_rollback_requires_published_forward_journal_on_retry(self):
        target = self.runtime / 'AGENTS.md'
        target.unlink(missing_ok=True)
        target.write_text('prior instructions')
        digest = self.success(self.prepare())['plan_digest']
        installer = self.import_installer(self.payload)
        with (mock.patch.dict(os.environ, self.installed_env(), clear=True),
              mock.patch.dict(sys.modules),
              mock.patch.object(installer, 'projector', side_effect=ValueError('synthetic refusal')),
              self.assertRaisesRegex(ValueError, 'synthetic refusal')):
            sys.modules.pop('migration_scope', None)
            installer.apply(self.state, digest)
        journal = installer.completed_copy_journal(self.state, target.name)
        self.assertTrue(journal.is_file())
        self.success(self.operation('rollback', digest))
        self.assertEqual(target.read_text(), 'prior instructions')
        parked = journal.with_suffix('.parked')
        journal.rename(parked)
        try:
            self.assertNotEqual(self.operation('rollback', digest).returncode, 0)
            self.assertIn('Missing managed copy journal', (self.state / 'diagnostic.json').read_text())
            self.assertEqual(target.read_text(), 'prior instructions')
        finally:
            parked.rename(journal)
        self.success(self.operation('rollback', digest))

    def test_rehearsal_refuses_credentials_and_nested_auth_alias(self):
        self.success(self.prepare())
        command = [sys.executable, '-B', str(self.payload / 'codex/scripts/admit-hook-fixture.py'), '{}']
        def run(env):
            return subprocess.run(command, env=env, cwd=self.payload,
                capture_output=True, text=True, timeout=15, check=False)
        clean = self.installed_env()
        self.assertEqual(run(clean).returncode, 0)
        self.assertNotEqual(run(clean | {'GH_TOKEN': 'synthetic-not-a-token'}).returncode, 0)
        self.assertNotEqual(run(clean | {'CODEX_HOOK_OTEL_ENDPOINT': 'https://example.invalid'}).returncode, 0)
        store = self.home / '.config/gh'
        store.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other).resolve()
            (outside / 'auth.yml').write_text('synthetic: true\n')
            alias = self.home / 'auth-alias'
            alias.mkdir()
            (alias / 'nested').symlink_to(outside, target_is_directory=True)
            (store / 'alias').symlink_to(alias, target_is_directory=True)
            self.assertNotEqual(run(clean).returncode, 0)
        self.assertEqual(self.snapshot(), self.before)

    def test_target_modes_cannot_select_the_wrong_home(self):
        for home, mode in ((Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(), 'rehearsal'),
                           (self.home, 'machine')):
            result = self.run_cli('prepare', '--home', home, '--state-dir', self.state,
                '--bindings', self.bindings, '--braid-bin', self.fixture.bin / 'braid', '--mode', mode,
                '--source-revision', self.source_revision)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(self.state.exists())
            self.assertEqual(self.snapshot(), self.before)

    def test_packaged_aikido_defaults_launch_without_widening_resource_roots(self):
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        binary = self.runtime / 'utilities/aikido-mcp/bin/aikido-mcp'
        binary.parent.mkdir(parents=True)
        binary.write_text('#!/bin/sh\nprintf "packaged-provider:%s\\n" "$1"\n')
        binary.chmod(0o755)
        reference = self.runtime / 'aikido-mcp.env'
        reference.write_text('SYNTHETIC_REFERENCE=fixture-only\n')
        provider = self.home / 'tmp/op-fixture'
        provider.write_text('#!/bin/sh\n[ "$1" = run ] && [ "$2" = --env-file ] && [ "$4" = -- ] || exit 99\n'
                            'shift 4\nexec "$@"\n')
        provider.chmod(0o755)
        command = ['bash', str(self.runtime / 'scripts/aikido-mcp.sh'), 'space in argument']

        def launch(**overrides):
            return subprocess.run(command, env=self.installed_env() | {'OP_BIN': str(provider)} | overrides,
                                  cwd=self.payload, capture_output=True, text=True, timeout=20, check=False)

        for overrides in ({}, {'AIKIDO_MCP_USE_OP_RUN': '0'}):
            result = launch(**overrides)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout, 'packaged-provider:space in argument\n')
        spec = importlib.util.spec_from_file_location('packaged_provider_scope', self.payload / 'codex/scripts/deployment_scope.py')
        scope = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scope)
        with mock.patch.dict(os.environ, self.installed_env(), clear=True):
            context = scope.context()
            for name in ('op', 'op-beta'):
                path = Path('/usr/local/bin') / name
                self.assertEqual(scope.require_provider_input(path, 'onepassword', context | {'mode': 'machine'}), path)
                with self.assertRaises(ValueError):
                    scope.require_provider_input(path, 'onepassword', context)
            with self.assertRaises(ValueError):
                scope.require_provider_input('/bin/sh', 'onepassword', context | {'mode': 'machine'})
            protected = Path('/opt/dots-hook-tools') / ('a' * 64) / 'bin/aikido-mcp'
            self.assertEqual(scope.require_provider_input(binary, 'aikido-binary', context), binary)
            self.assertEqual(scope.require_provider_input(binary, 'aikido-binary',
                context | {'mode': 'machine'}, _aikido_resolver=lambda: protected), protected)
            with self.assertRaisesRegex(ValueError, 'overrides are not admitted'):
                scope.require_provider_input('/bin/sh', 'aikido-binary',
                    context | {'mode': 'machine'}, _aikido_resolver=lambda: protected)
            for output in (binary, reference):
                with self.assertRaises(ValueError):
                    scope.require_path(output, output=True, data=context)
        # Named provider-input admission does not admit generic helper reads or outputs.
        generic = subprocess.run([sys.executable, '-B', str(self.runtime / 'scripts/admit-hook-fixture.py'),
                                  '--provider-path', str(binary)], env=self.installed_env(),
                                 cwd=self.payload, capture_output=True, text=True, timeout=15, check=False)
        self.assertNotEqual(generic.returncode, 0)
        for overrides in ({'OP_BIN': '/usr/local/bin/op'},
                          {'AIKIDO_MCP_BIN': '/bin/sh'},
                          {'AIKIDO_MCP_ENV_FILE': '/outside-reference'}):
            self.assertNotEqual(launch(**overrides).returncode, 0)
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external).resolve() / 'sentinel'
            outside.write_bytes(b'owned external fixture')
            for path in (binary, reference):
                original, mode = path.read_bytes(), path.stat().st_mode & 0o777
                path.unlink()
                path.symlink_to(outside)
                try:
                    self.assertNotEqual(launch().returncode, 0)
                    self.assertEqual(outside.read_bytes(), b'owned external fixture')
                finally:
                    path.unlink()
                    path.write_bytes(original)
                    path.chmod(mode)
        local_additions = {name: value for name, value in self.snapshot().items()
                           if name not in self.before and name != '.dots-package.json' and value[0] != 'retained_generation'}
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before | local_additions)

    @unittest.skipUnless(os.environ.get('DOTS_CODEX_BIN'), 'Installed CLI required for native installation proof')
    def test_native_loading_and_hook_discovery_after_installation(self):
        from test_hook_discovery import AppServer
        digest = self.success(self.prepare())['plan_digest']
        self.success(self.operation('apply', digest))
        server = AppServer(SimpleNamespace(repo=self.payload, env=self.installed_env()),
                           strict_config=True, enable_hooks=False)
        self.addCleanup(server.close)
        server.rpc('initialize', {'clientInfo': {'name': 'dots-install-proof', 'version': '1.0.0'},
                                 'capabilities': {'experimentalApi': True}})
        config = server.rpc('config/read', {'cwd': str(self.payload), 'includeLayers': True})
        self.assertEqual(config['config']['approvals_reviewer'], 'auto_review')
        installed = tomllib.loads((self.runtime / 'config.toml').read_text())
        launcher = Path(installed['mcp_servers']['aikido']['command'])
        self.assertEqual(launcher, self.payload / 'codex/scripts/aikido-mcp.sh')
        self.assertTrue(launcher.is_file() and launcher.stat().st_mode & 0o111)
        self.assertEqual(installed['plugins']['drawio@drawio'], {'enabled': True})
        self.assertTrue(Path(installed['experimental_compact_prompt_file']).is_file())
        self.assertNotIn('hooks', installed)
        hooks = server.rpc('hooks/list', {'cwds': [str(self.payload)]})['data'][0]
        canonical = json.loads((ROOT / 'codex/templates/hooks.json').read_text())['hooks']
        expected_count = sum(len(group['hooks']) for groups in canonical.values() for group in groups)
        self.assertGreater(expected_count, 0)
        self.assertEqual(len(hooks['hooks']), expected_count)
        self.assertFalse(hooks['errors'], hooks)
        self.assertFalse(hooks['warnings'], hooks)
        self.assertTrue(all(hook['sourcePath'] == str(self.runtime / 'hooks.json') for hook in hooks['hooks']))
        self.assertTrue(all(hook['trustStatus'] == 'untrusted' for hook in hooks['hooks']))
        server.close()
        for name in ('docs', 'oss-local', 'oss-local-code', 'oss-local-fallback',
                     'oss-security', 'oss-cloud', 'oss-inspect'):
            result = subprocess.run([os.environ['DOTS_CODEX_BIN'], '--profile', name,
                '-c', 'mcp_oauth_credentials_store="file"', 'mcp', 'list', '--json'],
                env=self.installed_env(), cwd=self.payload, capture_output=True, text=True, timeout=20, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if name.startswith('oss-'):
                self.assertTrue(all(not item.get('enabled', True) for item in json.loads(result.stdout)))
                profile = tomllib.loads((self.runtime / (name + '.config.toml')).read_text())
                self.assertEqual(profile['default_permissions'], 'readonly-net')
                if 'model_catalog_json' in profile:
                    self.assertTrue(Path(profile['model_catalog_json']).is_file())
        # Native Codex may start its OAuth lock store asynchronously. Materialize
        # that caller-owned path before taking the rollback baseline.
        (self.runtime / 'mcp-oauth-locks').mkdir(mode=0o700, exist_ok=True)
        local_additions = {name: value for name, value in self.snapshot().items()
                           if name not in self.before and name != '.dots-package.json' and value[0] != 'retained_generation'}
        self.success(self.operation('rollback', digest))
        self.assert_restored_snapshot(self.before | local_additions)
