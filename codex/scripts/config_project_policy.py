"""Check project trust, retained project config files, and canonical prompts."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from importlib import import_module
from pathlib import Path

from migration_scope import local_path_text

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = import_module('tomli')


ProjectContentValidator = Callable[[Path, object], list[str]]

PROJECT_CONFIG_SEARCH_ROOTS = tuple(Path(path).expanduser() for path in os.environ.get('CODEX_PROJECT_CONFIG_SEARCH_ROOTS', os.pathsep.join((str(Path.home() / 'dev'), str(Path.home() / 'Documents')))).split(os.pathsep) if path)
BORUMI_GENERATED_CONFIG_PATH = Path(local_path_text('@HOME@/Documents/Borumi AI Workspace/.codex/config.toml'))
ALLOWED_PROJECT_LOCAL_CONFIG_PATHS = (Path(local_path_text('@HOME@/dev/lifeOS/.codex/config.toml')), BORUMI_GENERATED_CONFIG_PATH)
ALLOWED_LIFEOS_PROJECT_CONFIG_KEYS = frozenset({'model_verbosity'})
ALLOWED_LIFEOS_PROJECT_CONFIG_VERBOSITY = frozenset({'low', 'medium', 'high'})
WORKSTATION_HOME_PATH = local_path_text('@HOME@')
REQUIRED_COMPACT_PROMPT_PHRASES = ('Summarise the conversation as an execution handoff', 'Objective, scope, and completion contract', 'subject to active higher-priority instructions and controls', 'Parent objective status separately from the status of the current child task', 'retain and compress every lane whose state changes the completion claim', 'Do not invent cwd, branch, files, diffs, validation, command output', 'Do not include hidden reasoning, secrets, tokens, credentials', 'Previous compaction summary', 'Do not search session history, rollout logs, hook receipts, or handoff files', 'pre_existing_user_changes:', 'codex_changes:', 'Command: (cwd=<absolute cwd>) <exact command> -> pass|fail|blocked', 'After compaction, continue from completed work and the live state', 'Resume from: <one concrete next command, file edit, validation step, decision point, or unknown>')
REQUIRED_DEVELOPER_INSTRUCTION_PHRASES = ('For reviews and diagnoses, investigate and report findings; implement when authorized', 'Do not infer authority for external mutations', 'Ask before destructive actions, dependency changes, or secret handling unless explicitly authorized', 'try materially different, safe alternatives within the authorized scope', "After compaction, resume from the handoff's objective, authorization, completed work, and blockers", 'Keep local validation, live runtime, hosted checks, reviews, and delivery status distinct', 'Carry forward authorization already granted for the same scope')


_PRUNE_DIR_NAMES = frozenset({'.git', '.tmp', '.venv', 'build', 'dist', 'node_modules', 'target', 'vendor'})
OWNED_GENERATED_CONFIG_ROOTS = (Path.home() / 'dev' / 'trace-narrative' / 'tmp' / 'screenshots',)

def _is_owned_generated_config_root(path: Path) -> bool:
    """Return whether path is inside an explicitly owned generated-output tree."""
    resolved = path.resolve()
    return any(resolved == generated_root.resolve() or generated_root.resolve() in resolved.parents for generated_root in OWNED_GENERATED_CONFIG_ROOTS)

def _iter_codex_config_files(root: Path) -> Iterator[Path]:
    """Yield project-local Codex configs while pruning dependency and build trees."""
    for dirpath, dirnames, filenames in os.walk(root):
        current_dir = Path(dirpath)
        symlinked_codex_dir = current_dir / '.codex'
        if symlinked_codex_dir.is_symlink():
            config_path = symlinked_codex_dir / 'config.toml'
            if config_path.is_file():
                yield config_path
        dirnames[:] = [name for name in dirnames if name not in _PRUNE_DIR_NAMES and (not _is_owned_generated_config_root(current_dir / name))]
        if current_dir.name == '.codex' and 'config.toml' in filenames:
            yield (current_dir / 'config.toml')

def _is_allowed_project_local_config(path: Path) -> bool:
    """Return whether ``path`` has an explicit, content-validated contract."""
    candidate = Path(os.path.abspath(path))
    return any(candidate == Path(os.path.abspath(allowed_path)) for allowed_path in ALLOWED_PROJECT_LOCAL_CONFIG_PATHS)


def _trusted_project_paths(projects: object) -> list[str]:
    if not isinstance(projects, dict):
        return []
    return sorted(
        path for path, project in projects.items()
        if isinstance(path, str) and isinstance(project, dict)
        and project.get('trust_level') == 'trusted'
    )


def _trusted_project_overlaps(paths: list[str]) -> list[tuple[str, str]]:
    overlaps = []
    for index, parent in enumerate(paths):
        prefix = parent.rstrip('/') + '/'
        overlaps.extend((parent, child) for child in paths[index + 1:] if child.startswith(prefix))
    return overlaps


def classify_trusted_project_blast_radius(config: dict[str, object]) -> list[str]:
    """Warn about broad trusted roots and redundant descendant grants."""
    paths = _trusted_project_paths(config.get('projects'))
    broad_roots = {'/', WORKSTATION_HOME_PATH, str(Path.home())}
    warnings = [
        f'warning: trusted_project_blast_radius=broad path={path!r}; requires explicit workstation acceptance'
        for path in paths if path in broad_roots
    ]
    if overlaps := _trusted_project_overlaps(paths):
        examples = ', '.join(f'{parent!r}->{child!r}' for parent, child in overlaps[:5])
        warnings.append(f'warning: trusted_project_overlap count={len(overlaps)} examples={examples}')
    return warnings


def canonical_paths_match(path: Path, expected: Path) -> bool:
    """Allow spelling differences only when the paths name the same object."""
    if path == expected:
        return True
    if str(path).casefold() != str(expected).casefold():
        return False
    try:
        return path.samefile(expected)
    except OSError:
        return False


def _developer_instruction_errors(value: object) -> list[str]:
    if value is None:
        return ['developer_instructions must be defined in the root config']
    if not isinstance(value, str) or not value.strip():
        return ['developer_instructions must be a non-empty string when provided']
    return [
        f'developer_instructions must preserve operating-contract canary {phrase!r}'
        for phrase in REQUIRED_DEVELOPER_INSTRUCTION_PHRASES if phrase not in value
    ]


def _compact_prompt_content_errors(path: Path) -> list[str]:
    try:
        content = path.read_text(encoding='utf-8')
    except OSError as exc:
        return [f'experimental_compact_prompt_file must be readable: {path} ({exc})']
    except UnicodeDecodeError as exc:
        return [f'experimental_compact_prompt_file must be valid UTF-8 text: {path} ({exc})']
    if not content.strip():
        return [f'experimental_compact_prompt_file must not be empty: {path}']
    return [
        f'experimental_compact_prompt_file must preserve compact prompt canary {phrase!r}: {path}'
        for phrase in REQUIRED_COMPACT_PROMPT_PHRASES if phrase not in content
    ]


def _compact_prompt_file_errors(value: object, source_root: Path) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, str) or not value.strip():
        return ['experimental_compact_prompt_file must be a non-empty string when provided']
    path = source_root / Path(value).expanduser()
    expected = source_root / 'instructions' / 'compact-prompt.md'
    errors = []
    if not canonical_paths_match(path, expected):
        errors.append(f'experimental_compact_prompt_file must point at the canonical repo compact prompt: {expected}')
    if not path.exists():
        return [*errors, f'experimental_compact_prompt_file must point at an existing file: {path}']
    if not path.is_file():
        return [*errors, f'experimental_compact_prompt_file must point at a file: {path}']
    return [*errors, *_compact_prompt_content_errors(path)]


def validate_prompt_customization(config: dict[str, object], source_root: Path) -> list[str]:
    """Keep CLI and Desktop prompt fields aligned with the canonical source."""
    errors = []
    if config.get('project_doc_fallback_filenames') != ['AGENT.md', 'CONTRIBUTING.md', 'CODESTYLE.md', 'ARCHITECTURE.md', 'ALGORITHM.md']:
        errors.append('project_doc_fallback_filenames must contain the canonical fallback names in order')
    errors.extend(_developer_instruction_errors(config.get('developer_instructions')))
    inline = config.get('compact_prompt')
    file = config.get('experimental_compact_prompt_file')
    if inline is not None and (not isinstance(inline, str) or not inline.strip()):
        errors.append('compact_prompt must be a non-empty string when provided')
    errors.extend(_compact_prompt_file_errors(file, source_root))
    if inline is not None and file is not None:
        errors.append('compact_prompt and experimental_compact_prompt_file must not both be set; inline compact_prompt takes precedence and would shadow the file')
    return errors


def _lifeos_content_errors(path: Path, data: object) -> list[str]:
    if not isinstance(data, dict):
        return [f'allowed LifeOS project config {path} must contain a TOML table']
    if unsupported := sorted(set(data) - ALLOWED_LIFEOS_PROJECT_CONFIG_KEYS):
        return [f'allowed LifeOS project config {path} contains unsupported top-level keys: {unsupported}; keep only {sorted(ALLOWED_LIFEOS_PROJECT_CONFIG_KEYS)}']
    verbosity = data.get('model_verbosity')
    if verbosity is not None and not isinstance(verbosity, str):
        return [f'allowed LifeOS project config {path}.model_verbosity must be a string']
    if verbosity is not None and verbosity not in ALLOWED_LIFEOS_PROJECT_CONFIG_VERBOSITY:
        return [f'allowed LifeOS project config {path}.model_verbosity must be one of {sorted(ALLOWED_LIFEOS_PROJECT_CONFIG_VERBOSITY)}']
    return []


def _validate_project_descriptor(path: Path, label: str, check: ProjectContentValidator) -> list[str]:
    if any(candidate.is_symlink() for candidate in (path, path.parent, path.parent.parent)):
        return [f'{label} {path} must be a regular file, not a symlink']
    try:
        with path.open('rb') as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return [f'{label} {path} is not valid TOML: {exc}']
    return check(path, data)


def _borumi_content_errors(path: Path, data: object) -> list[str]:
    expected = {'mcp_servers': {'borumi': {
        'command': '/Applications/Borumi.app/Contents/MacOS/borumi',
        'args': ['mcp'], 'cwd': str(path.parent.parent), 'startup_timeout_sec': 10,
    }}}
    if data != expected:
        return [f'Borumi generated config {path} must match the exact app-owned MCP descriptor; policy overrides and additional fields are forbidden']
    return []


def validate_allowed_project_local_config(path: Path) -> list[str]:
    if Path(os.path.abspath(path)) == BORUMI_GENERATED_CONFIG_PATH:
        return _validate_project_descriptor(path, 'Borumi generated config', _borumi_content_errors)
    return _validate_project_descriptor(path, 'allowed LifeOS project config', _lifeos_content_errors)


def _project_config_candidates() -> set[Path]:
    paths = {
        path for root in PROJECT_CONFIG_SEARCH_ROOTS if root.is_dir()
        for path in _iter_codex_config_files(root)
    }
    paths.update(
        path for path in ALLOWED_PROJECT_LOCAL_CONFIG_PATHS
        if path.exists() or any(parent.is_symlink() for parent in (path.parent, path.parent.parent))
    )
    return paths


def validate_no_project_local_configs() -> list[str]:
    """Permit only named project configs with checked content contracts."""
    errors: list[str] = []
    disallowed: list[Path] = []
    for path in sorted(_project_config_candidates()):
        if _is_allowed_project_local_config(path):
            errors.extend(validate_allowed_project_local_config(path))
        else:
            disallowed.append(path)
    if disallowed:
        rendered = ', '.join(str(path) for path in disallowed)
        errors.append(f'project-local .codex/config.toml files are forbidden; use the global ~/.codex/config.toml only: {rendered}')
    return errors
