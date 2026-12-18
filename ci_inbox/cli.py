"""Installed command. Keep the workspace independent of the launching directory."""
import os
from pathlib import Path
import sys


def main():
    from inbox import main as run

    home = Path(os.getenv("CI_INBOX_HOME") or "~/.ci-failure-inbox").expanduser().resolve()
    if len(sys.argv) == 1:
        sys.argv.append("start")
    run(home=home)
