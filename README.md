# CI Failure Inbox

Track a failed CI job through its first rerun. The inbox shows the original evidence and the new result together, so a reviewer can see whether the diagnosis changed. A single Python worker handles the queue, deadlines, and SQLite transactions. Two read-only model calls select evidence and classify the failure.

## Start the workspace

Use Python 3.10+, Node 20.9+ for Clerk CLI setup, curl, and a recent [llama.cpp](https://github.com/ggml-org/llama.cpp/tree/master/tools/server) build with `llama-server` on your path.

For a fresh checkout, install the Python dependencies and link the Clerk development application. Skip the CLI setup if the development keys are already configured. Use the Clerk Dashboard to enable GitHub under social connections.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
npx -y clerk@latest auth login
npx -y clerk@latest link --app YOUR_APPLICATION_ID
npx -y clerk@latest env pull
npx -y clerk@latest doctor
```

The server loads `CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY` from the process environment or the local configuration. Keep the secret key on the server and keep `.env.local` out of Git. Launch from the repository root.

```sh
./run-local.sh start
```

Open [CI Failure Inbox](http://127.0.0.1:8765/). The launcher starts Qwen, one worker, and the web server. Each Clerk account has a separate SQLite database in `inbox.sqlite.workspaces/`. The base `inbox.sqlite` holds local CLI activity. Stop them together with Ctrl+C. Use `INBOX_DB` to choose another database. For monitoring alone, run `.venv/bin/python inbox.py serve`. Start a separate worker to process queued incidents in that mode.

1. Choose **Connect a repository** and sign in with GitHub. If you sign in by email, open **Settings → Link GitHub → Connected accounts** to enable your repository list and personal filters. A newly linked account may take up to a minute to appear.
2. Select one of your recently updated public repositories or paste a public GitHub URL or `owner/repo`. Choose **Maintainer** to see all contributors, **All my activity** for events attributed to your handle, or just your pull requests or pushes.
3. Use **Repositories** to edit the scope, sync, pause, resume, or disconnect. Disconnecting removes activity for that repository and preserves existing incidents. The scope controls visibility in the feed. Sync reads and caches all recent public activity for that repository.
4. Use **All activity**, **Pull requests**, **Pushes**, or **Workflow runs** to search and filter the feed. GitHub links open the original record. For a failed run, **Send to inbox** queues failed job names and step results for the worker. This uses up to 100 jobs including attempts. Larger runs require the workflow job receiver. A manual import includes retries already present. Configure signed workflow jobs for automatic delivery of subsequent reruns.
5. **Explore demo** opens a separate sample database. It resets when the server stops. On the regular server sample diagnoses use offline rules. The dedicated demo command below runs examples through the chosen model.

### Coverage and data boundaries

The server polls active repositories about every 15 minutes. Each snapshot reads the 50 most recently updated pull requests, 100 recent public events for branch pushes, and 50 workflow runs. The UI displays up to 1,000 recent matching items across connected repositories. Pushes with the same branch and head commit are combined. The public event stream may omit or delay activity. The service keeps previous results if a sync fails and displays the error on the repository. Manual sync has a 30-second cooldown. Public API calls share [GitHub's unauthenticated rate limit](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api). Large workspaces need an authenticated integration.

GitHub job summaries include step names and outcomes only. The worker leaves ambiguous causes unknown. Use sanitized log files for deeper evidence. The monitoring scope and pause setting apply to activity, while the independently configured workflow job receiver still processes signed incident deliveries.

### Identity and deployment

ClerkJS serves the sign-in, sign-up, and profile controls. The Python server validates the session signature with Clerk’s public keys and checks its issuer, expiration, session ID, and authorized origin. It resolves the verified GitHub account using the Clerk Backend API. The repository picker shows up to 100 recently pushed public repositories owned by that account. Monitoring reads public data and never requests write access. GitHub login alone does not grant private repository access. Private monitoring would require a separate, scoped GitHub integration.

The server listens on loopback only. The sample workspace uses an independent temporary database. Signed webhooks for a public repository can update connected personal workspaces while they are active. Private webhook deliveries stay in the CLI database. The worker also drains the personal databases, using the same provider selection as the CLI. Existing CLI incidents stay in the base database. To send a sanitized log to a personal inbox, target that workspace’s SQLite file with `--db` for the event command.

Keep the development server local. Before hosting, configure a production Clerk instance, your GitHub OAuth application, a trusted HTTPS origin, and a production web server. See [Clerk GitHub setup](https://clerk.com/docs/guides/configure/auth-strategies/social-connections/github) and [session verification](https://clerk.com/docs/guides/sessions/manual-jwt-verification).

## Run the local demo


```sh
./run-local.sh demo
```

Open [the inbox](http://127.0.0.1:8765) when the server prints its address. The launcher verifies the local Qwen2.5-0.5B-Instruct Q4_0 file, downloading it from the publisher on first use (429 MB). It starts a loopback model server on port 9931 and analyzes ten synthetic incidents. The demo uses a temporary database. Stop it with Ctrl+C. Use `--port 8767` after `demo` to change the dashboard port.

For a quick rules-only preview, run `python3 inbox.py demo`. The offline demo uses only the Python standard library. Use `python3 -m pip install .` to install the equivalent `ci-failure-inbox` command and packaged dashboard. The launcher and evaluation dataset run from the checkout.

## Review a job

Run these two commands in separate terminals from the project folder. The worker watches the base database and personal workspaces.

```sh
./run-local.sh worker
.venv/bin/python inbox.py serve
```

Queue an initial failure and a passing rerun from a third terminal.

```sh
python3 inbox.py event f-1 build-42 failure test
python3 inbox.py event r-1 build-42 rerun pass
python3 inbox.py show build-42
```

The worker runs asynchronously. The dashboard refreshes every five seconds. Press `/` to search by job, repository, branch, or run. Use the status filter to find incidents that need review. Expand event details to see the source, delivery ID, and processing attempt. The copy controls export the cited evidence block or the complete incident JSON.

For real job output, substitute your own sanitized UTF-8 files (up to 1 MiB each).

```sh
python3 inbox.py event f-2 build-43 failure --log-file first.log
python3 inbox.py event r-2 build-43 rerun --log-file retry.log
```

Each file represents a failure. Use `rerun pass` for a successful retry. Choose a new case ID for each job run and a distinct event ID per delivery. The built-in fixtures are `test`, `dependency`, `runner`, `unclear`, and `pass`. Use `--db PATH` before the subcommand to choose a database, or set `INBOX_DB` for the shell launcher. Start one worker per database.

## Choose a provider

| Mode | Drain queued work and exit |
| --- | --- |
| Managed local Qwen | `./run-local.sh worker --once` |
| Existing llama.cpp server on port 9931 | `python3 inbox.py worker --once --llama-model MODEL_ALIAS` |
| Existing Ollama server on port 11434 | `python3 inbox.py worker --once --ollama-model MODEL_NAME` |
| OpenAI Responses API | `python3 inbox.py worker --once --openai-model gpt-6-luna` |
| Offline deterministic rules | `python3 inbox.py worker --once` |

Set `OPENAI_API_KEY` in the worker environment for the OpenAI option. Only the explicit `--openai-model` flag enables cloud inference. It sends log excerpts for evidence selection, then up to three selected lines for diagnosis. The [Responses API](https://developers.openai.com/api/docs/guides/structured-outputs) adapter uses strict JSON schemas and `store: false`. Choose a model that supports structured outputs. Each model option also works with `demo` and `evaluate.py`.

Sanitize logs before import. SQLite stores submitted excerpts. The built-in redactor covers common password, token, and API key assignments. The evidence agent reads up to 80 nonblank lines, truncated to 400 characters per line. A model error, invalid citation, or unsupported diagnosis triggers the rules fallback and records the attempted provider in the timeline. Logs exceeding a local server's context window can also trigger fallback. No provider has access to CI credentials or repository actions.

## Receive GitHub Actions events

For direct activity updates on connected repositories, subscribe to **Pull requests**, **Pushes**, and **Workflow runs**. To automatically queue incident analysis, subscribe to **Workflow jobs**.

Set a strong `GITHUB_WEBHOOK_SECRET` in the receiver environment. Run `python3 inbox.py webhook` beside the worker and dashboard. Configure a GitHub repository webhook with the selected events, JSON content, and the same secret. Forward only the HTTPS webhook route to `http://127.0.0.1:8766/github`. Keep the browser UI on its separate loopback port.

The receiver checks the raw body's SHA-256 HMAC, validates the delivery ID, and accepts completed workflow jobs. It analyzes job conclusions and failed step names supplied in the event. For full log evidence, use the file import workflow. The receiver accepts bodies up to 1 MiB. See [GitHub webhook verification](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries) and [workflow job events](https://docs.github.com/en/webhooks/webhook-events-and-payloads#workflow_job).

Cases match repository, workflow name, run ID, and job name. Give parallel jobs distinct names. Each delivery records the job ID and run attempt. Attempt 1 opens an incident on failure or timeout. A rerun delivered first waits up to 24 hours for its initial event. The first eligible rerun closes the incident. Later deliveries appear as ignored events. Exact retries are idempotent, and a conflicting reuse of a delivery ID returns HTTP 409.

## Routing and recovery

| Outcome | Status |
| --- | --- |
| Initial failure, before deadline | `waiting` |
| Passing rerun | `passed_on_rerun` |
| Same known failure label on both attempts | `repeated_failure` |
| Different or unknown labels, or deadline reached | `needs_review` |

The deadline defaults to one hour after receipt of the initial failure. Set `worker --wait-seconds N` to change it for new incidents. A rerun must arrive strictly before the deadline. A worker restart can process that rerun later. The `processing` table records each worker attempt before inference. The worker commits the incident, timeline, event acknowledgment, and completion timestamp together. A crash can repeat a model call, including a billable API request. Restarting the worker retries the pending event.

## Verify and evaluate

```sh
.venv/bin/python -m unittest discover -s tests -v
python3 evaluate.py
./run-local.sh evaluate
python3 evaluate.py --openai-model gpt-6-luna
```

The last command uses the OpenAI API and incurs usage charges. The evaluation compares the selected backend against the rules on the same [24 labeled incidents](eval/fixtures.json). It emits JSON with per-case results, counts, fallbacks, and a dataset checksum. A run with zero successful model analyses exits with an error. The [benchmark report](eval/report.md) includes measured results and reproduction details.

## Project phases

| Phase | Delivered |
| --- | --- |
| 1. Runnable prototype | Installable CLI, two agent roles, SQLite inbox, and synthetic demo |
| 2. Diagnosis evaluation | Shared fixtures, evidence and routing metrics, and a local model comparison |
| 3. Recovery and audit | Process interruption test, retry history, case identity, and atomic outcomes |
| 4. Incident timeline | Read-only desktop and mobile dashboard with search, filters, citations, and event details |
| 5. CI integration | Signed GitHub Actions receiver with deduplication and out-of-order handling |
| 6. Repository monitoring | Landing page, demo sessions, saved public connections, activity views, and failed job import |
| 7. Clerk and GitHub sign-in | Verified Clerk sessions, personal workspace isolation, and a public repository picker |
