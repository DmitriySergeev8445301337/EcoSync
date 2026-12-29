#!/usr/bin/env bash
set -euo pipefail

MODEL_DIR="$HOME/.local/share/ecosync/piper"
mkdir -p "$MODEL_DIR"

echo "1/3 Устанавливаю piper-tts..."
pip install --break-system-packages piper-tts

BASE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU"

echo "2/3 Скачиваю женский голос (Ирина)..."
curl -fL "$BASE_URL/irina/medium/ru_RU-irina-medium.onnx" -o "$MODEL_DIR/ru_RU-irina-medium.onnx"
curl -fL "$BASE_URL/irina/medium/ru_RU-irina-medium.onnx.json" -o "$MODEL_DIR/ru_RU-irina-medium.onnx.json"

echo "3/3 Скачиваю мужской голос (Дмитрий)..."
curl -fL "$BASE_URL/dmitri/medium/ru_RU-dmitri-medium.onnx" -o "$MODEL_DIR/ru_RU-dmitri-medium.onnx"
curl -fL "$BASE_URL/dmitri/medium/ru_RU-dmitri-medium.onnx.json" -o "$MODEL_DIR/ru_RU-dmitri-medium.onnx.json"

echo ""
echo "Готово! Локальные русские голоса установлены в $MODEL_DIR"
echo "Перезапусти демон EcoSync: pkill -f 'eco/daemon/run.py' || true; python3 /home/dimansergeev/vscode/eco/daemon/run.py"
