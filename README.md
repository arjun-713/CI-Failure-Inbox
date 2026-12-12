# CI Failure Inbox

A portfolio prototype for the part my Jenkins log diagnosis leaves open: what happens after the first failure? One incident follows a failed CI run through a rerun or human review. Synthetic fixtures only. Nothing connects to GitHub or Jenkins or mutates a source repository.

## Two agents and a durable orchestrator

| Component | Owns | Does not own |
| --- | --- | --- |
| Evidence agent | Selects up to three actual line IDs from the failed job | Diagnosis or actions |
| Diagnosis agent | Labels the failure and cites only the selected evidence | State transitions or free-form tool calls |
| Orchestrator | Stores the incident; waits for external rerun events; enforces deadlines, deduplication and review routing | Deciding whether a model claim is true |

The default mode uses a reproducible rule baseline for both roles. Optional local Ollama mode calls the model with separate prompts and schemas per role. A Python validator checks IDs and the output labels; invalid IDs, unsupported labels or request failures fall back to the baseline and are recorded. A valid citation is not proof of semantic correctness.

The SQLite inbox and incident state outlive the worker. An event is marked processed in the same DB transaction that changes its incident. An exact event duplicate cannot enter twice; a second distinct rerun event cannot update a closed incident. A rerun that arrives before its deadline while the worker is down is accepted when processed later. The prototype is single-worker; it does not claim distributed execution or production readiness.

## Development setup

From the project folder, use Python 3.10 or newer to create a virtual environment and install the CLI in editable mode.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
ci-failure-inbox --help
```

The installed `ci-failure-inbox` command accepts the same arguments as `python3 inbox.py` in the examples below.

## Run the demo (Python 3.10+, no packages or API keys)

Run these from the project folder with a fresh DB name if repeating:

    python3 inbox.py --db demo.sqlite event f-1 build-42 failure test
    python3 inbox.py --db demo.sqlite worker --once
    python3 inbox.py --db demo.sqlite show build-42
    # waiting. There is now no worker running.
    python3 inbox.py --db demo.sqlite event r-1 build-42 rerun pass
    python3 inbox.py --db demo.sqlite event r-1 build-42 rerun pass
    python3 inbox.py --db demo.sqlite worker --once
    python3 inbox.py --db demo.sqlite show build-42
    # passed_on_rerun. One rerun_recorded timeline entry, not two.

For the stronger demo, run the worker without --once, stop it after the first failure is recorded, enqueue the rerun, then start a new worker. The test suite force-kills the worker after the incident reaches waiting and starts a separate worker process.

    python3 -m unittest discover -s tests -v

### Try a real local model

If Ollama is running on localhost and you already have a compatible model installed:

    python3 inbox.py --db model-demo.sqlite event m-1 build-43 failure dependency
    python3 inbox.py --db model-demo.sqlite worker --once --ollama-model YOUR_MODEL
    python3 inbox.py --db model-demo.sqlite show build-43

Look for mode ollama and fallback false. The model adapter is included; baseline and mocked two-role handoff are tested, not live-model quality. See [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs). Use synthetic logs only. The example cleanup intentionally does not claim to redact all secrets.

## Make it yours

1. Add 20–30 labeled synthetic fixtures with ambiguous and mixed failure causes. Record label accuracy, evidence relevance and review rate for rules vs the local model on the same fixtures. Report actual counts; don't infer flakiness from a single passing rerun.
2. Add a second restart test during processing, not just during the wait. Keep an audit record for attempt number and full case identity before adding real webhooks. In production correlate by repo, workflow, run and job, then verify delivery identities and handle out-of-order events. Never give the agents a token that can rerun jobs or merge PRs.
3. Add one small incident timeline UI once the eval and restart demo work. Keep shared source and cause evidence visible. If moving to multiple workers, consider [Temporal's durable workflow and events](https://docs.temporal.io/workflow-execution) instead of extending this single-worker scheduler.
