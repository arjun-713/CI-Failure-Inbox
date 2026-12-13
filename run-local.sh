#!/bin/sh
# Run the local Qwen demo, evaluation, or worker from a checkout.
set -eu
cd "$(dirname "$0")"

if [ -z "${PYTHON:-}" ] && [ -x .venv/bin/python ]; then
    PYTHON=.venv/bin/python
fi
python_bin=${PYTHON:-python3}
if [ -z "${PYTHON:-}" ] && ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    for candidate in python3.14 python3.13 python3.12 python3.11 python3.10; do
        if command -v "$candidate" >/dev/null; then
            python_bin=$candidate
            break
        fi
    done
fi
command=${1:-demo}
if [ "$#" -gt 0 ]; then shift; fi
case "$command" in
    start|demo|worker|evaluate) ;;
    *) echo "Usage: ./run-local.sh [start|demo|worker|evaluate] [options]" >&2; exit 2 ;;
esac
command -v llama-server >/dev/null || { echo "Install llama.cpp with llama-server first." >&2; exit 1; }
"$python_bin" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else "Set PYTHON to Python 3.10 or newer.")'
# Preserve the small reproducible benchmark while using a larger model for reviews.
profile=${INBOX_MODEL_PROFILE:-review}
if [ "$command" = evaluate ]; then profile=${INBOX_MODEL_PROFILE:-baseline}; fi
if [ -n "${INBOX_GGUF:-}" ]; then profile=custom; fi
case "$profile" in
    custom)
        file=${INBOX_GGUF:?Set INBOX_GGUF to a local model file}
        [ -r "$file" ] && [ -f "$file" ] || { echo "Cannot read the selected GGUF file." >&2; exit 2; }
        model=$("$python_bin" - "$file" <<'PY'
import hashlib, pathlib, sys
path = pathlib.Path(sys.argv[1])
digest = hashlib.sha256()
with path.open('rb') as stream:
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(block)
print(path.stem + "-" + digest.hexdigest()[:12])
PY
)
        context=8192
        gpu=auto
        export INBOX_LOCAL_MODEL="$model"
        ;;
    review)
        model=qwen3.5-9b-q4_k_m
        checksum=03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8
        url=https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/resolve/3885219b6810b007914f3a7950a8d1b469d598a5/Qwen3.5-9B-Q4_K_M.gguf
        context=8192
        gpu=auto
        export INBOX_LOCAL_MODEL="$model"
        ;;
    baseline)
        model=qwen2.5-0.5b-instruct-q4_0
        checksum=7671c0c304e6ce5a7fc577bcb12aba01e2c155cc2efd29b2213c95b18edaf6ed
        url=https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/$model.gguf
        context=2048
        gpu=0
        unset INBOX_LOCAL_MODEL
        ;;
    *) echo "Choose review or baseline for INBOX_MODEL_PROFILE." >&2; exit 2 ;;
esac
if [ "$profile" != custom ]; then file=".models/$model.gguf"; fi
mkdir -p .models
work=$(mktemp -d .models/run.XXXXXX)
server_pid=''
worker_pid=''
cleanup() {
    if [ -n "$worker_pid" ]; then
        kill "$worker_pid" 2>/dev/null || true
        wait "$worker_pid" 2>/dev/null || true
    fi
    if [ -n "$server_pid" ]; then
        kill "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
    rm -f "$work/model" "$work/server.log"
    rmdir "$work"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
verify() {
    "$python_bin" - "$1" "$checksum" <<'PY'
import hashlib
import sys
digest = hashlib.sha256()
with open(sys.argv[1], "rb") as stream:
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
if digest.hexdigest() != sys.argv[2]:
    sys.exit("Model checksum mismatch. Check the GGUF file.")
PY
}
if [ "$profile" = custom ]; then
    echo "Using local model $model" >&2
elif [ ! -f "$file" ]; then
    echo "Downloading $model…" >&2
    curl -fL --retry 3 --continue-at - "$url" -o "$file.part"
    verify "$file.part"
    mv "$file.part" "$file"
else
    verify "$file"
fi
llama-server --model "$file" --alias "$model" --host 127.0.0.1 --port 9931 \
    --ctx-size "$context" --parallel 1 --threads 4 --gpu-layers "$gpu" --reasoning off --cors-origins localhost \
    --no-webui --no-agent --no-ui-mcp-proxy > "$work/server.log" 2>&1 &
server_pid=$!
tries=0
while :; do
    sleep 1
    tries=$((tries + 1))
    if ! kill -0 "$server_pid" 2>/dev/null || [ "$tries" -ge 60 ]; then
        tail -15 "$work/server.log" >&2
        exit 1
    fi
    if curl -fs --max-time 2 http://127.0.0.1:9931/health >/dev/null; then break; fi
done
if [ "$command" = start ]; then
    "$python_bin" inbox.py --db "${INBOX_DB:-inbox.sqlite}" worker --llama-model "$model" &
    worker_pid=$!
    "$python_bin" inbox.py --db "${INBOX_DB:-inbox.sqlite}" serve "$@"
elif [ "$command" = evaluate ]; then
    "$python_bin" evaluate.py --llama-model "$model" "$@"
else
    "$python_bin" inbox.py --db "${INBOX_DB:-inbox.sqlite}" "$command" --llama-model "$model" "$@"
fi
