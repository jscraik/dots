"""Admit the inactive handler port only with disposable event resources."""
import json
import os
import sys
import importlib.util
from pathlib import Path

_scope_spec = importlib.util.spec_from_file_location(
    'hook_admission_scope', Path(__file__).resolve().with_name('migration_scope.py'))
_scope = importlib.util.module_from_spec(_scope_spec)
_scope_spec.loader.exec_module(_scope)
deployment_module = _scope.deployment_module
require_policy_environment = _scope.require_policy_environment
require_policy_path = _scope.require_policy_path
require_policy_scope = _scope.require_policy_scope


FIXTURE_MUTABLE_PATHS = (
    'CODEX_HOME', 'CODEX_PROJECT_CONFIG_TARGET', 'DOTS_PROJECT_CONFIG_EXCEPTION',
    'CODEX_HOOK_USAGE_ROOT', 'CODEX_COMPACT_HOOK_LOG', 'CODEX_SUBAGENT_HOOK_LOG',
    'CODEX_HOOK_BYPASS_LOG', 'CODEX_RUNTIME_CARD_PATH', 'CODEX_RUNTIME_CONFIG_DRIFT_PATH',
    'CODEX_SCRATCH_PROJECT_SCRUB_PATH', 'CODEX_COMPUTER_USE_CONFIG_SCRUB_PATH',
    'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'UV_CACHE_DIR',
    'PYTHONPYCACHEPREFIX', 'CODEX_VALIDATION_UV_CACHE_DIR',
    'CODEX_VALIDATION_XDG_CACHE_HOME', 'CODEX_VALIDATION_PYTHONPYCACHEPREFIX',
)
FIXTURE_INPUT_PATHS = (
    'CODEX_DEV_ROOT', 'CODEX_LIFEOS_DIR', 'LIFEOS_DIR', 'CODEX_LIFEOS_RETRIEVER',
    'CODEX_LIFEOS_PROJECT_ROOT', 'CODEX_LIFEOS_BUN', 'TMPDIR',
)
TELEMETRY_NAMES = (
    'CODEX_HOOK_OTEL', 'CODEX_HOOK_TELEMETRY', 'CODEX_HOOK_OTEL_ENABLED', 'CODEX_HOOK_OTEL_ENDPOINT',
    'OTEL_EXPORTER_OTLP_ENDPOINT', 'OTEL_EXPORTER_OTLP_LOGS_ENDPOINT',
)


def require_fixture_home():
    home = require_policy_scope()
    require_policy_environment()
    require_policy_path(Path(__file__).resolve())
    if not os.environ.get('TMPDIR'):
        raise ValueError('An explicit disposable TMPDIR is required for hook fixtures')
    for relative in ('.codex', '.codex/state', '.codex/usage-data', '.codex/config.toml', 'dev'):
        require_policy_path(home / relative)
    return home


def require_fixture_tool_directories(tool_input):
    if isinstance(tool_input, dict):
        for name in ('cwd', 'workdir'):
            if tool_input.get(name):
                require_policy_path(Path(tool_input[name]).expanduser())


def require_fixture_event(event):
    if not isinstance(event, dict):
        raise TypeError('Hook event must be an object')
    # Read-only inputs keep their normalization behavior. Mutable paths are checked separately.
    for name in ('cwd', 'transcript_path'):
        if value := event.get(name):
            require_policy_path(Path(value).expanduser().resolve())
    require_fixture_tool_directories(event.get('tool_input'))
    card = event.get('runtime_card')
    if isinstance(card, dict) and card.get('path'):
        require_policy_path(Path(card['path']).expanduser())


def collect_fixture_resources(home):
    resources = [(home / '.codex', False), (home / '.cache', False), (home / 'tmp', True)]
    for name in (*FIXTURE_MUTABLE_PATHS, *FIXTURE_INPUT_PATHS):
        if os.environ.get(name):
            resource = require_policy_path(Path(os.environ[name]).expanduser())
            resources.append((resource, name in FIXTURE_INPUT_PATHS))
    return resources


def inspect_fixture_resource(path, input_aliases, code_links):
    require_policy_path(path)
    if not input_aliases and path.is_symlink() and path.is_dir():
        expected = code_links.get(path)
        if expected is None or path.resolve() != expected:
            raise ValueError('Mutable fixture resource directories must not be symlinks')


def require_fixture_tree(resource, input_aliases, code_links, seen):
    pending = [resource]
    while pending:
        path = pending.pop()
        inspect_fixture_resource(path, input_aliases, code_links)
        key = (path.resolve(), input_aliases)
        if path.is_dir() and key not in seen:
            seen.add(key)
            # In-root input aliases can be traversed, with every child admitted.
            pending.extend(path.iterdir())


def require_fixture_resources(home):
    resources = collect_fixture_resources(home)
    code_root = Path(__file__).resolve().parents[1]
    code_links = {home / '.codex' / name: code_root / name
                  for name in ('hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules')}
    seen = set()
    for resource, input_aliases in resources:
        require_fixture_tree(resource, input_aliases, code_links, seen)


def require_fixture_telemetry():
    # Historical regression vectors exercise only unavailable loopback or invalid endpoints.
    if not any(os.environ.get(name) for name in TELEMETRY_NAMES):
        return
    probes = os.environ.get('DOTS_LEGACY_HOOK_PROBES') == '1' and os.environ.get('DOTS_FIXTURE_ROOT')
    endpoints = [os.environ[name] for name in TELEMETRY_NAMES if 'ENDPOINT' in name and os.environ.get(name)]
    if not probes or any(endpoint not in {'http://127.0.0.1:1', 'not-a-url'} for endpoint in endpoints):
        raise ValueError('Only the original unavailable-loopback telemetry probes are admitted')


def admit(event, *, cwd_scope=None):
    deployed = deployment_module()
    if deployed is not None:
        if cwd_scope is not None:
            return deployed.admit_event(event, cwd_scope=cwd_scope)
        return deployed.admit_event(event)
    home = require_fixture_home()
    require_fixture_event(event)
    require_fixture_resources(home)
    require_fixture_telemetry()
    return home


if __name__ == '__main__':
    try:
        if len(sys.argv) == 3 and sys.argv[1] == '--provider-path':
            admit({})
            deployed = deployment_module()
            if deployed is None:
                require_policy_path(Path(sys.argv[2]))
            else:
                deployed.require_provider_input(sys.argv[2], 'onepassword')
        elif len(sys.argv) == 4 and sys.argv[1] == '--aikido-input':
            if sys.argv[2] not in {'aikido-binary', 'aikido-reference'}:
                raise ValueError('Unknown Aikido provider-input role')
            admit({})
            deployed = deployment_module()
            if deployed is None:
                admitted = require_policy_path(Path(sys.argv[3]))
            else:
                admitted = deployed.require_provider_input(sys.argv[3], sys.argv[2])
            if sys.argv[2] == 'aikido-binary':
                print(admitted)
        elif len(sys.argv) == 3 and sys.argv[1] in {'--prompt-cwd', '--pre-tool-cwd', '--stop-cwd'}:
            admit(json.loads(sys.argv[2]), cwd_scope=sys.argv[1])
        else:
            admit(json.loads(sys.argv[1]))
    except (IndexError, OSError, TypeError, ValueError, RuntimeError) as exc:
        # Deployment checks attach only fixed stage/field/error labels. Keep
        # legacy fixture errors unchanged; never add rejected resource values.
        diagnostic = getattr(exc, '_dots_admission_diagnostic', None)
        print(f'hook fixture admission failed: {diagnostic if isinstance(diagnostic, str) else exc}',
              file=sys.stderr)
        raise SystemExit(2)
