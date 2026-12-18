#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .models
cd .models
fetch() {
    local name=$1 hash=$2 url=$3
    if [[ ! -f $name ]]; then
        curl -fLsS --retry 4 -C - "$url" -o "$name.part"
        echo "$hash  $name.part" | shasum -a 256 -c -
        mv "$name.part" "$name"
    else
        echo "$hash  $name" | shasum -a 256 -c -
    fi
}
fetch llama-b6500.zip 4f34ae19823ee22e8036d6da91f083ca62ab926c2a0a4a5ce9df34897360087b https://github.com/ggml-org/llama.cpp/releases/download/b6500/llama-b6500-bin-macos-arm64.zip
[[ -x b6500/build/bin/llama-server ]] || unzip -oq llama-b6500.zip -d b6500
fetch bge.gguf aa473d51f451a22f0fcf39ba3330c14bed38a385712b1113440f69df4047a173 https://huggingface.co/ggml-org/bge-m3-Q8_0-GGUF/resolve/main/bge-m3-q8_0.gguf
fetch qwen.gguf 7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5 https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf
