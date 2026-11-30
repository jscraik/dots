"""Dispatch to the installed Linux worker readiness profile."""

import os
import sys

python = '/opt/dots-hook-tools/current/bin/python3'
entry = '/opt/dots-pr-create/codex/scripts/worker-readiness-entry.py'
os.execv(python, [python, '-I', '-S', '-B', entry, *sys.argv[1:]])
