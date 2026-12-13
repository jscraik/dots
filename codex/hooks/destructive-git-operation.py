import re
import os
import runpy
import shlex
import signal
import subprocess
import sys
from pathlib import Path

_INSPECTION = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/git_shell_inspection.py'))
_OPTIONS = _INSPECTION["OPTIONS"]
wrapper_command_index = _OPTIONS["wrapper_command_index"]
unsafe_git_environment = _OPTIONS["unsafe_git_environment"]
SHELL_SEPARATORS = _OPTIONS["SHELL_SEPARATORS"]
COMMAND_PREDECESSORS = SHELL_SEPARATORS
prepare_literals = _INSPECTION["prepare_literals"]
inspect_shell = _INSPECTION["inspect_shell"]


def command_executable_positions(tokens):
    positions, start = {}, 0
    for limit in range(len(tokens) + 1):
        if limit == len(tokens) or tokens[limit] in SHELL_SEPARATORS:
            positions[start] = wrapper_command_index(tokens, start, limit)
            start = limit + 1
    return positions


def is_git_command(tokens, index, start, positions):
    if tokens[index].rsplit("/", 1)[-1].lower() != "git":
        return False
    return positions[start] == index


def has_dynamic_git_config_environment(tokens, index, start):
    for token in tokens[start:index]:
        if unsafe_git_environment(token):
            return True
    return False


def checkout_force_option(token):
    if not token.startswith("-") or token.startswith("--"):
        return False
    for option in token[1:]:
        if option in {"b", "B"}:
            return False
        if option in "f23p":
            return True
    return False


def checkout_branch_option_needs_value(token):
    if not token.startswith('-') or token.startswith('--'):
        return False
    for index, option in enumerate(token[1:], 1):
        if option in 'bB':
            return index == len(token) - 1
        if option not in 'qdtl':
            return False
    return False


def unsafe_config_override(value, require_value=False):
    if require_value and "=" not in value:
        return True
    key = value.split("=", 1)[0].lower()
    return (not key or key.startswith(("alias.", "include.", "includeif.", "credential.", "filter.", "pager."))
            or key in {"core.pager", "core.editor", "core.sshcommand", "core.fsmonitor", "core.hookspath", "sequence.editor", "diff.external", "core.askpass", "core.gitproxy", "gpg.program", "gpg.ssh.program"}
            or key.startswith("diff.") and key.endswith((".command", ".textconv"))
            or key.startswith("merge.") and key.endswith(".driver"))


_VALUE_OPTIONS = {
    "-C", "-c", "--config-env", "--git-dir", "--namespace",
    "--super-prefix", "--work-tree",
}
_FLAGS = {
    "-P", "-p", "--bare", "--glob-pathspecs", "--icase-pathspecs",
    "--literal-pathspecs", "--no-lazy-fetch", "--no-literal-pathspecs",
    "--no-optional-locks", "--no-pager", "--no-replace-objects",
    "--noglob-pathspecs", "--paginate",
}
_TERMINAL = {
    "-h", "-v", "--exec-path", "--help", "--html-path",
    "--info-path", "--man-path", "--version",
}


def _value_width(tokens, index):
    token = tokens[index]
    if index + 1 >= len(tokens) or tokens[index + 1] in SHELL_SEPARATORS:
        return -1
    if any(char in tokens[index + 1] for char in '$`*?[{~'):
        return -1
    if token in {"-c", "--config-env"} and unsafe_config_override(tokens[index + 1], token == "--config-env"):
        return -1
    return 2


def _option_width(tokens, index):
    token = tokens[index]
    if token in _VALUE_OPTIONS:
        return _value_width(tokens, index)
    if token in _FLAGS:
        return 1
    if token.startswith(("-C", "--attr-source=", "--exec-path=", "--git-dir=", "--namespace=",
                         "--super-prefix=", "--work-tree=", "-c", "--config-env=")):
        return _attached_width(token)
    return 0


def _attached_width(token):
    if any(char in token for char in '$`*?[{~'):
        return -1
    if token.startswith("-c") and unsafe_config_override(token[2:]):
        return -1
    if token.startswith("--config-env=") and unsafe_config_override(token.split("=", 1)[1], True):
        return -1
    return 1


def git_subcommand(tokens, index):
    index += 1
    while index < len(tokens) and tokens[index] not in SHELL_SEPARATORS:
        token = tokens[index]
        if token in _TERMINAL or token.startswith("--list-cmds="):
            return "terminal", None
        width = _option_width(tokens, index)
        if width > 0:
            index += width
            continue
        if width < 0 or token.startswith("-") or "$" in token or "`" in token:
            return "unsupported", None
        return "command", (token, index)
    return "none", None


def inspection_timeout(_signum, _frame):
    raise ValueError("Shell inspection time budget exceeded")


def _same_directory(tokens, git_index, positions):
    # Never guess a ref in a different directory after shell state changes.
    start = 0
    for index, token in enumerate(tokens[:git_index]):
        if token in SHELL_SEPARATORS:
            start = index + 1
        elif token in {'cd', 'chdir', 'pushd', 'popd'} and positions[start] == index:
            return False
    return True


def _presentation_option(token):
    return (token.startswith('--config-env=') and token.split('=', 2)[1].lower() == 'color.ui'
            or token.startswith('-c') and token[2:].split('=', 1)[0].lower() == 'color.ui')


def _ref_arguments(tokens, git_index, subcommand_index):
    arguments, index = [], git_index + 1
    while index < subcommand_index:
        token = tokens[index]
        if token.startswith('--exec-path='):
            return None
        if token in {'-c', '--config-env'}:
            if tokens[index + 1].split('=', 1)[0].lower() != 'color.ui':
                arguments.extend(tokens[index:index + 2])
            index += 2
            continue
        if not _presentation_option(token):
            arguments.append(token)
        index += 1
    return arguments


def _git_prefix(arguments, environment):
    capability = subprocess.run(['/usr/bin/git', '--no-lazy-fetch', '--version'],
        env=environment, capture_output=True, text=True, cwd='/', timeout=1, check=False)
    no_lazy_fetch = ['--no-lazy-fetch'] if capability.returncode == 0 else []
    if not no_lazy_fetch and not (capability.returncode in {128, 129}
            and capability.stderr.startswith('unknown option: --no-lazy-fetch')):
        return None
    prefix = ['/usr/bin/git', '--no-pager', *no_lazy_fetch, '-c', 'core.fsmonitor=false', *arguments]
    if not no_lazy_fetch and not _ordinary_repository(prefix, environment):
        return None
    return prefix


def _ordinary_repository(prefix, environment):
    # Older Git has no lazy-fetch suppression option. Only prove refs
    # in ordinary repositories; deny all transport protocols as well.
    config = subprocess.run([*prefix, 'config', '--get-regexp',
        r'^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$'],
        env=environment, capture_output=True, text=True, cwd=command_cwd, timeout=1, check=False)
    return config.returncode == 1 and not config.stdout


def _verify_ref(arguments, operand):
    environment = {'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()),
                   'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                   'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_LAZY_FETCH': '1',
                   'GIT_ALLOW_PROTOCOL': ''}
    try:
        prefix = _git_prefix(arguments, environment)
        if prefix is None:
            return False
        result = subprocess.run([*prefix, 'rev-parse', '--verify', '--end-of-options',
            operand + '^{commit}'], env=environment, capture_output=True, text=True,
            cwd=command_cwd, timeout=1, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(re.fullmatch(r'[0-9a-f]{40,64}\n?', result.stdout))


def known_checkout_ref(tokens, git_index, subcommand_index, operand, positions):
    if not _same_directory(tokens, git_index, positions):
        return False
    # Presentation configuration cannot affect ref identity. In particular,
    # config-env values are unavailable in this deliberately restricted env.
    arguments = _ref_arguments(tokens, git_index, subcommand_index)
    return arguments is not None and _verify_ref(arguments, operand)


signal.signal(signal.SIGALRM, inspection_timeout)
signal.alarm(3)

def inert_shell_form(command):
    return bool(re.fullmatch(r'mkdir -p /[A-Za-z0-9_./-]+/\{[A-Za-z0-9_-]+(?:,[A-Za-z0-9_-]+)+\}', command)
                or re.fullmatch(r'printf %s \$\(\([0-9 +*/%()-]+\)\)', command)
                or re.fullmatch(r'cat <\(printf [A-Za-z0-9_./ -]+\)', command))

if len(sys.argv) > 1 and sys.argv[1] == '--prepare-literals':
    try:
        if len(sys.argv[2]) > 1048576:
            raise ValueError('Shell transport input exceeds inspection budget')
        if inert_shell_form(sys.argv[2]):
            # Keep path-bearing forms visible to the independent auth scanner.
            print('mkdir -p ' + shlex.quote(sys.argv[2][9:])
                  if sys.argv[2].startswith('mkdir -p ') else 'true')
        else:
            print(prepare_literals(sys.argv[2]))
    except (ValueError, IndexError):
        raise SystemExit(2)
    raise SystemExit(0)

try:
    command = sys.argv[1]
    command_cwd = sys.argv[2] if len(sys.argv) > 2 else os.getcwd()
    if not Path(command_cwd).is_absolute():
        raise ValueError('Requested working directory must be absolute')
    if len(command) > 1048576:
        raise ValueError("Shell transport input exceeds inspection budget")
    if len(prepare_literals(command)) > 65536:
        raise ValueError("Shell input exceeds inspection budget")
    command_tokens = inspect_shell(command)
except (ValueError, IndexError):
    # Admit only complete, inert forms; never infer safety from an absent keyword.
    print("safe" if inert_shell_form(command) else "unsupported")
    raise SystemExit(0)

positions = command_executable_positions(command_tokens)
segment_start = 0
for git_index in range(len(command_tokens)):
    if command_tokens[git_index] in COMMAND_PREDECESSORS:
        segment_start = git_index + 1
        continue
    if command_tokens[git_index].rsplit('/', 1)[-1].lower() == 'rm' and positions[segment_start] == git_index:
        arguments = []
        for token in command_tokens[git_index + 1:]:
            if token in SHELL_SEPARATORS:
                break
            arguments.append(token)
        recursive = any(token in {'--recursive'} or token.startswith('-') and not token.startswith('--')
                        and any(char in token[1:] for char in 'rR') for token in arguments)
        force = any(token == '--force' or token.startswith('-') and not token.startswith('--')
                    and 'f' in token[1:] for token in arguments)
        if recursive and force:
            for target in (value for value in arguments if not value.startswith('-')):
                if any(char in target for char in '$`*?[{'):
                    print('unsupported')
                    raise SystemExit(0)
                try:
                    resolved = Path(target).expanduser()
                    if not resolved.is_absolute():
                        resolved = Path(command_cwd) / resolved
                    resolved = resolved.resolve()
                    home = Path.home().resolve()
                except (OSError, RuntimeError, ValueError):
                    print('unsupported')
                    raise SystemExit(0)
                if resolved == Path('/') or resolved == home or resolved in home.parents:
                    print('broad-delete')
                    raise SystemExit(0)
                # A preflight pathname cannot bind the later raw deletion inode.
                print('unsupported')
                raise SystemExit(0)
    if not is_git_command(command_tokens, git_index, segment_start, positions):
        continue
    if has_dynamic_git_config_environment(command_tokens, git_index, segment_start):
        print("unsupported")
        raise SystemExit(0)
    status, parsed = git_subcommand(command_tokens, git_index)
    if status == "unsupported":
        print("unsupported")
        raise SystemExit(0)
    if status != "command":
        continue
    subcommand, subcommand_index = parsed
    if subcommand == "config":
        arguments = []
        for token in command_tokens[subcommand_index + 1:]:
            if token in SHELL_SEPARATORS:
                break
            arguments.append(token)
        if not any(token in {"--get", "--get-all", "--get-regexp", "--list", "-l"} for token in arguments):
            if any(not token.startswith("-") and unsafe_config_override(token) for token in arguments):
                print("unsupported")
                raise SystemExit(0)
    options = True
    checkout_value = False
    checkout_operands = 0
    for token in command_tokens[subcommand_index + 1:]:
        if token in SHELL_SEPARATORS:
            break
        if token == "--":
            if subcommand == "checkout":
                print("checkout-paths")
                raise SystemExit(0)
            options = False
            continue
        if not options:
            continue
        if checkout_value:
            checkout_value = False
            continue
        if subcommand == 'checkout' and (token == '--orphan' or checkout_branch_option_needs_value(token)):
            checkout_value = True
            continue
        if subcommand == "checkout" and token in {".", ".."}:
            print("checkout-paths")
            raise SystemExit(0)
        if subcommand in {"checkout", "reset"} and (
            "$" in token or "`" in token or any(marker in token for marker in "*?[")
        ):
            print("unsupported")
            raise SystemExit(0)
        if subcommand == "reset" and token in {"--h", "--ha", "--har", "--hard"}:
            print("reset-hard")
            raise SystemExit(0)
        if subcommand == "checkout" and (
            token == "-f"
            or checkout_force_option(token)
            or token in {"--f", "--fo", "--for", "--forc", "--force"}
            or token == "--pathspec-from-file"
            or token.startswith("--pathspec-from-file=")
            or token.startswith('--') and len(token) > 2
            and any(option.startswith(token) for option in ('--ours', '--theirs', '--patch'))
        ):
            print("checkout-destructive")
            raise SystemExit(0)
        if subcommand == 'checkout' and token.startswith('-'):
            ordinary = token in {'--quiet', '--detach', '--progress', '--no-progress', '--guess',
                                 '--no-guess', '--track', '--no-track', '--no-overlay'}
            if token.startswith('--track='):
                ordinary = token.split('=', 1)[1] in {'direct', 'inherit'}
            if not token.startswith('--'):
                ordinary = True
                for option in token[1:]:
                    if option in 'bB':
                        break
                    if option not in 'qdtl':
                        ordinary = False
                        break
            if not ordinary:
                print('unsupported')
                raise SystemExit(0)
        if subcommand == 'checkout' and not token.startswith('-'):
            checkout_operands += 1
            if checkout_operands > 1:
                print('checkout-paths')
                raise SystemExit(0)
            if not known_checkout_ref(command_tokens, git_index, subcommand_index, token, positions):
                print('checkout-unresolved')
                raise SystemExit(0)

signal.alarm(0)
print("safe")
