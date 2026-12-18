#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
server=$PWD/.models/b6500/build/bin/llama-server
running() {
    [[ -s .models/$1.pid ]] && ps -p "$(cat .models/"$1".pid)" -o command= | grep -Fq "$server"
}
start() {
    local name=$1 port=$2
    shift 2
    if ! running "$name"; then
        nohup "$server" -m ".models/$name.gguf" --host 127.0.0.1 --port "$port" -t 4 "$@" </dev/null >".models/$name.log" 2>&1 &
        echo "$!" >".models/$name.pid"
    fi
    for _ in {1..120}; do
        running "$name" || { tail ".models/$name.log"; exit 1; }
        if curl -sf "http://127.0.0.1:$port/health"; then echo; return; fi
        sleep 1
    done
    exit 1
}
case "${1:-up}" in
  up)
    [[ $(uname -sm) == 'Darwin arm64' ]] || { echo "Use a compatible external model server on this platform"; exit 1; }
    bash tools/download_models.sh
    start bge 18081 --embedding --pooling cls -c 4096 -b 4096 -ub 4096 -np 1 --alias bge-m3
    start qwen 18080 -c 16384 -np 4 --jinja --alias qwen3-4b
    ;;
  down)
    for name in qwen bge; do
        if running "$name"; then kill "$(cat .models/"$name".pid)"; fi
    done ;;
  *) exit 2 ;;
esac
