"""Check resource containment, output exclusions and filesystem aliases."""

import os
import stat
import unicodedata
from pathlib import Path


PUBLIC_RUNTIME_DIRECTORIES = ('hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules')
READABLE_RUNTIME_ENTRIES = (
    'config.toml', 'hooks.json', 'AGENTS.md', 'automations', '.dots-package.json',
    'docs.config.toml', 'oss-local.config.toml', 'oss-local-code.config.toml', 'oss-local-fallback.config.toml',
    'oss-security.config.toml', 'oss-cloud.config.toml', 'oss-inspect.config.toml',
)
RETAINED_OUTPUT_EXCLUSIONS = (
    'sessions', 'archived_sessions', 'auth.json', '.env', 'session_index.json',
    'state.db', 'sqlite', 'plugins', 'browser', 'pets', 'automations',
)
WRITABLE_RUNTIME_DIRECTORIES = ('state', 'reports', '.tmp', 'usage-data')


def within(path, root):
    # Aliases are matched separately against resolved roots.
    return path.parts[:len(root.parts)] == root.parts


def within_either(path, resolved, roots):
    return any(within(candidate, root) for candidate in (path, resolved) for root in roots)


def valid_root(root):
    return root.is_absolute() and root != Path('/') and '..' not in root.parts


def native_temp_directory(path, physical, macos_temp_parent):
    resolved = physical(path.resolve())
    info = resolved.stat()
    if (path.is_symlink() or not resolved.is_relative_to(macos_temp_parent)
            or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise ValueError('Unsafe OS user temporary directory')
    return list(dict.fromkeys((path, resolved)))


def trusted_roots(policy):
    for value, settings in policy.get('projects', {}).items():
        root = Path(value)
        if isinstance(settings, dict) and settings.get('trust_level') == 'trusted' and valid_root(root):
            yield root


def valid_native_name(name):
    if type(name) is not str:
        return False
    path = Path(name)
    return path.is_absolute() and path.parent != path and '..' not in path.parts


def validate_native_roots(projects):
    if type(projects) is not list or any(not valid_native_name(name) for name in projects):
        raise ValueError('Invalid native project boundary')
    return frozenset(str(Path(name)) for name in projects)


def checked_exceptions(roots, exceptions):
    if type(exceptions) is not dict or not exceptions.keys() <= roots:
        raise ValueError('Invalid native project exceptions')
    checked = {root: validate_native_roots(children) for root, children in exceptions.items()}
    if any(child == root or not within(Path(child), Path(root))
           for root, children in checked.items() for child in children):
        raise ValueError('Native project exception leaves its parent')
    return checked


def native_exclusions(roots, exceptions, requested, resolved):
    if requested is None or resolved is None:
        return tuple(Path(root) for root in roots)
    return tuple(Path(root) for root in roots if not any(
        within(requested, Path(child)) and within(resolved, Path(child)) for child in exceptions.get(root, ())))


def directory_identity(candidate):
    try:
        info = candidate.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except PermissionError as error:
        # An inaccessible root can still alias an otherwise readable path.
        raise ValueError('Cannot verify native-only project identity') from error
    return info.st_dev, info.st_ino


def fold_component(name):
    return unicodedata.normalize('NFD', name).casefold()


def nearest_root_identity(root):
    missing = []
    while (key := directory_identity(root)) is None:
        missing.append(fold_component(root.name))
        root = root.parent
    return key, missing


def matches_alias(ancestor, resolved, key, missing):
    if directory_identity(ancestor) != key:
        return False
    suffix = resolved.relative_to(ancestor).parts[:len(missing)]
    if [fold_component(part) for part in reversed(suffix)] != missing:
        return False
    # An accessible differently spelled component proves the paths are distinct.
    return not missing or directory_identity(ancestor / suffix[0]) is None


class NativeBoundary:
    """Index fixed roots only. Each request still checks its own ancestors and exceptions."""

    def __init__(self, roots):
        self.pairs = tuple((root, root.resolve()) for root in roots)
        self.aliases = {}
        for root in dict.fromkeys(item for pair in self.pairs for item in pair):
            key, missing = nearest_root_identity(root)
            self.aliases.setdefault(key, []).append(missing)

    def contains(self, path, resolved):
        if any(within(path, root) or within(resolved, physical) for root, physical in self.pairs):
            return True
        if not self.aliases:
            return False
        for ancestor in (resolved, *resolved.parents):
            key = directory_identity(ancestor)
            if any(matches_alias(ancestor, resolved, key, missing) for missing in self.aliases.get(key, ())):
                return True
        return False


def under_native_root(path, resolved, roots):
    return NativeBoundary(roots).contains(path, resolved)


class EventBoundaries:
    """Keep project selection local to one scan or one independent final verification."""

    def __init__(self, native_roots):
        self.native_roots = native_roots
        self.indexes = {}
        self.projects = None
        self.resolutions = {}

    def native(self, path, resolved, data):
        roots = self.native_roots(data, requested=path, resolved=resolved)
        return self.index(roots).contains(path, resolved)

    def helpers(self, policy, data):
        if self.projects is None:
            self.resolutions = {root: root.resolve() for root in trusted_roots(policy)}
            self.projects = tuple(root for root, path in self.resolutions.items()
                                  if not self.native(root, path, data))
        return self.projects

    def verify(self, final):
        # Inputs are not all outputs. Also recheck roots used only during input admission.
        if any(root.resolve() != path for root, path in self.resolutions.items()):
            raise ValueError('Project alias changed during admission')
        for roots, initial in self.indexes.items():
            current = final.index(roots)
            if initial.pairs != current.pairs or initial.aliases != current.aliases:
                raise ValueError('Native project identity changed during admission')

    def index(self, roots):
        if roots not in self.indexes:
            self.indexes[roots] = NativeBoundary(roots)
        return self.indexes[roots]


def policy_roots(home, mode, values):
    for value in values:
        candidate = Path(value)
        if not valid_root(candidate):
            continue
        if mode == 'rehearsal' and not candidate.is_relative_to(home):
            raise ValueError('Rehearsal policy resource leaves its owned home')
        yield candidate


def resource_roots(data, root, policy, native_temp, helper_projects):
    home = Path(data['home'])
    selected = policy.get('default_permissions')
    settings = policy.get('permissions', {}).get(selected, {})
    roots = [root, Path(data['state_dir']), home / 'tmp', home / '.codex/state', home / '.codex/reports',
             home / '.codex/.tmp', home / '.codex/usage-data', home / '.codex/agents', home / '.codex/sessions']
    roots.extend(native_temp())
    roots.extend(policy_roots(home, data['mode'], (*settings.get('workspace_roots', {}), *helper_projects())))
    roots.extend(home / '.codex' / name for name in PUBLIC_RUNTIME_DIRECTORIES)
    return roots


def exact_read_path(path, home):
    exact = {home, home / '.codex', home / '.cache', home / '.config', home / '.local/share'}
    exact.update(home / '.codex' / name for name in READABLE_RUNTIME_ENTRIES)
    return path in exact and '..' not in path.parts


def require_output_boundary(path, resolved, data, package, resolve_root):
    home = Path(data['home'])
    retained = (Path(data['session_evidence_root']),
                *(home / '.codex' / name for name in RETAINED_OUTPUT_EXCLUSIONS))
    if within_either(path, resolved, (*retained, *(resolve_root(item) for item in retained))):
        raise ValueError('Retained local stores are not helper outputs')
    if within_either(path, resolved, (package, Path(data['state_dir']))):
        raise ValueError('Deployed source and installation state are not helper outputs')


def require_local_output(path, resolved, home, runtime_outputs, resolve_root):
    local = (home / '.codex', home / '.local/share/codex-storage', home / '.config')
    if any(within(candidate, resolve_root(root)) for candidate in (path, resolved) for root in local) and not any(
            within(path, root) for root in runtime_outputs):
        raise ValueError('Local session, auth and application stores are not helper outputs')
    if path.exists() and not path.is_dir() and path.stat().st_nlink != 1:
        raise ValueError('Helper output must not share an existing file inode')


def output_roots(path, resolved, home, native_temp, helper_projects, resolve_root):
    runtime_outputs = [home / 'tmp', *native_temp(),
                       *(home / '.codex' / name for name in WRITABLE_RUNTIME_DIRECTORIES)]
    projects = [root for root in helper_projects() if root != home]
    require_local_output(path, resolved, home, runtime_outputs, resolve_root)
    return runtime_outputs + projects


def require_contained_resource(path, resolved, roots, resolve_root):
    if ('..' in path.parts
            or not any(within(path, root) and within(resolved, resolve_root(root)) for root in roots)):
        raise ValueError('Resource leaves the deployment policy scope: ' + path.name)


def aikido_provider(path, home, mode, physical, protected_binary):
    root = home / '.codex/utilities/aikido-mcp'
    local = root / 'bin/aikido-mcp'
    if mode == 'machine':
        if path != local:
            raise ValueError('Aikido binary overrides are not admitted in machine mode')
        return protected_binary()
    if path == local:
        physical(root)
        if not path.resolve().is_relative_to(root):
            raise ValueError('Aikido binary leaves its local installation')
        return path
    return None


def onepassword_provider(path):
    # Accept only the same Homebrew paths or physical targets as the launcher.
    for root in (Path('/opt/homebrew/bin'), Path('/usr/local/bin')):
        for name in ('op', 'op-beta'):
            trusted = root / name
            if path in (trusted, trusted.resolve()):
                return path
    return None


def provider_input(value, role, data, physical, protected_binary, require_path):
    home, path = Path(data['home']), Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Provider inputs need absolute paths without traversal')
    if role == 'aikido-binary':
        selected = aikido_provider(path, home, data['mode'], physical, protected_binary)
        if data['mode'] == 'machine' or selected is not None:
            return selected
        return require_path(path, data=data)
    if role == 'aikido-reference':
        return physical(path) if path == home / '.codex/aikido-mcp.env' else require_path(path, data=data)
    if role == 'onepassword':
        selected = onepassword_provider(path) if data['mode'] == 'machine' else None
        return selected if selected is not None else require_path(path, data=data)
    raise ValueError('Unknown provider-input role')


def require_rehearsal_auth_store(home):
    # Walk only paths inside the disposable home without reading credentials.
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config') / 'gh'
    store = Path(os.environ.get('GH_CONFIG_DIR') or str(config)).expanduser()
    pending, seen = [store], set()
    while pending:
        path = pending.pop()
        if not path.is_absolute() or '..' in path.parts or not path.resolve().is_relative_to(home):
            raise ValueError('Rehearsal authentication store leaves its owned home')
        resolved = path.resolve()
        if resolved.is_dir() and resolved not in seen:
            seen.add(resolved)
            pending.extend(resolved.iterdir())
