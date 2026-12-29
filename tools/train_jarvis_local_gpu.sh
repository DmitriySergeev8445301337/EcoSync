#!/usr/bin/env bash
set -euo pipefail

# EcoSync — Локальное обучение голоса Джарвиса (Piper1-GPL ONNX) на ПК с NVIDIA GPU (GTX 1070 8GB+)
# Использование:
#   bash train_jarvis_local_gpu.sh /путь/к/папке_с_аудио [кол-во_эпох]
# Пример:
#   bash train_jarvis_local_gpu.sh ~/Загрузки/jarvis_audio 120

AUDIO_INPUT_DIR="${1:-}"
MAX_EPOCHS="${2:-120}"

if [[ -z "$AUDIO_INPUT_DIR" || ! -d "$AUDIO_INPUT_DIR" ]]; then
  echo "Использование: bash $0 /путь/к/папке_с_аудио [эпох, по умолчанию 120]"
  echo "Пример:        bash $0 ~/Загрузки/jarvis_audio 120"
  exit 1
fi

if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "❌ Не найден nvidia-smi! Установи проприетарный драйвер NVIDIA (Driver Manager в Linux Mint)."
  exit 1
fi

nvidia-smi --query-gpu=name,memory.total --format=csv,noheader

WORK_DIR="$HOME/jarvis_train"
VENV_DIR="$WORK_DIR/.venv"
DATASET_DIR="$WORK_DIR/dataset"
WAVS_DIR="$DATASET_DIR/wavs"
CACHE_DIR="$WORK_DIR/cache"
CKPT_DIR="$WORK_DIR/checkpoints"
OUT_DIR="$WORK_DIR/output"
PIPER_DIR="$WORK_DIR/piper1-gpl"

mkdir -p "$WORK_DIR" "$CKPT_DIR" "$OUT_DIR"

echo "=== 1/5 Системные пакеты ==="
sudo apt-get update -qq
sudo apt-get install -y -qq build-essential cmake ninja-build ffmpeg espeak-ng sox python3-venv python3-dev git

echo "=== 2/5 Python venv + PyTorch CUDA + Piper1-GPL + Whisper ==="
if [[ ! -d "$VENV_DIR" ]]; then
  python3 -m venv "$VENV_DIR"
fi
source "$VENV_DIR/bin/activate"
pip install -q --upgrade pip wheel setuptools
pip install -q torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu121
pip install -q openai-whisper pydub huggingface_hub onnxruntime

if [[ ! -d "$PIPER_DIR" ]]; then
  git clone --depth 1 https://github.com/OHF-Voice/piper1-gpl.git "$PIPER_DIR"
fi
cd "$PIPER_DIR"
pip install -q -e ".[train]"
bash build_monotonic_align.sh
python3 setup.py build_ext --inplace

echo "=== 3/5 Нарезка аудио + авторасшифровка Whisper ==="
rm -rf "$DATASET_DIR" "$CACHE_DIR" "$PIPER_DIR/lightning_logs"
mkdir -p "$WAVS_DIR"

python3 - "$AUDIO_INPUT_DIR" "$DATASET_DIR" <<'PY'
import gc, glob, os, re, sys, torch
import whisper
from pydub import AudioSegment
from pydub.silence import split_on_silence

in_dir = sys.argv[1]
ds_dir = sys.argv[2]
wavs_dir = os.path.join(ds_dir, "wavs")

clip_idx = 0
for path in sorted(glob.glob(os.path.join(in_dir, "*"))):
    if not os.path.isfile(path):
        continue
    low = path.lower()
    if not low.endswith((".mp3", ".wav", ".m4a", ".ogg", ".flac", ".opus")):
        continue
    audio = AudioSegment.from_file(path).set_channels(1).set_frame_rate(22050).set_sample_width(2)
    chunks = split_on_silence(
        audio,
        min_silence_len=380,
        silence_thresh=audio.dBFS - 16,
        keep_silence=180,
    )
    for ch in chunks:
        dur_sec = len(ch) / 1000.0
        if dur_sec < 1.6 or dur_sec > 10.5:
            continue
        clip_idx += 1
        ch.normalize().export(os.path.join(wavs_dir, f"{clip_idx:04d}.wav"), format="wav")

print(f"Нарезано клипов: {clip_idx}")
if clip_idx < 20:
    raise SystemExit("Слишком мало фраз! Положи в папку хотя бы 4-15 минут чистой речи.")

model = whisper.load_model("medium")
rows = []
for wav_path in sorted(glob.glob(os.path.join(wavs_dir, "*.wav"))):
    res = model.transcribe(wav_path, language="ru", fp16=torch.cuda.is_available())
    text = re.sub(r"\s+", " ", (res.get("text") or "").strip())
    if len(text) < 4:
        continue
    rows.append(f"{os.path.basename(wav_path)}|{text}")

with open(os.path.join(ds_dir, "metadata.csv"), "w", encoding="utf-8") as f:
    f.write("\n".join(rows) + "\n")

del model
gc.collect()
torch.cuda.empty_cache()
print(f"Расшифровано фраз: {len(rows)}")
PY

echo "=== 4/5 Скачивание базы ru_RU-ruslan-medium и обучение ($MAX_EPOCHS эпох) на GPU ==="
RUSLAN_CKPT=$(python3 - "$CKPT_DIR" <<'PY'
import sys
from huggingface_hub import hf_hub_download, list_repo_files
ckpt_dir = sys.argv[1]
files = list_repo_files("rhasspy/piper-checkpoints", repo_type="dataset")
rel = [f for f in files if f.startswith("ru/ru_RU/ruslan/medium/") and f.endswith(".ckpt")][0]
print(hf_hub_download(repo_id="rhasspy/piper-checkpoints", filename=rel, repo_type="dataset", local_dir=ckpt_dir))
PY
)
echo "Базовый чекпоинт: $RUSLAN_CKPT"

cd "$PIPER_DIR"
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True python3 -m piper_tts.train fit \
  --data.voice_name "jarvis" \
  --data.csv_path "$DATASET_DIR/metadata.csv" \
  --data.audio_dir "$WAVS_DIR" \
  --model.sample_rate 22050 \
  --data.espeak_voice "ru" \
  --data.cache_dir "$CACHE_DIR" \
  --data.config_path "$OUT_DIR/jarvis.onnx.json" \
  --data.batch_size 6 \
  --data.num_workers 2 \
  --trainer.accelerator gpu \
  --trainer.devices 1 \
  --trainer.precision 16-mixed \
  --trainer.check_val_every_n_epoch 30 \
  --trainer.max_epochs "$MAX_EPOCHS" \
  --model.warmstart_ckpt "$RUSLAN_CKPT"

echo "=== 5/5 Экспорт в jarvis.onnx + jarvis.onnx.json ==="
LATEST_CKPT=$(ls -t "$PIPER_DIR"/lightning_logs/version_*/checkpoints/*.ckpt | head -n 1)
python3 -m piper_tts.train.export_onnx --checkpoint "$LATEST_CKPT" --output-file "$OUT_DIR/jarvis.onnx"

echo ""
echo "✅ ГОТОВО! Файлы сохранены в:"
echo "   $OUT_DIR/jarvis.onnx"
echo "   $OUT_DIR/jarvis.onnx.json"
echo "Скопируй их в ~/.local/share/ecosync/piper/ на ноутбуке и перезапусти EcoSync!"
