# CI Failure Inbox

Track a failed PR build through its first rerun. A durable worker opens one incident per failed job, selects evidence, diagnoses the failure with line citations and waits for a retry. A passing rerun, repeated cause or maintainer handoff appears on the same timeline. An optional PR diff review runs separately.

See the [single-agent and two-agent comparison](eval/agent-comparison.md) for accuracy, evidence quality, timing and failure cases.

## Run locally

Install from a checkout with Python 3.10 or newer. With uv installed, run the following from the repository root.

```sh
uv tool install .
ci-failure-inbox start
```

Alternatively, run `python3 -m pip install .` in a virtual environment and use the same command. The package includes its UI and fonts. No frontend build, account, model download or paid subscription is required.

Open the [build dashboard](http://127.0.0.1:8765/). The server, monitor, worker and optional session relay run together. Stop them with Ctrl+C. Add `--port 8767` after `start` to change ports. Running `ci-failure-inbox` with no arguments also starts the dashboard.

The installed command uses `~/.ci-failure-inbox/inbox.sqlite` from any directory. Set `CI_INBOX_HOME` to choose another data directory. Back up the directory with the app stopped. Anyone who can reach this loopback service can manage the workspace, including configured agent and paid actions. Use it on a trusted machine and keep the port private.

### Connect GitHub

1. Paste a public GitHub URL or `owner/repo` on the dashboard. Each row shows the latest workflow result and up to twelve runs, newest on the right. Open a result to inspect its run or incident. When a repository has no recent Actions runs, the dashboard also looks for status providers on the most recent observed push to its default branch.
2. To browse your public repositories or filter by your contributions, choose **Settings → Connect GitHub**. Enable GitHub in Clerk and provide `CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY` through the environment or `~/.ci-failure-inbox/.env.local` before starting the installed command. Only the verified public GitHub handle is saved by the connection. Disconnecting clears it and resets personal filters. A connection grants no private repository access.
3. Use **Repositories** to edit the scope, sync, pause, resume, or disconnect. Disconnecting removes activity for that repository and preserves existing incidents. The scope controls visibility in the feed. Sync reads and caches all recent public activity for that repository.
4. In **Repositories**, turn on **Watch PR failures** to follow new failed GitHub Actions PR runs for all contributors. To follow a specific existing run, choose **Workflow runs → Track failure**. **Pull requests** shows CI runs matched by exact head commit and links to related incidents.

### Choose a local model

The installed command starts with offline rules. For AI diagnosis, pass `--ollama-model MODEL` for a running Ollama server on port 11434 or `--llama-model MODEL` for a llama.cpp server on port 9931. OpenAI diagnosis requires explicitly selecting `--openai-model MODEL` and providing an API key.

To launch Qwen with the workspace from a checkout, install curl and llama.cpp with `llama-server` on your PATH, then run the following.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
./run-local.sh start
```

This launcher uses the same default data directory as the installed command and reads configuration from the checkout's `.env.local` or `.env`. Use only one launcher at a time. Set `INBOX_DB` to override the shell launcher's database.

### Follow a failed build

Watching is opt-in for each connected repository. The server looks for completed `pull_request` runs updated since activation, including successful retries with an earlier failure. It imports matching failed jobs and schedules another job check about every 10 minutes while an incident waits. Manually tracked runs use the same follow-up. The schedule, event queue and incidents survive process restarts. Stopping the watch stops new intake. Pausing the repository suspends polling. Worker deadlines continue to run. The agent never triggers a rerun, modifies code or posts comments.

Public imports accept up to 500 jobs across attempts. They try to read public logs for up to three new failed jobs per import, with a 1 MiB limit each. This uses [GitHub's job log endpoint](https://docs.github.com/en/rest/actions/workflow-jobs#download-job-logs-for-a-workflow-run) without credentials. When a log is inaccessible or too large, the timeline labels the evidence as a job summary. Signed workflow job deliveries also use summaries. A missing cause stays unknown. For busy repositories use signed workflow jobs to avoid snapshot gaps and polling limits.

The default background worker runs locally. A different local GGUF file can be selected with `INBOX_GGUF="/path/to/model.gguf" ./run-local.sh start`. Use an instruction model compatible with llama.cpp, an 8,192-token context and structured output. Custom models are fingerprinted for review caching. An existing Ollama server can also supply the CLI worker. Use `--single-pass` on a model-backed worker to combine evidence selection and diagnosis in one request. The default worker keeps the two stages separate.

### Send a failure brief to a local coding session

Open **Incidents → Failure brief** to preview or copy the repair prompt. It asks the agent to fix the failure and confirm the check passes. For runner failures, the agent can report a blocker. The prompt includes the repository, commit, branch, failed job, diagnosis, up to three quoted lines and the GitHub job URL when available. After a passing rerun, only the original evidence and diagnosis remain in the brief. CI tracking continues independently.

1. Optionally choose **Settings → Preferred coding tool** to filter sessions by tool. In **Repositories → Connect agent**, the server looks up matching local Git checkouts and sessions. Select the session, choose **Ask before sending** or **Send automatically**, and click **Connect session**. No command or session ID is needed for discovered matches. Connecting does not send anything.
2. The server verifies the GitHub origin, branch and current commit again before it links a session. The picker prefers an exact commit match, then a Git co-author matching a tool with recent activity. Codex may record the commit where work began. If neither stronger signal exists, the picker checks for a Codex session on the same branch that recorded the current commit’s sole parent and was active within five minutes of the commit. It excludes identified subagents and leaves ties unselected. Recommendations are hints about authorship. **Unlink** removes the binding. For automatic handoff, connect before the failure. After a new commit scan again or use the hooks below.
3. A waiting incident can go to a matching session with confirmation. Automatic sends require a unique match, a cited diagnosis from log evidence and no model fallback. Ambiguous matches stay manual. The relay checks for a clean, unchanged checkout and stops if the repository is paused, a rerun is pending or the incident has expired.

Discovery reads Codex and OpenCode session indexes, Claude Code project filenames and timestamps, and Cursor workspace metadata. It never opens chat transcripts. The browser gets a short session suffix and an opaque selection token. Only local checkouts with a matching GitHub origin qualify. If discovery misses your project, add its parent to `INBOX_CHECKOUT_ROOTS` (colon-separated on macOS) and restart. The **Enter manually** fallback generates a local pairing command. For a custom database, include `--db PATH` before `pair`.

The relay uses the account configured in the local CLI. The supported commands target a specific session with [Codex](https://developers.openai.com/codex/noninteractive/), [Claude Code](https://code.claude.com/docs/en/cli-reference), or [OpenCode](https://opencode.ai/docs/cli/commands/). The Cursor adapter expects `cursor-agent --print --resume` and is experimental. A CLI turn can use paid credits, send data to the tool’s provider and modify files under that tool's permissions. Enable automatic handoff only on trusted checkouts and builds. CI logs can contain untrusted text.

For commit attribution across turns, configure the same local command on the `UserPromptSubmit` and `Stop` events in [Codex hooks](https://developers.openai.com/codex/hooks/) or [Claude Code hooks](https://code.claude.com/docs/en/hooks). Use absolute paths, replace `--session ID` with `--hook`, and target the correct workspace and checkout. For example, a hook command can use the following form.

```sh
/path/to/ci-failure-inbox pair --workspace local --repo owner/project --agent codex --checkout /path/to/project --hook
```

The hook compares HEAD at the start and end of the turn for the same checkout and session. It ignores chat history and stores only routing metadata. Concurrent edits in a shared checkout can misattribute a commit. Use separate checkouts or explicit pairing in that case. Remove configured hooks to prevent future pairings.

The relay records at most one handoff per repository and commit in a workspace. It runs separately from CI diagnosis and never retries an uncertain launch. For Claude Code, it requires a successful JSON response with the same session ID before marking delivery as sent. Check the agent's session and the CI outcome to verify a fix. This integration resumes a session through the CLI. Whether an already open editor refreshes depends on that tool.

### Autonomous repair on a trusted push branch

Start the dashboard and worker with `./run-local.sh start`, connect the repository, and sign in to `gh` and Codex locally. Run the watcher in a second terminal from this project. For an installed package, replace the Python invocation and database option with `ci-failure-inbox autopilot`.

```sh
.venv/bin/python inbox.py --db "$HOME/.ci-failure-inbox/inbox.sqlite" autopilot \
  --repo owner/project --branch feature/scoring --workflow tests.yml \
  --file lib/scoring.ts --once
```

Start with one clean checkout and a unique matching primary Codex session, before branching or on the target branch. The watcher pins the session at startup. It accepts an exact commit match or a same-branch parent match, including a sole direct-parent candidate whose timestamp moved after a follow-up turn. Keep the trusted branch checked out while working. Only your own GitHub push runs for the selected workflow qualify. The default branch, main and master are excluded. The watcher may pick up the current failed HEAD when started.

The watcher uses the GitHub CLI to fetch the failed job log. The dashboard worker must produce a cited diagnosis without fallback. Codex receives the brief and contents of the permitted file through the local CLI account. This can incur provider usage. Use a trusted repository and a source file safe to share. Codex can decline or submit one exact text replacement and a commit subject. The watcher creates a single-file child commit in a separate Git index and pushes it only if the remote still points to the failure. The first matching workflow result for that child completes the original incident. Only a successful workflow and matching job count as recovery.

Use Ctrl+C to stop and the same command to resume. The SQLite checkpoint survives restarts. An interrupted agent turn, ambiguous failure, moved checkout or failed repair requires review. The watcher never loops on an unsuccessful fix. Omit `--once` to continue watching for subsequent pushes after a successful repair. This command is separate from the dashboard's PR watch and uses the same local database.

See the [Wordle Rally live test](eval/wordle-rally-handoff.md).

### Optional PR review

The first `./run-local.sh start` downloads and verifies [Qwen3.5 9B Q4_K_M](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF) (about 5.7 GB). The launcher serves it through llama.cpp on loopback port 9931. The worker and the PR reviewer share the model. Use `INBOX_MODEL_PROFILE=baseline` for the smaller Qwen2.5 0.5B CI profile, which disables local PR reviews.

1. Open **Pull requests → Analyze past PRs**. Pick a connected public repository. Choose a recent PR or enter any PR number from that repository, including merged and closed PRs.
2. Choose **Local · Qwen3.5 9B** for a review without OpenAI charges. The report shows what changed, file notes, test coverage and suggested checks. The reviewer reads the diff and never executes repository code or posts to GitHub.
3. With `OPENAI_API_KEY` configured, **OpenAI · GPT-6 Luna** is preselected for manual PR reviews. Confirming the charge allows one API request for the public title and selected changes. Set `OPENAI_MODEL` to override the cloud model. The key is available to anyone who can use the local service. Demo accounts cannot use it. The confirmation is per request and does not enforce a dollar limit. This choice is independent of the CI worker.
4. **Saved reviews** shows the latest 100 reports across your workspace. **Open** reads a saved report. **Compare** shows saved local and cloud analyses of the same revision side by side. **Analyze latest** opens the model picker. When the provider, model, head and base commits match, the app reuses the saved review. Disconnecting the repository deletes its reviews.

The reviewer considers the first 100 changed files from GitHub, taking up to 20 text patches within a combined character budget of 13,000, with up to 5,500 characters per patch. It skips common key files, environment files, lockfiles and binaries. Reports flag omissions. Redaction is best effort. Review the public diff before opting into cloud analysis. See the [Qwen and Luna comparison](eval/pr-review-benchmark.md) for results and limits from one merged PR.

### Coverage and data boundaries

The server polls active repositories about every 15 minutes. Each snapshot reads the 50 most recently updated pull requests, 100 recent public events for branch pushes, and 50 workflow runs. The UI displays up to 1,000 recent matching items across connected repositories. Pushes with the same branch and head commit are combined. The public event stream may omit or delay activity. The service keeps previous results if a sync fails and displays the error on the repository. Manual sync has a 30-second cooldown. Public API calls share [GitHub's unauthenticated rate limit](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api). Large workspaces need an authenticated integration.

The feed scope controls activity visibility. The optional CI watch covers all contributors. The independently configured workflow job receiver still processes signed incident deliveries.

### Local data and identity

Only the GitHub connection flow needs Clerk. It verifies the signed session and checks for a verified GitHub account. The GitHub picker lists up to 100 recently pushed public repositories. You can continue monitoring by URL without Clerk.

The local dashboard uses its own database. Existing per-account workspaces stay separate. To open those, use the original checkout and database with `.venv/bin/python inbox.py serve` and a separate worker, with Clerk configured. The `demo` command uses temporary data.

## Run the local demo


```sh
./run-local.sh demo
```

Open [the inbox](http://127.0.0.1:8765) when the server prints its address. The launcher uses the same Qwen3.5 profile as the workspace and analyzes ten synthetic incidents. For a smaller download, use `INBOX_MODEL_PROFILE=baseline ./run-local.sh demo` (429 MB). The demo uses a temporary database. Stop it with Ctrl+C. Use `--port 8767` after `demo` to change the dashboard port.

For a quick rules-only preview, run `python3 inbox.py demo`. The offline demo uses only the Python standard library. Use `python3 -m pip install .` to install the equivalent `ci-failure-inbox` command and packaged dashboard. The launcher and evaluation dataset run from the checkout.

## Review a job

With the installed service running, queue an initial failure and a passing rerun in another terminal. The worker processes events asynchronously.

```sh
ci-failure-inbox event f-1 build-42 failure test
ci-failure-inbox event r-1 build-42 rerun pass
ci-failure-inbox show build-42
```

The incident inbox refreshes every five seconds. Press `/` to search by job, repository, branch, or run. Use the status filter to find incidents that need review. Expand event details to see the source, delivery ID, and processing attempt. The copy controls export the cited evidence block or the complete incident JSON.

For real job output, substitute your own sanitized UTF-8 files (up to 1 MiB each).

```sh
ci-failure-inbox event f-2 build-43 failure --log-file first.log
ci-failure-inbox event r-2 build-43 rerun --log-file retry.log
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

Set `OPENAI_API_KEY` in the worker environment or `.env.local` for the OpenAI option. The CI worker uses cloud inference only with the explicit `--openai-model` flag. It sends log excerpts for evidence selection, then up to three selected lines for diagnosis. The [Responses API](https://developers.openai.com/api/docs/guides/structured-outputs) adapter uses strict JSON schemas and `store: false`. Choose a model that supports structured outputs. Each model option also works with `demo` and `evaluate.py`.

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
```

These checks incur no OpenAI charges. Stop the running local model before launching the standalone evaluation. The launcher defaults to the small baseline profile for this evaluation. The evaluation compares the selected backend against the rules on the same [24 labeled incidents](eval/fixtures.json). It emits JSON with per-case results, counts, fallbacks, and a dataset checksum. A run with zero successful model analyses exits with an error. The [CI benchmark report](eval/report.md) includes measured results and reproduction details. Explicitly adding `--openai-model` to the Python evaluator incurs charges across the dataset.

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
| 8. Pull request reviews | Local Qwen reviews, opt-in GPT-6 Luna, revision history and side-by-side comparisons |
| 9. CI failure tracking | Automatic intake of new PR failures, public log retrieval, restartable follow-up and one-pass versus two-stage diagnosis evaluation |
| 10. Coding session handoff | Compact failure briefs, local session pairing, opt-in dispatch and duplicate suppression |
| 11. Local build dashboard | Single-command startup, repository history, commit checks, activity filters and optional GitHub connection |

### Bundled UI assets

The dashboard serves its assets from localhost. The package includes [Phosphor Icons](https://phosphoricons.com/) under the [MIT license](ci_inbox/phosphor-LICENSE.txt), plus [Space Grotesk](ci_inbox/space-grotesk-LICENSE.txt), [Instrument Sans](ci_inbox/instrument-sans-LICENSE.txt) and [JetBrains Mono](ci_inbox/jetbrains-mono-LICENSE.txt) under the SIL Open Font License.
