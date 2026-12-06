"""Install a reviewed Linux readiness profile for one disposable worker."""

import argparse
import filecmp
import importlib.util
import json
import os
import platform
import pwd
import re
import shutil
import stat
import tempfile
from pathlib import Path


DESTINATION = Path('/opt/dots-pr-create')
SOURCE = Path(__file__).resolve().parent
FILES = {
    'pr-readiness.py': 'pr-readiness.py',
    'migration_scope.py': 'migration_scope.py',
    'deployment_scope.py': 'deployment_scope_shared.py',
    'worker_readiness_scope.py': 'deployment_scope.py',
    'worker-readiness-entry.py': 'worker-readiness-entry.py',
    'worker-readiness-launcher.py': 'worker-readiness-launcher.py',
    'validate-hook-toolchain.py': 'validate_hook_toolchain.py',
}


# The update launcher loads the pinned parser from the protected Python payload.
# The disposable validation wrapper and its fixture admission stay out of this profile.
UPDATE_FILES = (
    'pr_coderabbit_summary.py',
    'pr_review_clearance.py',
    'pr_review_risk.py',
)


def owned_directory(path, uid):
    if path.resolve(strict=True) != path:
        raise ValueError('Installation directories must be physical absolute paths')
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
        raise ValueError('Installation directory ownership or mode is unsafe')


def install(approver_uid, checkout, repository, phase='create'):
    account = pwd.getpwuid(approver_uid)
    home = Path(account.pw_dir)
    owned_directory(home, approver_uid)
    owned_directory(checkout, approver_uid)
    owned_directory(checkout / '.git', approver_uid)
    owned_directory(DESTINATION.parent, 0)
    for directory in (SOURCE, *SOURCE.parents):
        owned_directory(directory, 0)
    files = dict(FILES)
    if phase == 'update':
        files.update({name: name for name in UPDATE_FILES})
    for name in (*files, 'install-hook-toolchain.py'):
        info = (SOURCE / name).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_nlink != 1):
            raise ValueError('Worker profile source must be a reviewed administrator-owned tree')
    spec = importlib.util.spec_from_file_location(
        'worker_toolchain', SOURCE / 'validate-hook-toolchain.py')
    toolchain = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(toolchain)
    toolchain_binding = toolchain.identity()

    binding = {'schema_version': 1, 'uid': approver_uid, 'home': str(home),
               'checkout': str(checkout), 'repository': repository}
    if phase == 'update':
        binding['phase'] = phase
    with tempfile.TemporaryDirectory(dir=DESTINATION.parent) as stage:
        candidate = Path(stage) / DESTINATION.name
        scripts = candidate / 'codex/scripts'
        scripts.mkdir(parents=True)
        for original, target in files.items():
            shutil.copyfile(SOURCE / original, scripts / target)
        (scripts / '.hook-toolchain.json').write_text(
            json.dumps(toolchain_binding, sort_keys=True) + '\n', encoding='utf-8')
        (candidate / 'codex/.deployment.json').write_text(
            json.dumps(binding, sort_keys=True) + '\n', encoding='utf-8')
        for path in (candidate, *candidate.rglob('*')):
            path.chmod(0o755 if path.is_dir() else 0o644)
        if DESTINATION.exists():
            owned_directory(DESTINATION, 0)
            for candidate_path in candidate.rglob('*'):
                installed_path = DESTINATION / candidate_path.relative_to(candidate)
                if candidate_path.is_dir():
                    owned_directory(installed_path, 0)
                else:
                    info = installed_path.lstat()
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                            or not filecmp.cmp(candidate_path, installed_path, shallow=False)):
                        raise ValueError('Existing worker readiness installation differs')
        else:
            candidate.rename(DESTINATION)
    print(DESTINATION / 'codex/scripts/worker-readiness-launcher.py')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker-uid', type=int, required=True)
    parser.add_argument('--checkout', type=Path, required=True)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--phase', choices=('create', 'update'), default='create')
    args = parser.parse_args()
    if (platform.system() != 'Linux' or platform.machine() != 'x86_64'
            or os.getuid() != 0 or args.worker_uid <= 0
            or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', args.repository)):
        parser.error('Requires a Linux x86_64 administrator and a GitHub repository binding')
    try:
        install(args.worker_uid, args.checkout, args.repository, args.phase)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
