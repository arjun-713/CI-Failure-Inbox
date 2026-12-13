"""Build a disposable inbox through the same queue and worker as the real service."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from inbox import connect, submit, tick
from ci_inbox.server import serve


EXAMPLES = [
    ("Integration tests", "checkout-api", "feat/cart-totals", "api", "disk"),
    ("Build web client", "storefront", "main", "package", "pass"),
    ("Unit tests", "payments", "fix/rounding", "money", "money"),
    ("Publish image", "checkout-api", "main", "disk", None),
    ("Contract tests", "gateway", "feat/retry", "api", "pass"),
    ("Install dependencies", "storefront", "main", "package", "package"),
    ("Smoke tests", "gateway", "main", "lost", "timeout"),
    ("Build container", "inventory", "dev", "disk", "pass"),
    ("Test migrations", "payments", "main", "lost", "package"),
    ("Verify totals", "checkout-api", "main", "money", "pass"),
]
LOGS = {
    "api": "Running tests/test_cart.py::test_checkout\nAssertionError: expected HTTP 200, got 500\n1 test failed",
    "disk": "Extracting runner cache\ntar: cannot write /tmp/cache: No space left on device",
    "package": "Installing build tools\nModuleNotFoundError: No module named 'setuptools'",
    "money": "Running test_round_to_cent\nAssertionError: expected 12.49, got 12.50",
    "lost": "Waiting for build output\nrunner disconnected during checkout",
    "pass": "All checks passed",
}


def seed(db, model, now):
    for i, (name, repo, branch, failure, retry) in enumerate(EXAMPLES):
        run = 2847 - i
        case = f"demo-{run}"
        started = now - 360 - i * 480
        identity = {"repository": f"acme/{repo}", "job": name, "workflow": "CI",
                    "run": run, "branch": branch}
        for attempt, fixture in enumerate((failure, retry), 1):
            if fixture is None or fixture == "timeout":
                break
            event_id = f"{case}-{attempt}"
            received = started + (attempt - 1) * 152
            metadata = {"source": "demo", "identity": identity, "run_attempt": attempt,
                        "log": LOGS[fixture], "digest": sha256(LOGS[fixture].encode()).hexdigest()}
            submit(db, event_id, case, "failure" if attempt == 1 else "rerun", fixture,
                   received, fixtures=LOGS, delivery=metadata)
            tick(db, received, 1800 if retry == "timeout" else 3600, model)
    tick(db, now, 3600, model)


def demo(port, model):
    with TemporaryDirectory(prefix="ci-inbox-") as directory:
        path = Path(directory) / "demo.sqlite"
        print("Analyzing synthetic incidents…", flush=True)
        with closing(connect(path)) as db:
            seed(db, model, time.time())
        serve(path, port, demo=True)
