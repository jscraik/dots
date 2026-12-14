"""Resolve only the administrator-published, root-protected hook toolchain."""

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path


PREFIX = Path("/opt/dots-hook-tools")


def protected(path):
    info = os.lstat(path)
    if info.st_uid != 0 or (not stat.S_ISLNK(info.st_mode) and info.st_mode & 0o022):
        raise ValueError("Hook toolchain has writable or non-root resources")
    return info


def resolve():
    root = selected_root()
    binary_dir = protected_version(root.name)
    if selected_root() != root:
        raise ValueError('Protected toolchain selection changed during validation')
    return binary_dir


def selected_root():
    for parent in (PREFIX, *PREFIX.parents):
        if not stat.S_ISDIR(protected(parent).st_mode):
            raise ValueError("Hook toolchain prefix must be a physical directory")
    current = PREFIX / "current"
    if not stat.S_ISLNK(protected(current).st_mode):
        raise ValueError("Hook toolchain selection must be an admin-owned link")
    root = current.resolve(strict=True)
    if root.parent != PREFIX:
        raise ValueError("Hook toolchain selection is not a versioned payload")
    return root


def protected_version(digest):
    if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('Invalid protected toolchain version')
    root = PREFIX / digest
    for parent in (root, *root.parents):
        if not stat.S_ISDIR(protected(parent).st_mode):
            raise ValueError('Toolchain version must be a physical protected directory')
    verify_contents(root)
    for name in ("python3", "jq", "gh"):
        executable = root / "bin" / name
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError("Hook toolchain executable is missing: " + name)
    return root / "bin"


def directory_names(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        return os.listdir(fd)
    finally:
        os.close(fd)


def verify_contents(root):
    """Enumerate once per directory, using the protected lstat for descent."""
    pending = [root]
    while pending:
        directory = pending.pop()
        # Only directories and links need Path operations during this walk.
        prefix = os.fspath(directory) + os.sep
        for name in directory_names(directory):
            path = prefix + name
            info = protected(path)
            if stat.S_ISDIR(info.st_mode):
                pending.append(Path(path))
            else:
                verify_leaf(root, path, info)


def verify_leaf(root, path, info):
    if stat.S_ISLNK(info.st_mode):
        if not Path(path).resolve(strict=True).is_relative_to(root):
            raise ValueError("Hook toolchain link leaves its protected payload")
    elif not stat.S_ISREG(info.st_mode):
        raise ValueError("Hook toolchain contains a special file")
    elif info.st_nlink != 1:
        raise ValueError("Hook toolchain contains a shared file")


def inventory_tools():
    spec = importlib.util.spec_from_file_location(
        'hook_toolchain_inventory', Path(__file__).with_name('install-hook-toolchain.py'))
    inventory_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inventory_module)
    return inventory_module


def identity():
    """Reuse the administrator installer's inventory format to bind contents."""
    binary_dir = resolve()
    root = binary_dir.parent
    inventory_module = inventory_tools()
    digest = inventory_module.digest(inventory_module.inventory(root))
    if digest != root.name or resolve() != binary_dir:
        raise ValueError('Protected toolchain contents or selection changed')
    return {'schema_version': 1, 'bin_dir': str(binary_dir), 'payload_sha256': digest}


def aikido_only_inventory(before, after):
    """A provider transition can add its own files and preserve every existing entry."""
    added = after.keys() - before.keys()
    provider_files = {'bin/aikido-mcp', 'providers/aikido-mcp.json'}
    if (not provider_files <= added or any(after.get(path) != item for path, item in before.items())
            or any(path not in provider_files | {'lib', 'providers', 'lib/aikido-mcp'}
                   and not path.startswith('lib/aikido-mcp/') for path in added)):
        raise ValueError('Aikido transition changes unrelated protected toolchain files')


def aikido_transition(previous, candidate):
    old, new = (protected_version(pin).parent for pin in (previous, candidate))
    if selected_root() != new:
        raise ValueError('Reviewed Aikido toolchain is not selected')
    inventory_module = inventory_tools()
    before, after = (inventory_module.inventory(root) for root in (old, new))
    if inventory_module.digest(before) != previous or inventory_module.digest(after) != candidate:
        raise ValueError('Reviewed Aikido toolchain contents changed')
    aikido_only_inventory(before, after)
    if inventory_module.aikido_provider(new) is None or selected_root() != new:
        raise ValueError('Reviewed Aikido provider or selection changed')


def aikido_rollback(previous, candidate):
    selected = selected_root()
    old = protected_version(previous).parent
    if selected not in {old, PREFIX / candidate}:
        raise ValueError('Aikido restoration requires a reviewed toolchain selection')
    tools = inventory_tools()
    if tools.digest(tools.inventory(old)) != previous or selected_root() != selected:
        raise ValueError('Aikido restoration toolchain changed')


def runtime_aikido():
    """Resolve Aikido only after binding its exact protected payload contents."""
    binary_dir = runtime_resolve()
    selected = identity()
    if (selected['bin_dir'] != str(binary_dir)
            or selected['payload_sha256'] != binary_dir.parent.name):
        raise ValueError('Protected Aikido selection changed during validation')
    executable = inventory_tools().aikido_provider(binary_dir.parent)
    if executable is None:
        raise ValueError('Protected Aikido provider is not installed')
    if runtime_resolve() != binary_dir:
        raise ValueError('Protected Aikido selection changed before execution')
    return executable


def runtime_resolve():
    """Keep installed hooks on their sealed selection before child execution."""
    binary_dir = resolve()
    scripts = Path(__file__).resolve().parent
    binding = scripts / '.hook-toolchain.json'
    if not os.path.lexists(binding):
        if any(os.path.lexists(scripts.parent / name)
               for name in ('.deployment.json', '.dots-package.json')):
            raise ValueError('Packaged hook toolchain binding is missing')
        return binary_dir
    check_binding(binding, binary_dir)
    return binary_dir


def check_binding(binding, binary_dir):
    info = binding.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4096:
        raise ValueError('Packaged hook toolchain binding is not a bounded regular file')
    expected = {'schema_version': 1, 'bin_dir': str(binary_dir),
                'payload_sha256': binary_dir.parent.name}
    actual = json.loads(binding.read_text(), object_pairs_hook=unique_binding_keys)
    if not isinstance(actual, dict) or actual != expected or type(actual.get('schema_version')) is not int:
        raise ValueError('Selected toolchain differs from the sealed hook binding')


def unique_binding_keys(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate hook toolchain binding key')
        value[key] = item
    return value


def run_cli(args):
    if args == ['--identity']:
        print(json.dumps(identity(), sort_keys=True), flush=True)
    elif args == ['--aikido-mcp']:
        print(runtime_aikido())
    elif len(args) == 3 and args[0] == '--aikido-transition':
        aikido_transition(*args[1:])
    elif len(args) == 3 and args[0] == '--aikido-rollback':
        aikido_rollback(*args[1:])
    elif not args:
        print(runtime_resolve())
    else:
        raise ValueError('Unknown toolchain validation operation')


def main():
    try:
        run_cli(sys.argv[1:])
    except (OSError, ValueError) as error:
        raise SystemExit("Protected hook toolchain unavailable: " + str(error))


if __name__ == "__main__":
    main()
