"""Check sealed deployment inventories before any policy or helper is admitted."""

import hashlib
import json
import os
import pwd
import stat
import sys
from pathlib import Path


def package_source_path(name):
    """Keep runtime files and fixtures used by installed helpers."""
    return not name.startswith('tests/') and (
        not name.startswith('codex/scripts/tests/')
        or name.startswith('codex/scripts/tests/fixtures/')
        or name == 'codex/scripts/tests/runtime_config_fixture.py'
    )


def validate_marker_shape(data):
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'mode', 'home',
            'state_dir', 'files', 'package_digest', 'retained', 'before', 'session_evidence_root'}
            or type(data['schema_version']) is not int
            or data['schema_version'] != 2 or not isinstance(data['files'], list)):
        raise ValueError('Invalid deployment context')


def fingerprint(root, physical, read_regular):
    result = []
    for path in sorted(root.rglob('*')):
        if path == root / 'codex/.deployment.json':
            continue
        physical(path)
        if path.is_dir():
            continue
        data = read_regular(path)
        result.append({'path': path.relative_to(root).as_posix(),
                       'sha256': hashlib.sha256(data).hexdigest(),
                       'mode': stat.S_IMODE(path.stat().st_mode)})
    return result


def directory_modes(root, physical):
    result = []
    for path in sorted(root.rglob('*')):
        physical(path)
        if path.is_dir():
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError('Managed directories must be owned and unshared')
            result.append({'path': str(path.relative_to(root)), 'mode': stat.S_IMODE(info.st_mode)})
    return result


def identity(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def target_home(value, mode, physical):
    home = physical(Path(value))
    account = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    temporary = Path('/tmp').resolve()
    if not home.is_dir() or home.stat().st_uid != os.getuid():
        raise ValueError('An existing owned target home is required')
    if mode == 'rehearsal':
        if home == temporary or not home.is_relative_to(temporary) or home.is_relative_to(account):
            raise ValueError('Rehearsal cannot target an account home')
    elif mode == 'machine':
        if home != account:
            raise ValueError('Machine deployment must name the current OS account home')
    else:
        raise ValueError('Unknown deployment mode')
    return home


def validate_file_evidence(record):
    digest = record.get('sha256')
    if (not isinstance(digest, str) or len(digest) != 64
            or any(char not in '0123456789abcdef' for char in digest)
            or type(record.get('size')) is not int or record['size'] < 0):
        raise ValueError('Invalid managed-file evidence')


def managed_leaf_fields(record):
    metadata = ('mode', 'inode', 'device', 'mtime_ns')
    if any(type(record.get(key)) is not int or record[key] < 0 for key in metadata) or record['mode'] > 0o7777:
        raise ValueError('Invalid managed-target metadata')
    if record['kind'] == 'file':
        validate_file_evidence(record)
        return {*metadata, 'sha256', 'size'}
    if not isinstance(record.get('link'), str) or not record['link'] or '\0' in record['link']:
        raise ValueError('Invalid managed-link evidence')
    return {*metadata, 'link'}


def managed_directory_fields(record):
    if (not isinstance(record.get('files'), list) or not isinstance(record.get('directories'), list)
            or type(record.get('mode')) is not int or not 0 <= record['mode'] <= 0o7777):
        raise ValueError('Invalid managed directory inventory')
    return {'files', 'directories', 'mode'}


def validate_managed_record(name, record):
    if (Path(name).name != name or name in {'.', '..'} or not isinstance(record, dict)
            or record.get('kind') not in {'absent', 'file', 'symlink', 'directory'}):
        raise ValueError('Invalid managed-target record')
    fields = {'kind'}
    if record['kind'] in {'file', 'symlink'}:
        fields.update(managed_leaf_fields(record))
    if record['kind'] == 'directory' and name in {'hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'}:
        fields.update(managed_directory_fields(record))
    if set(record) != fields:
        raise ValueError('Unexpected managed-target fields')


def validate_retained_inventory(retained):
    if not isinstance(retained, dict) or set(retained) != {'automations', 'usage-data', 'browser', 'pets'}:
        raise ValueError('Incomplete retained-state boundary')
    for record in retained.values():
        if record in ({'type': 'absent'}, {'type': 'directory'}, {'type': 'conflict'}):
            continue
        if (not isinstance(record, dict) or set(record) != {'type', 'target'} or record['type'] != 'symlink'
                or not isinstance(record['target'], str) or not record['target'] or '\0' in record['target']):
            raise ValueError('Invalid retained-state record')


def validate_inventory(data, projection):
    names = {row['name'] for row in projection['codex_projection']}
    if not isinstance(data['before'], dict) or set(data['before']) != names:
        raise ValueError('Incomplete managed-target inventory')
    for name, record in data['before'].items():
        validate_managed_record(name, record)
    validate_retained_inventory(data['retained'])


def bind_runtime_package(code_root, physical, read_regular, unique):
    reference = code_root / '.dots-package.json'
    data = json.loads(read_regular(reference), object_pairs_hook=unique)
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'state_dir'}
            or type(data['schema_version']) is not int or data['schema_version'] != 1):
        raise ValueError('Invalid runtime package reference')
    state = physical(Path(data['state_dir']))
    home = physical(Path(os.environ['HOME']))
    if not _private_installation_state(state, home):
        raise ValueError('Runtime package reference leaves its private state boundary')
    root = state / 'payload'
    if read_regular(reference) != read_regular(root / 'codex/.runtime-source.json'):
        raise ValueError('Runtime reference differs from its package')
    return root


def _private_installation_state(state, home):
    return state != home and state.is_relative_to(home) and not state.is_relative_to(home / '.codex')


def read_admitted_marker(root, marker, physical, read_regular, home_for, unique):
    marker_bytes = read_regular(marker, 2 * 1024 * 1024)
    data = json.loads(marker_bytes, object_pairs_hook=unique)
    validate_marker_shape(data)
    if any(os.environ.get(name) for name in ('DOTS_TEST_HOME', 'DOTS_FIXTURE_ROOT', 'DOTS_PROJECTION_FIXTURE')):
        raise ValueError('Deployment context cannot reuse fixture admission flags')
    home = home_for(data['home'], data['mode'])
    state = physical(Path(data['state_dir']))
    if os.environ.get('HOME') != str(home) or not _private_installation_state(state, home) or root != state / 'payload':
        raise ValueError('Deployment source, state and HOME disagree')
    physical(home / '.codex')
    validate_inventory(data, json.loads(read_regular(root / 'codex/projection-map.json')))
    return data, home, state, hashlib.sha256(marker_bytes).hexdigest()


def require_runtime_copy(code_root, root, inventory, modes):
    for name in ('hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'):
        installed, sealed = code_root / name, root / 'codex' / name
        if (inventory(installed) != inventory(sealed)
                or modes(installed) != modes(sealed)
                or stat.S_IMODE(installed.stat().st_mode) != stat.S_IMODE(sealed.stat().st_mode)):
            raise ValueError('Installed runtime resources differ from their package')


_CHECKED_MARKER = None


def require_sealed_package(data, marker_digest, code_root, copied, root, inventory, modes, identity):
    global _CHECKED_MARKER
    # The package seal is cached per process. Retained state remains live.
    if marker_digest == _CHECKED_MARKER:
        return
    files = inventory(root)
    if (files != data['files'] or identity(files) != data['package_digest']
            or any(row['mode'] & 0o222 for row in files)):
        raise ValueError('Deployment package changed or is not sealed read-only')
    if copied:
        require_runtime_copy(code_root, root, inventory, modes)
    _CHECKED_MARKER = marker_digest


def require_session_root(data, require_path):
    session_root = data['session_evidence_root']
    if (not isinstance(session_root, str) or not Path(session_root).is_absolute()
            or '..' in Path(session_root).parts or Path(session_root).name != 'sessions'):
        raise ValueError('Invalid bound session-evidence root')
    require_path(Path(session_root), data=data)


def run(require_environment, context):
    try:
        require_environment()
        if sys.argv[1:] == ['--state-dir']:
            print(context()['state_dir'])
        elif not sys.argv[1:]:
            print('PASS: deployment source and resource context verified; no authority granted')
        else:
            raise ValueError('Unknown context operation')
    except (KeyError, OSError, TypeError, ValueError) as error:
        print('Deployment context refused: ' + str(error), file=sys.stderr)
        raise SystemExit(2) from error
