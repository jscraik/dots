"""Invoke the protected Dots gate in its installed Linux worker profile."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_hook_toolchain import runtime_resolve  # noqa: E402
from deployment_scope import (  # noqa: E402
    context, repository_identity, repository_receipt, require_environment, require_repository_path,
)


def check_installation(checkout):
    require_environment()
    tools = runtime_resolve()
    os.environ['PATH'] = f'{tools}:/usr/bin:/bin'
    repository_identity(checkout)
    repository_receipt(checkout, None)
    return checkout, tools


def validate_update_request(args, checkout):
    if (not args.scope_file
            or args.expected_repo != context()['repository']
            or not args.expected_pr or args.expected_pr < 1
            or args.expected_base != 'main' or not args.expected_head
            or not all(re.fullmatch(r'[0-9a-f]{40}', value or '')
                       for value in (args.expected_head_sha, args.expected_base_sha))):
        raise ValueError('Worker update readiness requires the repository, PR, head, base and exact scope')
    require_repository_path(checkout, args.scope_file)
    verify_update_refs(args, checkout)


def verify_update_refs(args, checkout):
    checks = (
        ('HEAD', args.expected_head_sha),
        ('refs/remotes/origin/main', args.expected_base_sha),
    )
    for ref, expected in checks:
        result = subprocess.run(['/usr/bin/git', 'rev-parse', '--verify', ref],
                                cwd=checkout, capture_output=True, text=True, timeout=15)
        if result.returncode or result.stdout.strip() != expected:
            raise ValueError('Worker update readiness target differs from the checkout')
    branch = subprocess.run(['/usr/bin/git', 'symbolic-ref', '--short', 'HEAD'],
                            cwd=checkout, capture_output=True, text=True, timeout=15)
    if branch.returncode or branch.stdout.strip() != args.expected_head:
        raise ValueError('Worker update readiness branch differs from the checkout')


def receipt_repo_matches(repo, args):
    return (repo['head_sha'] == args.expected_head_sha
            and repo['remote_head_sha'] == args.expected_head_sha
            and repo['base_sha'] == args.expected_base_sha
            and repo['remote_base_sha'] == args.expected_base_sha
            and repo['branch'] == args.expected_head
            and repo['base_branch'] == args.expected_base)


def verify_update_result(raw, args):
    receipt = json.loads(raw)
    repo = receipt['repo']
    lanes = receipt['lanes']
    scope = lanes['scope']['details']
    if (receipt['status'] != 'pass' or receipt['phase'] != 'update'
            or receipt['schema_version'] != 'pr-readiness/v1'
            or not receipt_repo_matches(repo, args)
            or lanes['pull_request']['details']['number'] != args.expected_pr
            or sorted(scope['changed_paths']) != sorted(scope['declared_paths'])):
        raise ValueError('Worker update receipt differs from the exact requested target or scope')


def update_environment(tools):
    # A dedicated read-only job supplies only its GitHub read credential.
    if not os.environ.get('GH_TOKEN'):
        raise ValueError('Worker update readiness requires a GitHub read credential')
    return {
        'HOME': os.environ['HOME'], 'GH_TOKEN': os.environ['GH_TOKEN'],
        'PATH': f'{tools}:/usr/bin:/bin', 'GIT_TERMINAL_PROMPT': '0',
    }


def update_scope(args):
    scope = ['--scope-file', args.scope_file, '--expected-repo', args.expected_repo,
             '--expected-pr', str(args.expected_pr), '--expected-base', args.expected_base,
             '--expected-head', args.expected_head]
    if args.receipt:
        scope.extend(['--receipt', args.receipt])
    return scope


def checked_update_receipt(command, args, checkout, environment, failure):
    result = subprocess.run(command, cwd=checkout, env=environment,
                            capture_output=True, text=True, timeout=300)
    if result.returncode:
        raise ValueError(failure)
    verify_update_result(result.stdout, args)
    return result.stdout


def run_update(command, args, checkout, tools):
    validate_update_request(args, checkout)
    environment = update_environment(tools)
    scoped = [*command, *update_scope(args)]
    if args.write_receipt:
        checked_update_receipt([*scoped, '--write-receipt'], args, checkout, environment,
                               'Dots update gate did not admit the request')
    stdout = checked_update_receipt([*scoped, '--check-receipt'], args, checkout, environment,
                                    'Dots update receipt did not pass the hosted recheck')
    print(stdout, end='')


def gate_command(tools, checkout, phase, base='main'):
    gate = Path(__file__).resolve().with_name('pr-readiness.py')
    command = [str(tools / 'python3'), '-I', '-S', '-B']
    if phase == 'update':
        # Keep -S and add only the sealed profile and its pinned dependencies.
        loader = ('import runpy,sys; from pathlib import Path; '
                  'packages=Path(sys.argv.pop(1)); script=sys.argv.pop(1); '
                  'sys.path.insert(0,str(Path(script).resolve().parent)); sys.path.append(str(packages)); '
                  'runpy.run_path(script,run_name="__main__")')
        version = f'python{sys.version_info.major}.{sys.version_info.minor}'
        packages = tools.parent / 'python' / 'lib' / version / 'site-packages'
        command.extend(['-c', loader, str(packages)])
    return [*command, str(gate), '--repo-root', str(checkout), '--phase', phase,
            '--base', base, '--json']


def add_target_arguments(parser):
    parser.add_argument('--phase', required=True, choices=('create', 'update'))
    parser.add_argument('--repo-root', type=Path, default=Path.cwd())
    parser.add_argument('--scope-file')
    parser.add_argument('--expected-repo')
    parser.add_argument('--expected-pr', type=int)
    parser.add_argument('--expected-base')
    parser.add_argument('--expected-head')
    parser.add_argument('--expected-head-sha')
    parser.add_argument('--expected-base-sha')
    parser.add_argument('--receipt')


def parse_worker_arguments(parser):
    add_target_arguments(parser)
    parser.add_argument('--base', default='main')
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--write-receipt', action='store_true')
    modes.add_argument('--check-receipt', action='store_true')
    parser.add_argument('--json', action='store_true')
    return parser.parse_args()


def admit_worker_arguments(parser, args):
    try:
        checkout, tools = check_installation(args.repo_root.absolute())
        if args.phase != context().get('phase', 'create'):
            raise ValueError('Worker readiness phase differs from its installation')
        if args.receipt:
            require_repository_path(checkout, args.receipt, output=True)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    return checkout, tools


def run_create(parser, command, args, tools):
    environment = {**os.environ, 'PATH': f'{tools}:/usr/bin:/bin',
                   'GIT_TERMINAL_PROMPT': '0'}
    if any(value is not None for value in (args.expected_pr, args.expected_head_sha, args.expected_base_sha)):
        parser.error('PR number and full commit bindings require the update profile')
    command += ['--write-receipt' if args.write_receipt else '--check-receipt']
    for option in ('scope_file', 'receipt', 'expected_repo', 'expected_base', 'expected_head'):
        value = getattr(args, option)
        if value is not None:
            command.extend(['--' + option.replace('_', '-'), value])
    os.execve(command[0], command, environment)


def check_installation_cli(parser):
    try:
        check_installation(Path.cwd())
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    print('Worker readiness checkout, receipt path and protected tools admitted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:] == ['--check-installation']:
        return check_installation_cli(parser)
    args = parse_worker_arguments(parser)
    checkout, tools = admit_worker_arguments(parser, args)
    if args.phase == 'update' and args.base != 'main':
        parser.error('Worker update readiness accepts only main')
    command = gate_command(tools, checkout, args.phase, args.base)
    if args.phase == 'create':
        return run_create(parser, command, args, tools)
    try:
        run_update(command, args, checkout, tools)
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
