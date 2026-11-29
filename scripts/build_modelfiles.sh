#!/usr/bin/env bash
set -e

echo "[+] Writing Modelfile.whorl (Code / Fast)..."
cat << 'MODEL_SPEC' > Modelfile.whorl
FROM qwen2.5-coder:1.5b
PARAMETER temperature 0.3
PARAMETER top_p 0.9
PARAMETER stop "<|im_end|>"
PARAMETER stop "<|endoftext|>"

SYSTEM """You are Whorl Local Refinery. Output concise, executable code and structured responses only."""
MODEL_SPEC

echo "[+] Writing Modelfile.refinery-json (Struct)..."
cat << 'JSON_SPEC' > Modelfile.refinery-json
FROM qwen2.5-coder:1.5b
PARAMETER temperature 0.1
PARAMETER top_p 0.8

SYSTEM """You are Whorl Struct. Output strict, valid JSON only without commentary."""
JSON_SPEC

echo "[+] Registering clean, short model aliases..."
ollama create whorl-code -f Modelfile.whorl
ollama create whorl-json -f Modelfile.refinery-json

# Create short local tags for GGUF pulls (silent if already copied)
ollama cp hf.co/TobiasLogic/qwen-2.5-coder-Uncensored:Q4_K_M uncensored-qwen 2>/dev/null || true
ollama cp hf.co/mradermacher/DeepSeek-R1-Distill-Qwen-1.5B-Fully-Uncensored-GGUF:Q4_K_M uncensored-r1 2>/dev/null || true

echo "=========================================================="
echo "               ACTIVE REFINERY MODELS                     "
echo "=========================================================="
ollama list | grep -E "whorl|uncensored|tinydolphin|llama"
