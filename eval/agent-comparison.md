# Does splitting evidence selection from diagnosis help?

On December 13, 2026, a single Qwen3.5 9B call and two sequential calls produced **the same diagnosis on every log**. The second approach cited one more annotated line overall. It took almost twice as long. On this small set I would use one pass for throughput and keep the two-stage path when inspecting the evidence handoff.

## Results after the exit-code fix

| Metric | Rules | One pass | Evidence → diagnosis |
| --- | ---: | ---: | ---: |
| Correct failure diagnoses | 22/35 | 33/35 | 33/35 |
| Annotated lines cited | 19/42 | 40/42 | 41/42 |
| Relevant citations among all citations | 19/19 | 40/41 | 41/42 |
| Correct final incident states | 22/24 | 24/24 | 24/24 |
| Missed maintainer handoffs | 0 | 0 | 0 |
| Unnecessary handoffs | 2 | 0 | 0 |
| Model requests | 0 | 35 | 70 |
| Wall time | 0.01 s | 33.89 s | 65.82 s |
| Model fallbacks to rules | — | 0 | 0 |

[Per-case results](agent-results.json) include labels, selected line numbers, citations, event sequences, timings and the fixture checksum. The two model strategies both mistook independent parallel failures for a single test failure and inferred a runner problem from an ambiguous network interruption. Correct routing can still accompany a wrong diagnosis. The latter case times out regardless of the label.

## Method and limitations

The [24 synthetic incidents](fixtures.json) contain 35 eligible failure logs. Both approaches shared Qwen3.5 9B Q4_K_M, llama.cpp, temperature 0, seed 42, the same redacted input windows and citation validation. Each case used a fresh SQLite database and the production worker's transitions. The first approach diagnoses and cites in one request. The second asks for up to three relevant lines and passes only those lines to a second call. The second call is skipped for an empty selection. For one pass, selected lines equal the citations by definition.

The first measurement gave both model approaches 30/35 diagnoses and 23/24 routes. In `unknown-then-runner`, the first attempt contained only a command exit code. Both approaches mislabeled it as a runner failure and later missed the handoff. A shared check now returns unknown when the entire citation consists of generic exit statuses. The table reports a second local run on the same data after that change. **This is an in-sample regression check.** The prompts and validation logic have seen these cases. Live GitHub metadata and the local recovery exercise are excluded. No OpenAI calls were used.

The local server was warm. Single pass ran first, so cache reuse and system load can influence timing. These numbers do not establish accuracy on unseen production failures.

## Reproduce

With the default local app running, execute these commands from the checkout.

```sh
.venv/bin/python evaluate.py --llama-model qwen3.5-9b-q4_k_m --compare-agents
.venv/bin/python eval/recovery.py --llama-model qwen3.5-9b-q4_k_m
```

The comparison accepts `--dataset path/to/cases.json` in the fixture format. It requires a local model. The recovery check uses a temporary Git repository, produces a real failing unittest log, retries the same delivery, corrects the test input and starts a fresh worker to process the passing retry. It checks the cited assertion, unchanged case ID, unchanged initial evidence and two-event timeline. Run it without a model to exercise the rules offline.

For the next comparison, collect independent labeled logs from completed PR builds. Freeze the labels before running the models, split by repository, and report missing logs, fallback rates and missed handoffs separately.
