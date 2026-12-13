"""Limit event diagnostics to fixed names and enforce rehearsal environment isolation."""

import os
from pathlib import Path

PROVIDER_KEYS = ('GITHUB_TOKEN', 'GH_TOKEN', 'GH_ENTERPRISE_TOKEN',
                 'GITHUB_ENTERPRISE_TOKEN', 'OPENAI_API_KEY', 'OP_SERVICE_ACCOUNT_TOKEN')
# Native app metadata is not consumed by migrated handlers. It adds no resource
# root, provider input or execution authority; rehearsals retain path isolation.
_NATIVE_APP_METADATA = frozenset({
    'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_TECTONIC_PATH',
    'CODEX_APP_RUNTIME_CLI_PATH', 'CODEX_MCP_NODE_PATH',
})
_ENVIRONMENT_PATHS = ('GH_CONFIG_DIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
                      'TMPDIR', 'CODEX_CONFIG_SOURCE_ROOT', 'CODEX_SOURCE_SCHEMA_PATH',
                      'CODEX_PROJECT_CONFIG_SEARCH_ROOTS')
_DIAGNOSTIC_FIELDS = {
    'deployment': frozenset({'context', 'policy_roots', 'final_context'}),
    'environment': frozenset(_ENVIRONMENT_PATHS) | _NATIVE_APP_METADATA | {
        'configuration', 'CODEX_HOME', 'CODEX_HOOK_USAGE_ROOT', 'CODEX_COMPACT_HOOK_LOG',
        'CODEX_SUBAGENT_HOOK_LOG', 'CODEX_HOOK_BYPASS_LOG', 'CODEX_RUNTIME_CARD_PATH',
        'other_CODEX_path', 'other_DOTS_path',
    },
    'event': frozenset({'cwd', 'transcript_path', 'tool_input.cwd',
                        'tool_input.workdir', 'runtime_card.path'}),
    'outputs': frozenset({'.codex/state', '.codex/usage-data', '.codex/.tmp'}),
}
_ADMISSION_ERRORS = (IndexError, OSError, TypeError, ValueError, RuntimeError)
_SAFE_DIAGNOSTICS = frozenset(
    f'stage={stage}; field={field}; error={kind.__name__}'
    for stage, fields in _DIAGNOSTIC_FIELDS.items() for field in fields
    for kind in _ADMISSION_ERRORS
)


def _annotate_rejection(error, stage, field):
    # Diagnostic metadata must never replace the original rejection.
    try:
        if getattr(error, '_dots_admission_diagnostic', None) in _SAFE_DIAGNOSTICS:
            return
        kind = next(kind for kind in _ADMISSION_ERRORS if isinstance(error, kind))
        diagnostic = f'stage={stage}; field={field}; error={kind.__name__}'
        if diagnostic in _SAFE_DIAGNOSTICS:
            error._dots_admission_diagnostic = diagnostic
    except (AttributeError, TypeError):
        pass


def _checked(stage, field, operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except _ADMISSION_ERRORS as error:
        _annotate_rejection(error, stage, field)
        raise


def _require_rehearsal_environment(home, resources):
    if any(os.environ.get(name) for name in PROVIDER_KEYS):
        raise ValueError('Provider credentials are not admitted in rehearsals')
    names = ('CODEX_HOOK_OTEL', 'CODEX_HOOK_TELEMETRY', 'CODEX_HOOK_OTEL_ENABLED',
             'CODEX_HOOK_OTEL_ENDPOINT', 'OTEL_EXPORTER_OTLP_ENDPOINT', 'OTEL_EXPORTER_OTLP_LOGS_ENDPOINT')
    if any(os.environ.get(name) for name in names):
        raise ValueError('Telemetry is not admitted in rehearsals')
    resources.require_rehearsal_auth_store(home)


def require_environment(data, require_path, resources):
    if data['mode'] == 'rehearsal':
        _require_rehearsal_environment(Path(data['home']), resources)
    for name in _ENVIRONMENT_PATHS:
        for value in os.environ.get(name, '').split(os.pathsep):
            if value:
                _checked('environment', name, require_path, Path(value).expanduser(), data=data)


def _check_event_output_snapshot(resolved_roots, native_roots, resolved_native_roots, admitted_outputs,
                                 context, native_only_roots, native_only_path):
    if any(path.resolve() != resolved for path, resolved in resolved_roots.items()):
        raise ValueError('Output resource alias changed during admission')
    final = _checked('deployment', 'final_context', context)
    if (native_only_roots(final) != native_roots
            or any(path.resolve() != resolved or native_only_path(path, resolved, final)
                   for path, resolved in (admitted_outputs or {}).items())
            or tuple(path.resolve() for path in native_roots) != resolved_native_roots):
        raise ValueError('Native-only output boundary changed during admission')


def admit_event(event, cwd_scope, data, events, operations, context, native_only_roots, native_only_path):
    native_roots = native_only_roots(data)
    resolved_native_roots = tuple(path.resolve() for path in native_roots)
    admitted_outputs = {} if native_roots else None
    events.require_event_inputs(event, data, operations, cwd_scope)
    events.require_environment_paths(os.environ, data, operations, _DIAGNOSTIC_FIELDS['environment'],
                                     _NATIVE_APP_METADATA, admitted_outputs)
    home, resolved_roots = events.require_output_paths(data, operations, admitted_outputs)
    _check_event_output_snapshot(resolved_roots, native_roots, resolved_native_roots, admitted_outputs,
                                 context, native_only_roots, native_only_path)
    return home


def macos_temp_path(subprocess):
    try:
        result = subprocess.run(['/usr/bin/getconf', 'DARWIN_USER_TEMP_DIR'],
                                capture_output=True, text=True, check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError('OS user temporary directory unavailable') from error
    path = Path(result.stdout.strip())
    if not path.is_absolute() or '..' in path.parts or path.name != 'T':
        raise ValueError('Invalid OS user temporary directory')
    return path


def _resource_path(value, data, root_resolver, resource_roots, native_only_path):
    home, path = Path(data['home']), Path(value).absolute()
    if data['mode'] == 'rehearsal' and not path.resolve().is_relative_to(home):
        raise ValueError('Rehearsal resource leaves its owned home')
    # Bulk admission validates these immutable policy roots once up front.
    roots = resource_roots(data) if root_resolver is None else []
    resolved = path.resolve()
    if native_only_path(path, resolved, data):
        raise ValueError('Resource leaves the deployment policy scope: native-only project')
    return path, resolved, home, roots


def require_path(value, output, data, _root_resolver, _resolved_outputs, resources,
                 resource_roots, native_only_path, output_roots):
    path, resolved, home, roots = _resource_path(value, data, _root_resolver, resource_roots, native_only_path)
    resolve_root = Path.resolve if _root_resolver is None else _root_resolver
    if output:
        roots = output_roots(resources, path, resolved, home, data, resolve_root)
    elif resources.exact_read_path(path, home):
        return path
    resources.require_contained_resource(path, resolved, roots, resolve_root)
    if output and _resolved_outputs is not None:
        _resolved_outputs.setdefault(path, resolved)
    return path
