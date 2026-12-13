"""Compare the rule baseline and an optional model on synthetic incidents."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import time
from pathlib import Path
from ci_inbox.providers import LlamaCpp, add_model_options, model_from_args

from agents import LABELS
from inbox import FIXTURES, connect, read_incident, submit, tick


DATASET = Path(__file__).resolve().parent / "eval" / "fixtures.json"
WAIT_SECONDS = 60
DEFAULT_RERUN_DELAY = 10
TERMINAL_STATUSES = {"passed_on_rerun", "repeated_failure", "needs_review"}


def validate_log(sample, case_id):
    log = sample["log"]
    ids = sample["evidence"]
    if (not isinstance(log, list) or not log
            or any(not isinstance(line, str) or (line and line.splitlines() != [line]) for line in log)):
        raise ValueError(f"{case_id} must provide a nonempty list of log lines")
    if (not isinstance(ids, list)
            or any(type(line) is not int or not 1 <= line <= len(log)
                   or not log[line - 1].strip() for line in ids)
            or len(ids) != len(set(ids))):
        raise ValueError(f"{case_id} has invalid expected evidence IDs")
    if sample["label"] not in LABELS or (sample["label"] != "unknown" and not ids):
        raise ValueError(f"{case_id} must provide a valid label and evidence")


def load_cases(path=DATASET):
    raw = path.read_bytes()
    cases = json.loads(raw)
    if not isinstance(cases, list) or not cases:
        raise ValueError("The dataset must be a nonempty list of cases")
    seen = set()
    for case in cases:
        case_id = case["id"]
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise ValueError(f"Invalid or duplicate case ID {case_id!r}")
        seen.add(case_id)
        if case["status"] not in TERMINAL_STATUSES:
            raise ValueError(f"{case_id} has an invalid expected status")
        validate_log(case["initial"], case_id)
        rerun = case["rerun"]
        if rerun is not None:
            if not isinstance(rerun, dict):
                raise ValueError(f"{case_id} must provide a rerun object or null")
            delay = rerun.get("delay", DEFAULT_RERUN_DELAY)
            if type(delay) is not int or delay < 0 or rerun["outcome"] not in ("pass", "failure"):
                raise ValueError(f"{case_id} has an invalid rerun")
            if rerun["outcome"] == "failure":
                validate_log(rerun, case_id)
    return cases, sha256(raw).hexdigest()


def compare_log(expected, analysis, fallback):
    return {
        "expected_label": expected["label"],
        "label": analysis["diagnosis"]["label"],
        "expected_evidence": expected["evidence"],
        "selected_evidence": list(map(int, analysis["evidence"])),
        "citations": analysis["diagnosis"]["line_ids"],
        "mode": analysis["mode"],
        "fallback": fallback,
    }


def run_case(case, model=None, *, single_pass=False):
    case_id = case["id"]
    initial = case["initial"]
    rerun = case["rerun"]
    fixtures = {"initial": "\n".join(initial["log"]), "pass": FIXTURES["pass"]}
    if rerun is not None and rerun["outcome"] == "failure":
        fixtures["failure"] = "\n".join(rerun["log"])

    with closing(connect(":memory:")) as db:
        submit(db, "initial", case_id, "failure", "initial", 0, fixtures=fixtures)
        tick(db, 0, WAIT_SECONDS, model, fixtures=fixtures, single_pass=single_pass)
        now = WAIT_SECONDS
        if rerun is not None:
            received = rerun.get("delay", DEFAULT_RERUN_DELAY)
            submit(db, "rerun", case_id, "rerun", rerun["outcome"], received, fixtures=fixtures)
            tick(db, received, WAIT_SECONDS, model, fixtures=fixtures, single_pass=single_pass)
            now = max(received, now)
        tick(db, now, WAIT_SECONDS, model, fixtures=fixtures, single_pass=single_pass)

        incident = read_incident(db, case_id)

    timeline = {entry["step"]: entry for entry in incident["timeline"]}
    first = timeline["waiting_for_rerun"]
    logs = {"initial": compare_log(initial, first, first["fallback"])}
    if (rerun is not None and rerun["outcome"] == "failure"
            and rerun.get("delay", DEFAULT_RERUN_DELAY) < WAIT_SECONDS):
        recorded = timeline["rerun_recorded"]
        logs["rerun"] = compare_log(rerun, recorded["analysis"], recorded["fallback"])
    return {
        "id": case_id,
        "expected_status": case["status"],
        "status": incident["status"],
        "timeline": [entry["step"] for entry in incident["timeline"]],
        "logs": logs,
    }


def summarize(results):
    logs = [log for case in results for log in case["logs"].values()]
    evidence = Counter()
    for log in logs:
        expected = set(log["expected_evidence"])
        selected = set(log["selected_evidence"])
        citations = set(log["citations"])
        evidence.update(expected=len(expected), selected=len(selected), relevant=len(expected & selected),
                        cited=len(citations), relevant_citations=len(expected & citations))
    return {
        "cases": len(results),
        "diagnoses": len(logs),
        "correct_diagnoses": sum(log["label"] == log["expected_label"] for log in logs),
        "evidence": dict(evidence),
        "reviewed_cases": sum(case["status"] == "needs_review" for case in results),
        "expected_reviews": sum(case["expected_status"] == "needs_review" for case in results),
        "unnecessary_reviews": sum(case["status"] == "needs_review"
                                   and case["expected_status"] != "needs_review" for case in results),
        "missed_reviews": sum(case["status"] != "needs_review"
                             and case["expected_status"] == "needs_review" for case in results),
        "correct_routes": sum(case["status"] == case["expected_status"] for case in results),
        "model_logs": sum(log["mode"] != "baseline" for log in logs),
        "fallbacks": sum(log["fallback"] for log in logs),
    }


def evaluate(cases, model=None, *, single_pass=False):
    started = time.monotonic()
    calls = 0

    def counted(*args):
        nonlocal calls
        calls += 1
        return model(*args)

    if model:
        counted.mode, counted.model = model.mode, model.model
    results = [run_case(case, counted if model else None, single_pass=single_pass) for case in cases]
    return {
        "strategy": ("single" if single_pass else "two_stage") if model else "rules",
        "calls": calls,
        "seconds": round(time.monotonic() - started, 2),
        "backend": model.mode if model else "baseline",
        "model": model.model if model else None,
        "summary": summarize(results),
        "cases": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_model_options(parser)
    parser.add_argument("--compare-agents", action="store_true",
                        help="Compare one-pass and two-stage diagnosis on the same local model")
    parser.add_argument("--dataset", type=Path, default=DATASET, help="Path to labeled incident JSON")
    args = parser.parse_args()
    if args.compare_agents and not (args.llama_model or args.ollama_model):
        parser.error("--compare-agents requires a local --llama-model or --ollama-model")
    try:
        cases, digest = load_cases(args.dataset)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(f"Invalid evaluation dataset: {error}")

    runs = [evaluate(cases)]
    model = model_from_args(args, parser)
    if model:
        if args.compare_agents:
            runs.append(evaluate(cases, model, single_pass=True))
        runs.append(evaluate(cases, model))

    print(json.dumps({"fixture_sha256": digest, "wait_seconds": WAIT_SECONDS, "runs": runs}, indent=2))
    if any(run["summary"]["model_logs"] == 0 for run in runs[1:]):
        parser.exit(1, "No logs were analyzed by the requested model. Check the server and model name.\n")


if __name__ == "__main__":
    main()
