"""Run a controlled test failure and retry with separate worker processes and a real log."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
TEST = """import unittest
from pathlib import Path

class TestCheckout(unittest.TestCase):
    def test_price(self):
        self.assertEqual(int(Path("price").read_text()), 42)
"""


def check(model=None):
    with TemporaryDirectory() as temp:
        work = Path(temp)
        repo = work / "checkout"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "test_checkout.py").write_text(TEST)
        cli = [sys.executable, str(ROOT / "inbox.py"), "--db", str(work / "jobs.sqlite")]

        def inbox(*args):
            return subprocess.check_output([*cli, *args], cwd=work, text=True).strip()

        def test(price):
            (repo / "price").write_text(str(price))
            return subprocess.run([sys.executable, "-m", "unittest", "discover"], cwd=repo,
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        first = test(41)
        if first.returncode != 1 or "AssertionError: 41 != 42" not in first.stdout:
            raise RuntimeError("The controlled failure did not produce the expected assertion")
        log = work / "initial.log"
        log.write_text(first.stdout)
        event = ("event", "build-1", "checkout", "failure", "--log-file", str(log))
        worker = ["worker", "--once"]
        if model:
            worker.extend(["--llama-model", model])
        inbox(*event)
        inbox(*worker)
        before = json.loads(inbox("show", "checkout"))
        initial = before["timeline"][0]
        if before["status"] != "waiting" or initial["diagnosis"]["label"] != "test_failure":
            raise RuntimeError("Worker failed to diagnose the test")
        if model and (initial["fallback"] or initial["mode"] != "llama.cpp"):
            raise RuntimeError("The requested local model did not handle the log")
        citations = [initial["evidence"][str(line)] for line in initial["diagnosis"]["line_ids"]]
        if not any("AssertionError: 41 != 42" in line for line in citations):
            raise RuntimeError("Diagnosis omitted the assertion")
        if inbox(*event) != "duplicate ignored":
            raise RuntimeError("The duplicate failure was accepted")
        if test(42).returncode:
            raise RuntimeError("The controlled retry failed")
        inbox("event", "build-2", "checkout", "rerun", "pass")
        inbox(*worker)
        after = json.loads(inbox("show", "checkout"))
        if (after["status"] != "passed_on_rerun" or after["case_id"] != before["case_id"]
                or len(after["timeline"]) != 2 or after["timeline"][0] != initial):
            raise RuntimeError("Restart failed to preserve the incident")
        return {"case": after["case_id"], "model": initial.get("model", initial["mode"]),
                "citations": citations, "duplicate": "ignored", "before_restart": before["status"],
                "after_restart": after["status"], "events": len(after["timeline"])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llama-model", help="Local llama.cpp alias, defaults to rules")
    print(json.dumps(check(parser.parse_args().llama_model), indent=2))
