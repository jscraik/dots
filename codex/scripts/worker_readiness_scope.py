"""Repository admission for the administrator-installed Linux readiness helper."""

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode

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
STACK_REPOSITORY = 'brAInwav-io/RockitHub'
STACK_REPOSITORY_ID = 1475610521
STACK_PUBLISHER_ID = 366940928
STACK_PUBLISHER_LOGIN = 'rockithub-draft-publisher[bot]'
STACK_REF = re.compile(r'codex/cloud-[a-f0-9]{32}')
SHA = re.compile(r'[a-f0-9]{40}')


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


def _stack_github(tools, checkout, endpoint, token):
    environment = {'HOME': os.environ['HOME'], 'GH_TOKEN': token, 'PATH': f'{tools}:/usr/bin:/bin'}
    api = f'repos/{STACK_REPOSITORY}/{endpoint}'
    result = subprocess.run([str(tools / 'gh'), 'api', '--hostname', 'github.com', api], cwd=checkout,
                            env=environment, capture_output=True, text=True, timeout=20, check=False)
    if result.returncode:
        raise ValueError('Worker readiness could not verify the hosted parent PR')
    return json.loads(result.stdout)


def _read_stack_parent(tools, checkout, base, token):
    query = urlencode({'state': 'open', 'head': f'brAInwav-io:{base}', 'per_page': 2})
    parents = _stack_github(tools, checkout, f'pulls?{query}', token)
    if not isinstance(parents, list) or len(parents) != 1:
        raise ValueError('Worker readiness requires exactly one open hosted parent PR')
    return parents[0]


def _verify_parent_identity(parent, base, head):
    user, source, target = parent['user'], parent['head'], parent['base']
    if parent['state'] != 'open' or (source['ref'], source['sha']) != (base, head):
        raise ValueError('Worker readiness parent head differs from the bound base')
    if (source['repo']['id'], target['repo']['id']) != (STACK_REPOSITORY_ID, STACK_REPOSITORY_ID):
        raise ValueError('Worker readiness parent must be in the same RockitHub repository')
    if (user['id'], user['login'], user['type']) != (STACK_PUBLISHER_ID, STACK_PUBLISHER_LOGIN, 'Bot'):
        raise ValueError('Worker readiness parent must be authored by the RockitHub publisher')


def _verify_parent_signature(tools, checkout, head, token):
    commit = _stack_github(tools, checkout, f'commits/{head}', token)
    verification = commit['commit']['verification']
    if commit['sha'] != head or verification['verified'] is not True or verification['reason'] != 'valid':
        raise ValueError('Worker readiness requires the parent signature verified by GitHub')


def _stack_base_sha(checkout, base):
    result = subprocess.run(['/usr/bin/git', 'rev-parse', '--verify', f'refs/remotes/origin/{base}'],
                            cwd=checkout, capture_output=True, text=True, timeout=15, check=False)
    sha = result.stdout.strip()
    if result.returncode or not SHA.fullmatch(sha):
        raise ValueError('Worker readiness requires the exact local parent ref')
    return sha


def _require_stack_base(args, binding, tools):
    if args.base == 'main':
        return
    allowed = args.phase == 'create' and binding['repository'] == STACK_REPOSITORY
    if not allowed or not isinstance(args.base, str) or not STACK_REF.fullmatch(args.base):
        raise ValueError('Worker readiness admits only verified RockitHub stack bases')
    if not args.scope_file or (args.check_receipt and args.expected_base != args.base):
        raise ValueError('Worker stacked receipt requires an exact base and scope')
    require_environment()
    checkout = args.repo_root or Path.cwd()
    repository_identity(checkout)
    token = os.environ.get('GH_TOKEN')
    if not token:
        raise ValueError('Worker readiness needs authenticated parent PR readback')
    _verify_stack_base(checkout, args.base, tools, token)


def _verify_stack_base(checkout, base, tools, token):
    try:
        head = _stack_base_sha(checkout, base)
        parent = _read_stack_parent(tools, checkout, base, token)
        _verify_parent_identity(parent, base, head)
        _verify_parent_signature(tools, checkout, head, token)
    except (KeyError, TypeError, subprocess.TimeoutExpired) as error:
        raise ValueError('Worker readiness parent evidence is incomplete') from error


def require_bound_phase(args, binding):
    if (args.phase != binding.get('phase', 'create')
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

    binding = context()
    require_bound_phase(args, binding)
    tools = runtime_resolve()
    require_protected_interpreter(tools)
    _require_stack_base(args, binding, tools)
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
