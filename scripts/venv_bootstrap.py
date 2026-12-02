"""Switch to the skill's own virtualenv (created by install.sh) if there is one."""

import os
import sys

_GUARD = "FINANCE_SKILL_VENV_REEXEC"


def use_skill_venv(root: str) -> None:
    """Re-exec under <root>/.venv so `python3 skill.py` finds the installed dependencies.

    Only a real venv (pyvenv.cfg present) is used, and only once per process tree:
    a broken venv whose python does not end up inside it cannot cause a re-exec loop.
    """
    venv = os.path.join(root, ".venv")
    python = os.path.join(venv, "bin", "python")
    if not os.access(python, os.X_OK) or not os.path.isfile(os.path.join(venv, "pyvenv.cfg")):
        return
    if os.path.realpath(sys.prefix) == os.path.realpath(venv):
        return
    if os.environ.get(_GUARD) == venv:
        return
    os.environ[_GUARD] = venv
    os.execv(python, [python] + sys.argv)
