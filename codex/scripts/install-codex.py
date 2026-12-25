"""Prepare, apply, check or restore one validated Codex installation."""
import contextlib
import fcntl
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COPY_DIRECTORIES = frozenset({'hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'})
HOOK_RELEASE_PLAN = 'hook-plan.json'
SYSTEM_PATH = '/usr/bin:/bin:/usr/sbin:/sbin'
SYSTEM_EXECUTABLES = {'bash': Path('/bin/bash'), 'git': Path('/usr/bin/git')}


def system_executable(name):
    """Resolve a fixed executable whose complete path is root-controlled."""
    try:
        resolved = SYSTEM_EXECUTABLES[name].resolve(strict=True)
    except (KeyError, OSError) as error:
        raise ValueError(f'Required system executable is unavailable: {name}') from error
    info = resolved.stat()
    if (not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK)
            or any(path.stat().st_uid != 0 or path.stat().st_mode & 0o022
                   for path in (resolved, *resolved.parents))):
        raise ValueError('Required system executable is not root-controlled: ' + name)
    return str(resolved)


def child_environment():
    environment = {name: value for name, value in os.environ.items()
                   if name in {'LANG', 'LC_ALL', 'LC_CTYPE'}}
    environment['PATH'] = SYSTEM_PATH
    return environment


def protected_python_executable(toolchain=None):
    selected = hook_toolchain_snapshot()
    if toolchain is not None and selected != toolchain:
        raise ValueError('Prepared hook toolchain changed; refuse child execution')
    return selected['bin_dir'] + '/python3'


def protected_python_command(script, *arguments, toolchain=None):
    return [protected_python_executable(toolchain), '-I', '-B', str(script), *map(str, arguments)]


BRAID_STORE_PREFIX = 'braid-'
# Exact source-only differences in the reviewed 21ff7a3 installation. These
# exceptions never change the package, normal dispatch or runtime policy.
FORMATTING_REVIEW_BASELINE = {
    'codex/scripts/install-codex.py': 'd24b350b23fbb1e4dbfc3a3bcd6f16fdcccf4d3cb5397ab19f9ae1123eca4485',
    'codex/templates/projection-provenance.json': '9745b0c16d0a66b47516c44c58af1d6d3b71f05ab84c6d178a2d6065a0d8bd61',
    'tests/test_installation_route.py': '8483d068de8e37693549ef3e04256ccdce141ad7faa58e98ef67ee8fe926c9d5',
}


# Full legacy inventories accepted by the pre-PR tree at 99ae9fe, with and
# without the exact 21ff7a3 overrides above. These apply only to formatting review.
FORMATTING_REVIEW_INVENTORY_DIGESTS = frozenset({
    '9c011a1d6a36d8c1835e4ac655d73d7238f4ed5858f5c8c35480240e9e5d2def',
    '449970f09f5db141ba0c1a38a13e8d5ca3cfaa2106f7c0ad477b0fe586db17b4',
})


def restore_module(name, previous):
    if previous is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous


def execute_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(name)
    sys.modules[name] = result
    try:
        spec.loader.exec_module(result)
        return result
    finally:
        restore_module(name, previous)


def module(name, path):
    path = Path(path)
    previous = sys.modules.get('migration_scope')
    scoped = {'admit-policy-fixture.py', 'repair-runtime-config-drift.py', 'project-codex-hooks.py'}
    sibling = path.with_name('migration_scope.py')
    if path.name not in scoped or (previous is not None and Path(getattr(previous, '__file__', '')).resolve() == sibling.resolve()):
        return execute_module(name, path)
    # Isolated children need the authenticated sibling bound for the duration of the import.
    sys.modules['migration_scope'] = execute_module('installation_migration_scope', sibling)
    try:
        return execute_module(name, path)
    finally:
        restore_module('migration_scope', previous)


SCOPE = module('installation_scope', ROOT / 'codex/scripts/deployment_scope.py')


def clean_environment(home, payload, *, toolchain=None):
    env = child_environment()
    python = protected_python_executable(toolchain)
    env['PATH'] = str(Path(python).parent) + os.pathsep + SYSTEM_PATH
    env.update(HOME=str(home), CODEX_HOME=str(home / '.codex'), TMPDIR=str(home / 'tmp'),
        XDG_CONFIG_HOME=str(home / '.config'), XDG_DATA_HOME=str(home / '.local/share'),
        XDG_CACHE_HOME=str(home / '.cache'), PYTHONDONTWRITEBYTECODE='1', UV_OFFLINE='1',
        CODEX_SESSION_REPAIR_MODE='check', CODEX_CONFIG_SOURCE_ROOT=str(payload / 'codex'),
        CODEX_VALIDATION_PYTHON=python, CODEX_VALIDATION_UV_PYTHON=python,
        PYTHONNOUSERSITE='1')
    return env


def open_installation_lock(path, inherited_fd, existing_only):
    if inherited_fd is None:
        flags = os.O_RDONLY | os.O_NONBLOCK if existing_only else os.O_RDWR | os.O_CREAT
        return os.open(path, flags | os.O_NOFOLLOW, 0o600)
    if type(inherited_fd) is not int or inherited_fd < 3:
        raise ValueError('Invalid inherited installation lock')
    return os.dup(inherited_fd)


def acquire_installation_lock(path, fd):
    opened, current = os.fstat(fd), path.lstat()
    if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode)
            or opened.st_nlink != 1 or opened.st_uid != os.getuid()
            or opened.st_mode & 0o077
            or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
        raise ValueError('Unsafe installation lock')
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextlib.contextmanager
def installation_lock(home, *, inherited_fd=None, existing_only=False):
    directory = SCOPE.physical(home / '.local/state/dots')
    if not existing_only:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = SCOPE.physical(directory / 'installation.lock')
    fd = open_installation_lock(path, inherited_fd, existing_only)
    try:
        acquire_installation_lock(path, fd)
        yield fd
    finally:
        os.close(fd)


def projector_failure(state, result):
    try:
        save(state / 'projector-diagnostic.json', {'exit_code': result.returncode,
            'stdout': result.stdout, 'stderr': result.stderr})
    except OSError as exc:
        raise ValueError(f'Projector exited with status {result.returncode}; private diagnostic could not be saved') from exc
    raise ValueError('Projector refused; see the private diagnostic')


def projector(state, *args, lock_fd=None):
    context = SCOPE.context()
    env = clean_environment(Path(context['home']), ROOT)
    if lock_fd is not None:
        env['DOTS_INSTALLATION_LOCK_FD'] = str(lock_fd)
    for name in ('DOTS_DESKTOP_REVIEW_STATE', 'DOTS_DESKTOP_REVIEW_SHA256'):
        if name in os.environ:
            env[name] = os.environ[name]
    command = [system_executable('bash'), '-p', str(ROOT / 'scripts/link-configs.sh'), *args,
               '--scope', 'codex', '--codex-home', str(Path(context['home']) / '.codex')]
    result = subprocess.run(command, env=env, cwd=ROOT, capture_output=True, text=True,
        timeout=900 if context['mode'] == 'machine' else 120,
        check=False, pass_fds=() if lock_fd is None else (lock_fd,))
    if result.returncode:
        projector_failure(state, result)


def hook_toolchain_snapshot():
    """Inspect the external admin selection without executing its binaries."""
    trusted_tools = subprocess.run(
        ['/usr/bin/python3', '-I', '-S', '-B', str(ROOT / 'codex/scripts/validate-hook-toolchain.py'), '--identity'],
        env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'},
        capture_output=True, text=True, timeout=30, check=False,
    )
    if trusted_tools.returncode:
        raise ValueError('Provision and select the protected hook toolchain before preparation: '
                         + trusted_tools.stderr.strip())
    return parse_toolchain_snapshot(trusted_tools.stdout)


def parse_toolchain_snapshot(raw):
    snapshot = json.loads(raw, object_pairs_hook=SCOPE.unique)
    if (not isinstance(snapshot, dict) or set(snapshot) != {'schema_version', 'bin_dir', 'payload_sha256'}
            or type(snapshot['schema_version']) is not int or snapshot['schema_version'] != 1
            or not isinstance(snapshot['payload_sha256'], str) or len(snapshot['payload_sha256']) != 64
            or any(char not in '0123456789abcdef' for char in snapshot['payload_sha256'])
            or snapshot['bin_dir'] != '/opt/dots-hook-tools/' + snapshot['payload_sha256'] + '/bin'):
        raise ValueError('Invalid protected hook toolchain identity')
    return snapshot


def verify_hook_toolchain(plan):
    expected = plan.get('hook_toolchain')
    if expected is None or hook_toolchain_snapshot() != expected:
        raise ValueError('Prepared hook toolchain changed or was not bound; prepare a new plan')


@contextlib.contextmanager
def desktop_check_environment(state, digest):
    names = ('DOTS_DESKTOP_REVIEW_STATE', 'DOTS_DESKTOP_REVIEW_SHA256')
    old = {name: os.environ.get(name) for name in names}
    try:
        os.environ.update(dict(zip(names, (str(state), digest))))
        yield
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value



INSTALLATION_EXPORTS = frozenset({
    'runner_commands', 'runner_review', 'runner_observation', 'runner_rendered', 'verify_runner_result', 'runner_preferences', 'runner_provider_names', 'normalize_runner_paths', 'runner_network',
    'PUBLIC_CONFIG', 'PACKAGED_PUBLIC_CONFIG', 'STUDIO_SHARED_PATHS', 'verify_desktop_signature',
    'newly_admitted_projects', 'case_variant_of_trusted_project', 'reconcile_studio_shared',
    'studio_shared_defaults', 'prepared_desktop_text', 'desktop_review_baseline', 'temporary_review',
    'BRAID_STORE_PREFIX', 'COPY_DIRECTORIES', 'FIRST_ADOPTION', 'FORMATTING_REVIEW_BASELINE',
    'FORMATTING_REVIEW_INVENTORY_DIGESTS', 'HELPER_ADOPTION', 'HOOK_RELEASE_PLAN', 'INSTRUCTION_PROMPTS',
    'LOCAL_DESKTOP_PATHS', 'LOCAL_DESKTOP_PLUGINS', 'LOCAL_PACKAGE_BINDINGS', 'MACHINE_POLICY',
    'NATIVE_BUNDLED_CATALOG', 'ROOT', 'SCOPE', 'SIGNED_BUNDLED_CATALOG', 'STUDIO_CATALOGS',
    'STUDIO_DESKTOP_PATHS', 'STUDIO_INSTRUCTION_PATHS', 'STUDIO_NODE_ENV', 'THEME_PATHS',
    'TRANSITION_PRESERVED_PATHS', 'add_reviewed_native_projects', 'adoption_rule_sources', 'apply',
    'assemble', 'build_policy_transition', 'check', 'check_copy', 'checked_helper_overlay',
    'child_environment', 'clean_environment', 'completed_copy_journal', 'copy_identity', 'copy_journal',
    'copy_resource', 'describe', 'desktop_check_environment', 'effective_previous_review',
    'file_generation', 'finish_prepare', 'first_adoption_desktop', 'first_adoption_payload',
    'git_object_id', 'git_output', 'hook_toolchain_snapshot', 'installation_lock',
    'installation_projection', 'installed_machine_policy', 'instruction_delta', 'load_desktop_result',
    'load_plan', 'load_previous_review', 'load_result', 'machine_desktop_review',
    'managed_adoption_predecessor', 'managed_adoption_rules', 'managed_copy_rows', 'manifest_identities',
    'module', 'native_project_overlap', 'normalize_retired_studio', 'normalized_desktop_update',
    'packaged_braid', 'packaged_previous_review', 'packaged_source_files', 'policy_transition',
    'prepare_desktop_review', 'prepare_formatting_review', 'prepare_instruction_update',
    'preserve_existing_helper_projects', 'preserve_hook_disables', 'previous_desktop_descriptor',
    'projector', 'protected_python_command', 'public_files', 'publish_copy', 'publish_desktop_review',
    'read_json', 'rebase_reviewed_hook_keys', 'record_copied_publication', 'recover_copied_publication',
    'recover_rename_permissions', 'relocate_package_bindings', 'rename_absent', 'renameable_directories',
    'repair_usage_directory', 'restore', 'restore_module', 'restore_selected', 'retire_created_target',
    'retired_studio_rows', 'retirement_state_value', 'reviewed_desktop', 'reviewed_project_config',
    'reviewed_retirement_state', 'same', 'save', 'seal_copy_directory', 'sealed_state',
    'selected_machine_policy', 'semantic', 'source_blobs', 'source_candidate',
    'studio_baseline_preferences', 'studio_reviewed_hook_toggles', 'sync_installation_directory',
    'sync_prepared_state', 'system_executable', 'update_desktop_text', 'validate_adoption_rule_inventory',
    'validate_aikido_migration', 'validate_first_adoption_launcher', 'validate_hook_event_directory',
    'validate_policy_transition', 'validate_recovery_metadata', 'validate_rollback_predecessor',
    'verified_public_payload', 'verify_aikido_toolchain', 'verify_config_recovery',
    'verify_copy_generation', 'verify_hook_recovery', 'verify_hook_toolchain',
    'verify_instruction_policy', 'verify_instruction_prompts', 'verify_machine_predecessor',
    'verify_managed_adoption_config', 'verify_managed_backup', 'verify_parked_copies',
    'verify_preserved_aikido', 'verify_previous', 'verify_reviewed_config_slot', 'recovered_snapshot',
    'verify_studio_bundled_catalog', 'write',
})


class InstallationAPI:
    # Historical package inspections rebind ROOT on their own installer instance.
    def __getattr__(self, name):
        if name not in INSTALLATION_EXPORTS:
            raise AttributeError(name)
        try:
            return globals()[name]
        except KeyError as error:
            raise AttributeError(name) from error


def component(name, digest):
    SCOPE._BOOTSTRAP[name] = digest
    implementation = SCOPE._load_sibling(name)
    implementation.api = InstallationAPI()
    return implementation


_storage = component('installation_storage', 'e803c6b644ef031dd8a2a312a5b477c3afffdc41e98706828587c01abb24bfba')
_desktop = component('installation_desktop', 'a8960f5ac274317cfb20fcb212d63d824d92e7eba5dce42e11ea641adc4f5a93')
_policy = component('installation_policy', 'cc2014e891da2a5e89ba24e4ae12da8d84a2ce765179e638812d9ac30a84614a')
_projects = component('installation_projects', 'b7d192d76545bf923644c3fd5865a56ec2daa67435d960809f5e608fecc15bff')
_adoption = component('installation_adoption', '9ac960fb7f0e14751eab48c9b3166565ac01a7b81e4140c8b07af98e39f8f6e5')
_assembly = component('installation_assembly', '6a040cbf89e430dd77bda47e047fb9a224b728099a5b1ab10bb8fdde10a60fdd')
_preparation = component('installation_preparation', 'e20e95ee36ff36f1c4d9c2667c2a41352d6679c48d19980620e4f5b7228a867d')
_publication = component('installation_publication', '098422a2bd96a52cff0afaa6715acb5c8c1b9cbc70f161f8623f0d85da6166e9')
_rollback = component('installation_rollback', '1b2a460541efc4383de69c3823f8e0cbb2b01bba896ae7d80f54b7cc87ac5a90')
_review = component('installation_review', '439ecff254b5f785fece8a8faf307351aa2efe6e5f4bd00661c650500b4e676f')
_commands = component('installation_commands', 'd761497d91b7d4111feaa5bb126f6afd89cfcaaabed59ada93adfdce45c35a29')
_generation = component('installation_generation', 'ed8560ce5532102ca829acf11ef365099c3de6498545c2da5abacc8a97c929da')

runner_commands = _policy.runner_commands
runner_review = _generation.runner_review
runner_observation = _generation.runner_observation
runner_rendered = _generation.runner_rendered
verify_runner_result = _generation.verify_runner_result
runner_preferences = _generation.runner_preferences
runner_provider_names = _generation.runner_provider_names
normalize_runner_paths = _review.normalize_runner_paths
runner_network = _policy.runner_network
write = _storage.write
save = _storage.save
sync_installation_directory = _storage.sync_installation_directory
sync_prepared_state = _storage.sync_prepared_state
seal_copy_directory = _storage.seal_copy_directory
read_json = _storage.read_json
describe = _storage.describe
same = _storage.same
semantic = _storage.semantic
copy_resource = _storage.copy_resource
packaged_braid = _storage.packaged_braid
recover_rename_permissions = _storage.recover_rename_permissions
renameable_directories = _storage.renameable_directories
retire_created_target = _storage.retire_created_target
rename_absent = _storage.rename_absent
copy_identity = _storage.copy_identity
file_generation = _storage.file_generation
copy_journal = _storage.copy_journal
completed_copy_journal = _storage.completed_copy_journal
record_copied_publication = _storage.record_copied_publication
recover_copied_publication = _storage.recover_copied_publication
verify_parked_copies = _storage.verify_parked_copies
verify_copy_generation = _storage.verify_copy_generation
publish_copy = _storage.publish_copy
managed_copy_rows = _storage.managed_copy_rows
check_copy = _storage.check_copy

load_previous_review = _desktop.load_previous_review
packaged_previous_review = _desktop.packaged_previous_review
THEME_PATHS = _desktop.THEME_PATHS
TRANSITION_PRESERVED_PATHS = _desktop.TRANSITION_PRESERVED_PATHS
policy_transition = _desktop.policy_transition
rebase_reviewed_hook_keys = _desktop.rebase_reviewed_hook_keys
machine_desktop_review = _desktop.machine_desktop_review
effective_previous_review = _desktop.effective_previous_review
retirement_state_value = _desktop.retirement_state_value
reviewed_retirement_state = _desktop.reviewed_retirement_state
retired_studio_rows = _desktop.retired_studio_rows
normalize_retired_studio = _desktop.normalize_retired_studio
update_desktop_text = _desktop.update_desktop_text
normalized_desktop_update = _desktop.normalized_desktop_update

HELPER_ADOPTION = _policy.HELPER_ADOPTION
MACHINE_POLICY = _policy.MACHINE_POLICY
FIRST_ADOPTION = _policy.FIRST_ADOPTION
LOCAL_DESKTOP_PLUGINS = _policy.LOCAL_DESKTOP_PLUGINS
LOCAL_DESKTOP_PATHS = _policy.LOCAL_DESKTOP_PATHS
STUDIO_INSTRUCTION_PATHS = _policy.STUDIO_INSTRUCTION_PATHS
STUDIO_DESKTOP_PATHS = _policy.STUDIO_DESKTOP_PATHS
STUDIO_CATALOGS = _policy.STUDIO_CATALOGS
STUDIO_NODE_ENV = _policy.STUDIO_NODE_ENV
SIGNED_BUNDLED_CATALOG = _policy.SIGNED_BUNDLED_CATALOG
NATIVE_BUNDLED_CATALOG = _policy.NATIVE_BUNDLED_CATALOG
studio_baseline_preferences = _policy.studio_baseline_preferences
installation_projection = _policy.installation_projection
sealed_state = _policy.sealed_state
verify_preserved_aikido = _policy.verify_preserved_aikido
checked_helper_overlay = _policy.checked_helper_overlay
LOCAL_PACKAGE_BINDINGS = _policy.LOCAL_PACKAGE_BINDINGS
installed_machine_policy = _policy.installed_machine_policy
verify_machine_predecessor = _policy.verify_machine_predecessor
verify_managed_backup = _policy.verify_managed_backup
validate_rollback_predecessor = _policy.validate_rollback_predecessor
relocate_package_bindings = _policy.relocate_package_bindings
preserve_existing_helper_projects = _policy.preserve_existing_helper_projects
add_reviewed_native_projects = _policy.add_reviewed_native_projects
selected_machine_policy = _policy.selected_machine_policy

verify_studio_bundled_catalog = _projects.verify_studio_bundled_catalog
manifest_identities = _projects.manifest_identities
studio_reviewed_hook_toggles = _projects.studio_reviewed_hook_toggles
validate_hook_event_directory = _projects.validate_hook_event_directory
validate_aikido_migration = _projects.validate_aikido_migration
verify_aikido_toolchain = _projects.verify_aikido_toolchain
reviewed_project_config = _projects.reviewed_project_config
verify_previous = _projects.verify_previous
recovered_snapshot = _publication.recovered_snapshot

previous_desktop_descriptor = _adoption.previous_desktop_descriptor
native_project_overlap = _adoption.native_project_overlap
validate_adoption_rule_inventory = _adoption.validate_adoption_rule_inventory
adoption_rule_sources = _adoption.adoption_rule_sources
managed_adoption_predecessor = _adoption.managed_adoption_predecessor
verify_managed_adoption_config = _adoption.verify_managed_adoption_config
managed_adoption_rules = _adoption.managed_adoption_rules
first_adoption_payload = _adoption.first_adoption_payload
first_adoption_desktop = _adoption.first_adoption_desktop
validate_first_adoption_launcher = _adoption.validate_first_adoption_launcher

assemble = _assembly.assemble

finish_prepare = _preparation.finish_prepare
load_plan = _preparation.load_plan
validate_recovery_metadata = _preparation.validate_recovery_metadata
load_result = _preparation.load_result
publish_desktop_review = _preparation.publish_desktop_review
prepare_desktop_review = _preparation.prepare_desktop_review
reviewed_desktop = _preparation.reviewed_desktop
desktop_review_baseline = _preparation.desktop_review_baseline
temporary_review = _commands.temporary_review
verify_config_recovery = _preparation.verify_config_recovery

apply = _publication.apply
check = _publication.check
restore = _publication.restore
verify_reviewed_config_slot = _publication.verify_reviewed_config_slot
verify_hook_recovery = _publication.verify_hook_recovery

restore_selected = _rollback.restore_selected
load_desktop_result = _rollback.load_desktop_result

verified_public_payload = _review.verified_public_payload
prepare_formatting_review = _review.prepare_formatting_review
INSTRUCTION_PROMPTS = _review.INSTRUCTION_PROMPTS
instruction_delta = _review.instruction_delta
verify_instruction_policy = _review.verify_instruction_policy
selected_compact_prompt = _review.selected_compact_prompt
verify_instruction_prompts = _review.verify_instruction_prompts
prepare_instruction_update = _review.prepare_instruction_update

dispatch = _commands.dispatch
argument_parser = _commands.argument_parser

git_output = _generation.git_output
git_object_id = _generation.git_object_id
source_blobs = _generation.source_blobs
source_blob = _generation.source_blob
source_candidate = _generation.source_candidate
preserve_hook_disables = _generation.preserve_hook_disables
validate_policy_transition = _generation.validate_policy_transition
build_policy_transition = _generation.build_policy_transition
public_files = _generation.public_files
packaged_source_files = _generation.packaged_source_files
repair_usage_directory = _generation.repair_usage_directory


PUBLIC_CONFIG = 'codex/config.toml'
PACKAGED_PUBLIC_CONFIG = 'codex/templates/desktop-source.toml'
STUDIO_SHARED_PATHS = (('review_model',), ('project_doc_fallback_filenames',))
verify_bundled_projection = _projects.verify_bundled_projection
verify_desktop_signature = _adoption.verify_desktop_signature
newly_admitted_projects = _desktop.newly_admitted_projects
case_variant_of_trusted_project = _desktop.case_variant_of_trusted_project
reconcile_studio_shared = _desktop.reconcile_studio_shared
studio_shared_defaults = _desktop.studio_shared_defaults
prepared_desktop_text = _preparation.prepared_desktop_text
allowed_staging_policy = _preparation.allowed_staging_policy


def main():
    args = argument_parser().parse_args()
    try:
        result = dispatch(args)
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({'schema_version': 1, 'status': 'blocked', 'reason': str(error)}))
        return 1
    if args.mode == 'machine' and args.operation in {'prepare', 'prepare-policy-update', 'prepare-hooks'}:
        print('Before applying, review changed hooks and check which private checkouts need trust '
              'in ChatGPT Desktop on this Mac. After applying, complete any local approvals and run '
              'both fresh-session checks in codex/SYNC.md.', file=sys.stderr)
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
