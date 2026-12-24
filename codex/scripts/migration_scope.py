"""Keep the inactive governance port confined to an explicit disposable HOME."""

import os
import pwd
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path


_READINESS_MODE = ContextVar('readiness_mode', default=None)
_ROCKITHUB_CLOSE = object()
_HOSTED_READINESS_PHASES = {'update', 'ready', 'review_inspection', 'review_reconciliation', _ROCKITHUB_CLOSE}


def _rockithub_duplicate(args):
    slug = 'brAInwav-io/RockitHub'
    if args is None or args.expected_repo != slug or not args.replacement_pr:
        return False
    if args.replacement_pr == args.expected_pr or args.receipt is not None:
        return False
    binding = getattr(deployment_module(), 'hosted_readiness_binding', None)
    try:
        root = (args.repo_root or Path.cwd()).expanduser().resolve()
        return binding is not None and binding(root) == slug
    except (OSError, ValueError):
        return False


@contextmanager
def readiness_resources(phase, *, request=None):
    if phase == 'close' and _rockithub_duplicate(request):
        phase = _ROCKITHUB_CLOSE
    token = _READINESS_MODE.set(phase)
    try:
        yield
    finally:
        _READINESS_MODE.reset(token)


_BODY_REPAIR = ContextVar('body_repair', default=False)


@contextmanager
def body_repair_resources(enabled):
    token = _BODY_REPAIR.set(enabled)
    try:
        yield
    finally:
        _BODY_REPAIR.reset(token)


def _readiness_options():
    # Other scoped deployment modules, including worker profiles, keep their
    # existing repository contract unless they implement a machine grant.
    module = deployment_module()
    if _BODY_REPAIR.get() and hasattr(module, 'body_repair_binding'):
        return {'body_repair': True}
    if _READINESS_MODE.get() == 'create' and hasattr(module, 'create_readiness_project'):
        return {'create_readiness': True}
    if _READINESS_MODE.get() in _HOSTED_READINESS_PHASES and hasattr(module, 'hosted_readiness_binding'):
        return {'hosted_readiness': True}
    return {}


def nested_root_allowed(root: Path, value: str, temporary: Path, account: Path) -> bool:
    return (
        root.is_absolute()
        and root != temporary
        and root.is_relative_to(temporary)
        and root == root.resolve()
        and root.is_dir()
        and value == str(root)
        and not root.is_relative_to(account)
        and ".." not in root.parts
    )


def nested_home_allowed(home: Path, root: Path) -> bool:
    return (home.is_absolute() and home.is_dir() and home == home.resolve()
            and ".." not in home.parts and home.is_relative_to(root))


def require_nested_home(root: Path, value: str) -> Path:
    home = Path(os.environ.get("HOME", ""))
    account = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    temporary = Path("/tmp").resolve()
    if not nested_root_allowed(root, value, temporary, account) or not nested_home_allowed(home, root):
        raise RuntimeError("Nested helper HOME must remain inside its explicit disposable fixture root")
    return home


def standalone_home_allowed(path: Path, value: str, temporary: Path, account: Path) -> bool:
    return (
        bool(value) and path.is_absolute() and ".." not in path.parts
        and path.is_dir() and path == path.resolve()
        and path != temporary and path.is_relative_to(temporary)
        and os.environ.get("HOME") == str(path) and not path.is_relative_to(account)
    )


def require_standalone_home(value: str) -> Path:
    path = Path(value)
    temporary = Path("/tmp").resolve()
    account = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    if not standalone_home_allowed(path, value, temporary, account):
        raise RuntimeError("An explicit disposable DOTS_TEST_HOME matching HOME is required")
    return path


RESOURCE_OVERRIDES = (
    "CODEX_CONFIG_SOURCE_ROOT", "CODEX_SOURCE_SCHEMA_PATH",
    "CODEX_UNIFIED_COMPUTER_USE_PLUGIN_ROOT", "CODEX_UNIFIED_COMPUTER_USE_NODE_PATH",
    "CODEX_UNIFIED_COMPUTER_USE_NODE_REPL_PATH", "CODEX_PROJECT_CONFIG_SEARCH_ROOTS",
)


def require_fixture_overrides(resource_root: Path) -> None:
    for name in RESOURCE_OVERRIDES:
        values = os.environ.get(name, "")
        for item in values.split(os.pathsep) if values else ():
            candidate = Path(item)
            if (not candidate.is_absolute() or ".." in candidate.parts
                    or not candidate.resolve().is_relative_to(resource_root)):
                raise RuntimeError("Validation resource override leaves disposable home")


def require_disposable_scope():
    value = os.environ.get("DOTS_TEST_HOME", "")
    fixture_root = os.environ.get("DOTS_FIXTURE_ROOT", "")
    if fixture_root:
        resource_root = Path(fixture_root)
        path = require_nested_home(resource_root, value)
    else:
        path = resource_root = require_standalone_home(value)
    require_fixture_overrides(resource_root)
    return path


def local_path_text(value):
    home = require_policy_scope()
    result = value.replace("@HOME@", str(home))
    module = deployment_module()
    if module is not None:
        if value == '@HOME@/.local/share/codex-storage/sessions':
            return module.context()['session_evidence_root']
        result = result.replace(str(home / 'dev/dots/codex/usage-data'),
                                str(home / '.codex/usage-data'))
        result = result.replace(str(home / 'dev/dots'), str(module.ROOT))
    return result


def require_fixture_path(path):
    home = require_disposable_scope()
    if os.environ.get("DOTS_FIXTURE_ROOT"):
        home = Path(os.environ["DOTS_FIXTURE_ROOT"])
    path = Path(path).absolute()
    if (
        ".." in path.parts
        or not path.is_relative_to(home)
        or not path.resolve().is_relative_to(home)
    ):
        raise ValueError("Path must remain within the disposable home")
    return path


PROVIDER_CREDENTIALS = (
    "GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN", "OPENAI_API_KEY", "OP_SERVICE_ACCOUNT_TOKEN",
)
AUTH_STORE_OVERRIDES = ("GH_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")


def github_cli_store() -> Path:
    configured = os.environ.get("GH_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser()
    if os.environ.get("XDG_CONFIG_HOME"):
        return Path(os.environ["XDG_CONFIG_HOME"]).expanduser() / "gh"
    return Path(os.environ["HOME"]) / ".config" / "gh"


def require_auth_store_tree(store: Path) -> None:
    # Recheck every leaf without reading credentials, including behind in-root aliases.
    pending, seen = [store], set()
    while pending:
        candidate = require_fixture_path(pending.pop()).resolve()
        if candidate.is_dir() and candidate not in seen:
            seen.add(candidate)
            pending.extend(candidate.iterdir())


def require_auth_free_environment():
    """Withhold supported provider credentials and bound authentication stores."""
    require_disposable_scope()
    if any(os.environ.get(name) for name in PROVIDER_CREDENTIALS):
        raise RuntimeError("Real provider credentials are not admitted in fixtures")
    for name in AUTH_STORE_OVERRIDES:
        if os.environ.get(name):
            require_fixture_path(Path(os.environ[name]).expanduser())
    require_auth_store_tree(github_cli_store())


_DEPLOYMENT_MODULE = None


def deployment_module():
    """Load only the packaged sibling; no environment flag selects deployment."""
    import importlib.util
    global _DEPLOYMENT_MODULE
    marker = Path(__file__).resolve().parents[1] / '.deployment.json'
    if not os.path.lexists(marker) and not os.path.lexists(marker.with_name('.dots-package.json')):
        return None
    if _DEPLOYMENT_MODULE is not None:
        return _DEPLOYMENT_MODULE
    spec = importlib.util.spec_from_file_location('dots_deployment_scope',
        Path(__file__).with_name('deployment_scope.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _DEPLOYMENT_MODULE = module
    return module


def require_policy_scope():
    module = deployment_module()
    if module is None:
        return require_disposable_scope()
    return Path(module.context()['home'])


def require_policy_path(path):
    module = deployment_module()
    return require_fixture_path(path) if module is None else module.require_path(path)


def require_policy_output(path):
    module = deployment_module()
    return require_fixture_path(path) if module is None else module.require_path(path, output=True)


def require_policy_repository_path(repository, path, *, output=False):
    module = deployment_module()
    if module is None:
        require_fixture_path(repository)
        return require_fixture_path(path)
    return module.require_repository_path(repository, path, output=output, **_readiness_options())


def policy_repository_read(repository, path):
    module = deployment_module()
    if module is None:
        return require_fixture_path(path).read_bytes()
    return module.repository_read(repository, path, **_readiness_options())


def policy_repository_receipt(repository, fallback):
    module = deployment_module()
    return fallback if module is None else module.repository_receipt(repository, fallback, **_readiness_options())


def policy_repository_identity(repository):
    module = deployment_module()
    identity = None if module is None else module.repository_identity(repository, **_readiness_options())
    if identity is not None and _READINESS_MODE.get() == 'close':
        raise ValueError('Managed close requires a bound RockitHub duplicate and the default receipt.')
    return identity


def require_policy_repository_identity(repository, expected):
    module = deployment_module()
    if module is not None:
        module.require_repository_identity(repository, expected, **_readiness_options())


def write_policy_repository_receipt(repository, path, raw, expected_identity=None):
    module = deployment_module()
    if module is None:
        require_fixture_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return
    module.write_repository_receipt(repository, path, raw, expected_identity, **_readiness_options())


def require_policy_environment():
    module = deployment_module()
    return require_auth_free_environment() if module is None else module.require_environment()


def require_readiness_mode(args):
    module = deployment_module()
    admission = getattr(module, 'require_readiness_mode', None)
    if admission is not None:
        admission(args)


def readiness_repository():
    module = deployment_module()
    binding = getattr(module, 'readiness_repository', None)
    return binding() if binding is not None else None


def create_readiness_repository(root):
    binding = getattr(deployment_module(), 'create_readiness_repository', None)
    return binding(root) if _READINESS_MODE.get() == 'create' and binding is not None else None


def hosted_readiness_repository(root):
    binding = getattr(deployment_module(), 'hosted_readiness_binding', None)
    mode = _READINESS_MODE.get()
    repository = binding(root) if mode in _HOSTED_READINESS_PHASES and binding is not None else None
    if mode is _ROCKITHUB_CLOSE and repository != 'brAInwav-io/RockitHub':
        raise ValueError('RockitHub duplicate close lost its repository binding.')
    return repository


def body_repair_repository(root):
    binding = getattr(deployment_module(), 'body_repair_binding', None)
    return binding(root) if _BODY_REPAIR.get() and binding is not None else None


def policy_source_root(fallback):
    """Resolve read-only policy resources without relying on a directory symlink."""
    deployed = deployment_module()
    if deployed is None:
        return Path(fallback)
    deployed.context()
    return deployed.ROOT / 'codex'


if __name__ == '__main__':
    import sys
    if sys.argv[1:] != ['--source-root']:
        raise SystemExit('Unknown source-root operation')
    require_policy_scope()
    require_policy_environment()
    print(policy_source_root(Path(__file__).resolve().parent.parent))
