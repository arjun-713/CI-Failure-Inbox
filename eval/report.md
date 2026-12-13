# Diagnosis evaluation

The benchmark ran 24 labeled synthetic incidents through the SQLite worker in each mode. There were 35 failure logs to diagnose and 42 annotated evidence lines across those logs. Twelve incidents were expected to reach `needs_review`. Passing reruns and timeouts contribute to routing results. Only initial failures and failed reruns accepted before the deadline contribute to diagnosis and evidence results.

## Results

| Metric | Rules baseline | Qwen2.5-0.5B-Instruct Q4_0 |
| --- | ---: | ---: |
| Correct diagnoses / failure logs | 22 / 35 (62.9%) | 22 / 35 (62.9%) |
| Relevant selections / selected lines | 27 / 31 (87.1%) | 33 / 65 (50.8%) |
| Annotated lines found / annotated lines | 27 / 42 (64.3%) | 33 / 42 (78.6%) |
| Relevant citations / diagnosis citations | 19 / 19 (100.0%) | 31 / 58 (53.4%) |
| Incidents routed to review / incidents | 14 / 24 (58.3%) | 12 / 24 (50.0%) |
| Unnecessary reviews | 2 | 2 |
| Missed reviews | 0 | 2 |
| Correct terminal status / incidents | 22 / 24 (91.7%) | 20 / 24 (83.3%) |
| Logs processed with model assistance | N/A | 27 / 35 |
| Logs that fell back to rules | N/A | 8 / 35 |

The model column measures the full pipeline, including eight rule fallbacks. The pipeline got 17 of its 27 model-assisted diagnoses correct. A model-assisted log uses the model for evidence selection and uses it for diagnosis when evidence is available. Evidence precision counts annotated lines among the lines selected. Evidence coverage counts how many annotated lines were selected. Citation precision applies the same relevance check to the diagnosis citations, which can be a subset of the selected lines.

The local pipeline sent 12 incidents to review, the same number as the labels call for. Two of those reviews were unnecessary, and two expected reviews were missed. In both missed cases the model labeled the rerun as another test failure. The annotated causes were a dependency error in `java-assertion-then-import-error` and an unknown cause in `browser-test-then-unclear`.

The prompts were refined using this synthetic set. Treat these results as regression checks. They do not estimate accuracy on unseen production logs. A passing rerun alone cannot establish flakiness.

## Reproduce

The measured run used Python 3.11.18 and llama.cpp build 12359 (`b1b770d90`). The [Qwen model file](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/main/qwen2.5-0.5b-instruct-q4_0.gguf) has SHA-256 `7671c0c304e6ce5a7fc577bcb12aba01e2c155cc2efd29b2213c95b18edaf6ed`. The [fixture file](fixtures.json) has SHA-256 `e14d59f86549afc1c1df80912d1bfb7d729715693ddfbf93ce3d60507bb483da`.

From the project folder, run `python3 evaluate.py` for the baseline. Run `./run-local.sh evaluate` for the comparison. The equivalent manual setup starts the server with the GGUF file.

```sh
llama-server --model /path/to/qwen2.5-0.5b-instruct-q4_0.gguf \
  --alias qwen2.5-0.5b-instruct-q4_0 --host 127.0.0.1 --port 9931 \
  --ctx-size 2048 --parallel 1 --threads 4 --gpu-layers 0 \
  --cors-origins localhost --no-webui --no-agent --no-ui-mcp-proxy
```

Then run the evaluation in another terminal.

```sh
python3 evaluate.py --llama-model qwen2.5-0.5b-instruct-q4_0
```

The runner prints the fixture checksum, both metric summaries, and each case's labels, evidence IDs, fallback status, and timeline. The llama.cpp adapter uses temperature 0 and seed 42. To compare an installed Ollama model instead, use `python3 evaluate.py --ollama-model YOUR_MODEL`.
