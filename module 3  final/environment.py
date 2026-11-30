"""Make sure the program runs with a Python that has the packages it needs.

A computer can have several Pythons, and the packages may be installed in only one of
them. main.py, seed.py and report.py call ensure_packages() before anything else:
    - Packages found: nothing happens and the program starts.
    - Packages missing, .venv exists: the program restarts with the .venv Python.
    - Packages missing, no usable .venv: it explains what to install and stops.

Where to make common changes:
    Database location        DATABASE_PATH
    A new package            add its import name to REQUIRED_PACKAGES, and add the
                             package itself to requirements.txt

This file must import only Python's own modules, because it runs before the others.
"""

import sys
from importlib.util import find_spec
from pathlib import Path

## Import names, which can differ from install names: docx comes from python-docx.
REQUIRED_PACKAGES = ("sqlalchemy", "rich", "docx", "pandas")
PROJECT_FOLDER = Path(__file__).resolve().parent
VENV_FOLDER = PROJECT_FOLDER / ".venv"
## Stored beside this file, so the app works from any folder.
DATABASE_PATH = PROJECT_FOLDER / "library.db"


def missing_packages() -> list[str]:
    """Return the required packages that this Python does not have."""
    return [name for name in REQUIRED_PACKAGES if find_spec(name) is None]


def venv_python() -> Path:
    """Return where the project's own Python should be."""
    if sys.platform == "win32":
        return VENV_FOLDER / "Scripts" / "python.exe"
    return VENV_FOLDER / "bin" / "python"


def restart_with(python: Path) -> int:
    """Run the same command with another Python and return its exit code.

    Raises:
        OSError: That Python could not be started.
    """
    ## Rarely needed, so loaded only here to keep startup fast.
    import signal
    import subprocess

    ## orig_argv is the full original command. Its first item is the old Python.
    with subprocess.Popen([str(python), *sys.orig_argv[1:]]) as process:
        ## Ctrl+C belongs to the new program, so this one waits for it to finish.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        return process.wait()


def ensure_packages() -> None:
    """Return if every package is available. Otherwise restart or stop.

    Raises:
        SystemExit: The program was restarted, or it cannot run.
    """
    missing = missing_packages()
    if not missing:
        return
    ## Never restart from inside .venv, which would repeat forever.
    inside_venv = Path(sys.prefix).resolve() == VENV_FOLDER.resolve()
    if not inside_venv and venv_python().is_file():
        try:
            exit_code = restart_with(venv_python())
        except OSError as error:
            print(f"The project's Python could not be started: {error}")
        else:
            sys.exit(exit_code)
    sys.exit(
        f"This Python is missing: {', '.join(missing)}.\n"
        f"Install what the program needs, then run it again:\n"
        f'  "{sys.executable}" -m pip install -r '
        f'"{PROJECT_FOLDER / "requirements.txt"}"'
    )
