# CI Failure Inbox

https://github.com/user-attachments/assets/22eb30e0-a18f-42b7-a392-0db01563feea

[![Tests](https://github.com/arjun-713/CI-Failure-Inbox/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/arjun-713/CI-Failure-Inbox/actions/workflows/tests.yml) · Python 3.10+ · SQLite · GitHub Actions

**Follow a failed build from the first error to a verified fix.** CI Failure Inbox runs on your machine. It collects the log lines that explain a failure, keeps the investigation open across restarts, and checks whether the next build actually passed.

[Quick start](#quick-start) · [Autonomous repair](#autonomous-repair) · [Evaluation](#evaluation) · [Operations guide](docs/operations.md)

![Incident timeline showing an HTTP assertion on the first run and a disk-space error on the retry](docs/inbox.png)

*The demo shows why the second result matters. An HTTP assertion failed first. The retry ran out of disk space, so the inbox flagged the incident for review.*

## Quick start

Try ten synthetic incidents with Python 3.10 or newer. The demo uses a temporary database and offline rules. You can run it without a GitHub account, API key, or model download.

```sh
git clone https://github.com/arjun-713/CI-Failure-Inbox.git
cd CI-Failure-Inbox
python3 inbox.py demo
```

Open [localhost:8765](http://127.0.0.1:8765), enter the demo workspace, and select **Incidents**. Use **Compare** to see what changed between attempts. Stop the demo with Ctrl+C.

### Monitor a repository

From the checkout, install the CLI with [uv](https://docs.astral.sh/uv/) or use `python -m pip install .` in an active virtual environment.

```sh
uv tool install .
ci-failure-inbox start
```

1. Open the [build dashboard](http://127.0.0.1:8765/overview) and connect a public repository by URL or `owner/repo`.
2. In **Repositories**, enable **Watch PR failures**. To investigate an existing failure, open **Workflow runs** and choose **Track failure**.
3. Open the incident to inspect the evidence, compare attempts, or copy a concise repair brief.

<details>
<summary>View the build dashboard with sample repositories</summary>

![Build dashboard showing five monitored repositories, recent workflow runs and open incidents](docs/dashboard.png)

</details>

The installed CLI uses offline rules by default. For local AI diagnosis, install `llama-server` from llama.cpp and run `./run-local.sh start` from a configured checkout **instead of** the installed server. The first launch downloads and verifies a [Qwen3.5 9B model](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF) of about 5.7 GB. [Setup and provider options](docs/operations.md#choose-a-local-model) include Ollama, custom GGUF models, and opt-in OpenAI inference.

## How an incident moves through the inbox

| Stage | What the worker does |
| --- | --- |
| Collect | Imports failed jobs from GitHub Actions or accepts signed webhook deliveries. Replayed events are deduplicated. |
| Diagnose | Selects up to three log lines, classifies the failure, and validates each citation. Missing evidence stays visible as a limitation. |
| Follow | Persists events, attempts, deadlines, and the incident timeline in SQLite. A restarted worker resumes pending work. |
| Resolve | Records a passing retry, identifies a repeated cause, or hands an unclear or overdue case to a maintainer. |

When full logs are unavailable, the inbox labels the job summary and withholds automatic repair. The [session picker](docs/operations.md#send-a-failure-brief-to-a-local-coding-session) can route briefs to local coding tools using checkout and session metadata.

## Autonomous repair

On a trusted development branch, the optional watcher can ask an existing Codex session to fix a failure, publish a narrow change, and follow the new GitHub Actions run **on the same incident**.

With the dashboard and worker running, sign in to GitHub CLI and Codex locally. In a second terminal, specify the connected repository, non-default branch, workflow filename, and the one source file eligible for edits.

```sh
ci-failure-inbox autopilot --repo owner/project \
  --branch feature/scoring --workflow tests.yml \
  --file lib/scoring.ts --once
```

The watcher requires a clean checkout and a unique eligible Codex session. Codex receives the brief and the allowed file, then returns a proposed text replacement and commit subject or declines. The watcher checks the remote head before publishing a single-file child commit. It verifies the workflow, job, and exact repair SHA. An unsuccessful repair stops for review.

**Live example.** A [Wordle Rally scoring check](https://github.com/arjun-713/wordle-rally/actions/runs/50283063732/job/155093949447) expected six points for the first guess and got seven. The agent corrected the off-by-one error. The [new run passed all 12 unchanged assertions](https://github.com/arjun-713/wordle-rally/actions/runs/50283197051/job/155094406743). [Read the test record](eval/wordle-rally-handoff.md#autonomous-repair-on-a-second-temporary-branch).

## Evaluation

The [local benchmark](eval/agent-comparison.md) covers **35 synthetic failure logs across 24 incidents**. Both model configurations used Qwen3.5 9B through llama.cpp.

| Approach | Correct diagnoses | Annotated lines found | Correct final states | Total time |
| --- | ---: | ---: | ---: | ---: |
| Rules | 22 / 35 | 19 / 42 | 22 / 24 | 0.01 s |
| One model pass | 33 / 35 | 40 / 42 | 24 / 24 | 33.89 s |
| Evidence selection → diagnosis | 33 / 35 | 41 / 42 | 24 / 24 | 65.82 s |

The second stage recovered one more annotated line at nearly twice the runtime. Both approaches missed the same two diagnoses. These results measure diagnosis and routing on the fixture set. The live repair above is a single integration test.

## Development

Run the same offline checks used in CI from a virtual environment.

```sh
python -m pip install .
python -m unittest discover -s tests -v
python evaluate.py
python eval/recovery.py
```

| Component | Source |
| --- | --- |
| Event queue, state transitions, recovery | [inbox.py](inbox.py) |
| Evidence selection and diagnosis | [agents.py](agents.py) · [providers.py](ci_inbox/providers.py) |
| GitHub monitoring and dashboard | [monitor.py](ci_inbox/monitor.py) · [server.py](ci_inbox/server.py) |
| Session discovery and repair | [discovery.py](ci_inbox/discovery.py) · [handoffs.py](ci_inbox/handoffs.py) · [autopilot.py](ci_inbox/autopilot.py) |

## Data and access

- Keep the dashboard on loopback. Anyone who can reach it may be able to trigger configured agent or paid actions.
- The installed CLI stores workspace data in `~/.ci-failure-inbox/`. Sanitize logs before import. Redaction is best effort.
- Store credentials in environment variables or an ignored local environment file. OpenAI inference, Clerk sign-in, and the GitHub CLI are optional for basic monitoring.
- Use automatic repair only with trusted code and logs. A Codex turn can send source code to its provider and consume paid usage. The watcher uses your local Git credentials for the push.

[Configuration and recovery](docs/operations.md) · [Webhook setup](docs/operations.md#receive-github-actions-events) · [UI asset licenses](docs/operations.md#bundled-ui-assets)
