"""Repository admission for the administrator-installed Linux readiness helper."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deployment_scope_shared import (  # noqa: E402
    _event_directory_identity,
    _write_contained_receipt,
    physical,
    read_regular,
)


ROOT = Path(__file__).resolve().parents[2]
MARKER = ROOT / 'codex/.deployment.json'
RECEIPT = Path('.tmp/pr-readiness.v1.json')


def context():
    for entry in (MARKER, *MARKER.parents):
        info = entry.lstat()
        expected = stat.S_ISREG if entry == MARKER else stat.S_ISDIR
        if info.st_uid != 0 or info.st_mode & 0o022 or not expected(info.st_mode):
            raise ValueError('Worker readiness package must be administrator-owned')
    binding = json.loads(MARKER.read_bytes())
    if (binding['schema_version'] != 1 or binding['uid'] != os.getuid()
            or binding['home'] != os.environ.get('HOME')):
        raise ValueError('Worker readiness account differs from its installation')
    return binding


def readiness_repository():
    return context()['repository']


def require_environment():
    context()
    forbidden = ('GH_HOST', 'GH_REPO', 'GH_CONFIG_DIR', 'XDG_CONFIG_HOME',
                 'DOTS_TEST_HOME', 'DOTS_FIXTURE_ROOT', 'DOTS_PROJECTION_FIXTURE')
    if any(os.environ.get(key) for key in forbidden):
        raise ValueError('Worker readiness does not admit provider or fixture overrides')
    if any(key.startswith('GIT_') and key != 'GIT_TERMINAL_PROMPT' for key in os.environ):
        raise ValueError('Worker readiness does not admit Git environment overrides')


def require_bound_phase(args, binding):
    if (args.phase != binding.get('phase', 'create') or args.base != 'main'
            or args.write_receipt == args.check_receipt or args.review_waiver_file
            or args.export_review_clearance or args.apply_lifecycle
            or args.lifecycle_head or args.replacement_pr or args.expected_thread_id):
        raise ValueError('Worker readiness requires the installed receipt phase')
    if args.phase == 'create' and args.write_receipt and (
            not args.scope_file or args.expected_repo or args.expected_base or args.expected_head):
        raise ValueError('Worker receipt creation requires only the declared scope')
    if args.phase == 'create' and args.expected_pr:
        raise ValueError('Worker create readiness does not accept a PR number')
    if args.phase == 'update' and (
            args.expected_repo != binding['repository'] or not args.expected_pr or args.expected_pr < 1
            or args.expected_base != 'main' or not args.expected_head or not args.scope_file):
        raise ValueError('Worker update readiness requires the complete bound target')


def require_protected_interpreter(tools):
    if (Path(sys.executable).resolve() != (tools / 'python3').resolve()
            or not sys.flags.isolated or not sys.flags.no_site
            or os.environ.get('PATH') != f'{tools}:/usr/bin:/bin'):
        raise ValueError('Worker readiness requires its protected interpreter and tools')


def require_readiness_mode(args):
    from validate_hook_toolchain import runtime_resolve

    require_bound_phase(args, context())
    require_protected_interpreter(runtime_resolve())
    if args.receipt is not None:
        require_repository_path(args.repo_root or Path.cwd(), args.receipt, output=True)


def require_repository_path(repository, value, *, output=False):
    root = physical(Path(repository).absolute())
    path = physical(Path(value).absolute())
    binding = context()
    if str(root) != binding['checkout'] or not path.is_relative_to(root):
        raise ValueError('Worker readiness path is outside its bound checkout')
    relative = path.relative_to(root)
    if '.git' in relative.parts or (output and relative != RECEIPT):
        raise ValueError('Worker readiness path is outside its receipt scope')
    require_owned_repository_path(path)
    return path


def require_owned_repository_path(path):
    parent = path if path.is_dir() else path.parent
    info = parent.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('Worker readiness path must have an owned directory')
    if path.exists() and not path.is_dir():
        leaf = path.lstat()
        if (not stat.S_ISREG(leaf.st_mode) or leaf.st_nlink != 1
                or leaf.st_uid != os.getuid() or leaf.st_mode & 0o022):
            raise ValueError('Worker readiness path must be an owned unshared file')


def require_path(value, *, output=False):
    return require_repository_path(context()['checkout'], value, output=output)


def repository_origin(root):
    try:
        origin = subprocess.run(
            ['git', 'remote', 'get-url', 'origin'], cwd=root, capture_output=True,
            text=True, check=False, timeout=15,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError('Worker readiness could not read its GitHub origin') from error
    if origin.returncode:
        raise ValueError('Worker readiness requires a GitHub origin')
    return origin.stdout.strip().removesuffix('.git')


def repository_identity(repository):
    root = require_repository_path(repository, repository)
    git_dir = physical(root / '.git')
    origin = repository_origin(root)
    slug = context()['repository']
    if origin not in {f'https://github.com/{slug}', f'git@github.com:{slug}',
                      f'ssh://git@github.com/{slug}'}:
        raise ValueError('Worker readiness origin differs from its installation')
    return (_event_directory_identity(root), _event_directory_identity(git_dir), origin)


def require_repository_identity(repository, expected):
    if repository_identity(repository) != expected:
        raise ValueError('Worker readiness checkout identity changed')


def repository_read(repository, value):
    path = require_repository_path(repository, value)
    raw = read_regular(path)
    require_repository_path(repository, value)
    return raw


def repository_receipt(repository, fallback):
    root = require_repository_path(repository, repository)
    destination = root / RECEIPT
    try:
        ignored = subprocess.run(['git', 'check-ignore', '--quiet', str(destination)],
                                 cwd=root, check=False, timeout=15)
    except subprocess.TimeoutExpired as error:
        raise ValueError('Worker readiness could not verify its Git ignore rule') from error
    if ignored.returncode:
        raise ValueError('Worker readiness receipt requires an existing Git ignore rule')
    return require_repository_path(root, destination, output=True)


def write_repository_receipt(repository, value, raw, expected_identity=None):
    path = require_repository_path(repository, value, output=True)

    def recheck():
        require_repository_path(repository, value, output=True)
        require_repository_identity(repository, expected_identity)

    _write_contained_receipt(path, raw, recheck)
