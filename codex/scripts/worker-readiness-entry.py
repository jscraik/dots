"""Invoke the protected Dots gate in its Linux worker create profile."""

import argparse
import os
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_hook_toolchain import runtime_resolve  # noqa: E402
from deployment_scope import (  # noqa: E402
    repository_identity, repository_receipt, require_environment, require_repository_path,
)


def check_installation(checkout):
    require_environment()
    tools = runtime_resolve()
    os.environ['PATH'] = f'{tools}:/usr/bin:/bin'
    repository_identity(checkout)
    repository_receipt(checkout, None)
    return checkout, tools


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:] == ['--check-installation']:
        try:
            check_installation(Path.cwd())
        except (OSError, ValueError, KeyError) as error:
            parser.error(str(error))
        print('Worker readiness checkout, receipt path and protected tools admitted')
        return
    parser.add_argument('--phase', required=True, choices=('create',))
    parser.add_argument('--repo-root', type=Path, default=Path.cwd())
    parser.add_argument('--scope-file')
    parser.add_argument('--expected-repo')
    parser.add_argument('--expected-base')
    parser.add_argument('--expected-head')
    parser.add_argument('--receipt')
    parser.add_argument('--base', choices=('main',))
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--write-receipt', action='store_true')
    modes.add_argument('--check-receipt', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    try:
        checkout, tools = check_installation(args.repo_root.absolute())
        if args.receipt:
            require_repository_path(checkout, args.receipt, output=True)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    environment = {**os.environ, 'PATH': f'{tools}:/usr/bin:/bin',
                   'GIT_TERMINAL_PROMPT': '0'}
    gate = Path(__file__).resolve().with_name('pr-readiness.py')
    command = [str(tools / 'python3'), '-I', '-S', '-B', str(gate), '--repo-root',
               str(checkout), '--phase', 'create', '--base', 'main', '--json']
    command += ['--write-receipt' if args.write_receipt else '--check-receipt']
    for option in ('scope_file', 'receipt', 'expected_repo', 'expected_base', 'expected_head'):
        value = getattr(args, option)
        if value is not None:
            command.extend(['--' + option.replace('_', '-'), value])
    os.execve(command[0], command, environment)


if __name__ == '__main__':
    main()
