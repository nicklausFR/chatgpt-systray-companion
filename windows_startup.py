"""Lance la dernière compilation locale publiée de Companion."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


STARTUP_EXECUTABLE = Path(__file__).resolve().parent / "dist" / "chatgpt-systray-companion.exe"


def pending_executable(executable: Path) -> Path:
    return executable.with_suffix(".pending.exe")


def activate_pending_executable(executable: Path) -> bool:
    try:
        os.replace(pending_executable(executable), executable)
    except FileNotFoundError:
        return True
    except PermissionError:
        # Windows peut verrouiller l'exécutable tant que Companion est ouvert.
        return False
    return True


def main() -> None:
    activate_pending_executable(STARTUP_EXECUTABLE)
    subprocess.Popen([str(STARTUP_EXECUTABLE), *sys.argv[1:]], cwd=STARTUP_EXECUTABLE.parent)


if __name__ == "__main__":
    main()
