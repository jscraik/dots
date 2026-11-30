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


def check_installation():
    checkout = Path.cwd()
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
            check_installation()
        except (OSError, ValueError, KeyError) as error:
            parser.error(str(error))
        print('Worker readiness checkout, receipt path and protected tools admitted')
        return
    parser.add_argument('--phase', required=True, choices=('create',))
    parser.add_argument('--scope-file', required=True)
    parser.add_argument('--receipt')
    parser.add_argument('--base', choices=('main',))
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--write-receipt', action='store_true')
    modes.add_argument('--check-receipt', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    try:
        checkout, tools = check_installation()
        if args.receipt:
            require_repository_path(checkout, args.receipt, output=True)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    environment = {**os.environ, 'PATH': f'{tools}:/usr/bin:/bin',
                   'GIT_TERMINAL_PROMPT': '0'}
    gate = Path(__file__).resolve().with_name('pr-readiness.py')
    command = [str(tools / 'python3'), '-I', '-S', '-B', str(gate), '--repo-root',
               str(checkout), '--phase', 'create', '--base', 'main',
               '--scope-file', args.scope_file, '--json']
    command += ['--write-receipt' if args.write_receipt else '--check-receipt']
    if args.receipt is not None:
        command += ['--receipt', args.receipt]
    os.execve(command[0], command, environment)


if __name__ == '__main__':
    main()
