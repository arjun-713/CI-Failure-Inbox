"""Keep verified user data separate from the CLI database and the sample inbox."""
from hashlib import sha256
from pathlib import Path
import re


def folder(path):
    return Path(str(path) + ".workspaces")


def personal(path, issuer, subject):
    root = folder(path)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = sha256((issuer + "/" + subject).encode()).hexdigest()
    return root / (key + ".sqlite")


def saved(path):
    for entry in folder(path).glob("*.sqlite"):
        if re.fullmatch(r"[0-9a-f]{64}\.sqlite", entry.name) and not entry.is_symlink():
            yield entry
