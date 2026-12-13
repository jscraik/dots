"""Validate the installer’s Git inventory and bounded batch responses."""

import hashlib
from pathlib import Path


def git_object_id(value):
    return (isinstance(value, str) and len(value) in {40, 64}
            and value == value.lower() and all(character in '0123456789abcdef' for character in value))


def blob_size(row, header, *, metadata=False):
    try:
        object_id, kind, encoded_size = header.decode('ascii').split(' ')
        size = int(encoded_size)
    except (UnicodeDecodeError, ValueError) as error:
        part = 'metadata' if metadata else 'response'
        raise ValueError(f'Reviewed Git object {part} is invalid') from error
    if object_id != row['git_object'] or kind != 'blob' or not 0 <= size <= 16 * 1024 * 1024:
        if metadata:
            raise ValueError('Reviewed Git object changed or exceeds the source limit')
        raise ValueError('Reviewed Git object content changed')
    return size


def read_blob(row, output, offset):
    header_end = output.find(b'\n', offset)
    if header_end < offset:
        raise ValueError('Reviewed Git object response is incomplete')
    size = blob_size(row, output[offset:header_end])
    content_end = header_end + 1 + size
    raw = output[header_end + 1:content_end]
    if (len(raw) != size or output[content_end:content_end + 1] != b'\n'
            or ('sha256' in row and hashlib.sha256(raw).hexdigest() != row['sha256'])):
        raise ValueError('Reviewed Git object content changed')
    return raw, content_end + 1


def batch_contents(rows, output):
    blobs = []
    offset = 0
    for row in rows:
        raw, offset = read_blob(row, output, offset)
        blobs.append(raw)
    if offset != len(output):
        raise ValueError('Reviewed Git object response has trailing data')
    return blobs


def source_blobs(root, rows, git_output):
    # Check the inventory before asking Git to materialise any object contents.
    request = b''.join((row['git_object'] + '\n').encode('ascii') for row in rows)
    details = git_output(root, 'cat-file', '--batch-check', text=False, stdin=request).splitlines()
    if len(details) != len(rows):
        raise ValueError('Reviewed Git object inventory is incomplete')
    for row, detail in zip(rows, details):
        blob_size(row, detail, metadata=True)
    return batch_contents(rows, git_output(root, 'cat-file', '--batch', text=False, stdin=request))


def require_clean_revision(root, revision, git_output):
    top = Path(git_output(root, 'rev-parse', '--show-toplevel').strip()).resolve()
    if top != root:
        raise ValueError('Installation source must be the Git worktree root')
    if not git_object_id(revision):
        raise ValueError('Source revision must be an exact full commit ID')
    commit = git_output(root, 'rev-parse', '--verify', f'{revision}^{{commit}}').strip()
    if commit != revision:
        raise ValueError('Source revision does not resolve to itself as a commit')
    head = git_output(root, 'rev-parse', '--verify', 'HEAD').strip()
    if head != commit:
        raise ValueError('Source revision must equal the checked-out HEAD')
    if git_output(root, 'status', '--porcelain=v1', '-z', '--untracked-files=all', text=False):
        raise ValueError('Source checkout must have no tracked or untracked changes')
    return commit


def tree_entry(record, commit, paths):
    try:
        metadata, encoded = record.split(b'\t', 1)
        mode, kind, object_id = metadata.decode('ascii').split(' ')
        name = encoded.decode('utf-8')
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError('Source tree contains an invalid entry') from error
    if (mode not in {'100644', '100755'} or kind != 'blob' or not git_object_id(object_id)
            or len(object_id) != len(commit)
            or name.startswith('/') or any(part in {'', '.', '..'} for part in name.split('/'))
            or name in paths):
        raise ValueError('Source tree must contain unique regular repository paths')
    paths.add(name)
    return {'path': name, 'git_object': object_id,
           'mode': 0o755 if mode == '100755' else 0o644}


def source_tree(root, revision, git_output):
    commit = require_clean_revision(root, revision, git_output)
    tree = git_output(root, 'rev-parse', '--verify', f'{commit}^{{tree}}').strip()
    if not git_object_id(tree) or len(tree) != len(commit):
        raise ValueError('Source tree did not resolve to a full object ID')
    output = git_output(root, 'ls-tree', '-rz', '--full-tree', tree, text=False)
    paths = set()
    rows = [tree_entry(record, commit, paths) for record in output.split(b'\0') if record]
    rows.sort(key=lambda row: row['path'])
    if 'scripts/install-codex.py' not in paths:
        raise ValueError('Installation source is not in the reviewed public allowlist')
    return tree, rows
