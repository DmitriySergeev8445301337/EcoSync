#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SDK_ROOT="${ANDROID_HOME:-$HOME/android-sdk}"
GRADLE_VER="8.7"
GRADLE_DIR="$SDK_ROOT/gradle-$GRADLE_VER"
CMDLINE_ZIP="$SDK_ROOT/cmdline-tools.zip"

echo "=== EcoSync Android APK Builder ==="

# 1. Ensure JDK 17 (javac) is available
if [ -d "/usr/lib/jvm/java-17-openjdk-amd64" ]; then
  export JAVA_HOME="/usr/lib/jvm/java-17-openjdk-amd64"
  export PATH="$JAVA_HOME/bin:$PATH"
fi

if ! command -v javac >/dev/null 2>&1; then
  echo "Ошибка: не найден JDK (javac). Установи его командой:"
  echo "  sudo apt update && sudo apt install -y openjdk-17-jdk wget unzip"
  exit 1
fi

mkdir -p "$SDK_ROOT"

# 2. Download Android Command-Line Tools if missing
if [ ! -x "$SDK_ROOT/cmdline-tools/latest/bin/sdkmanager" ]; then
  echo "[1/4] Скачиваю Android Command-Line Tools..."
  wget -q --show-progress -O "$CMDLINE_ZIP" \
    "https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip"
  rm -rf "$SDK_ROOT/cmdline-tools"
  mkdir -p "$SDK_ROOT/cmdline-tools"
  unzip -q "$CMDLINE_ZIP" -d "$SDK_ROOT/cmdline-tools"
  mv "$SDK_ROOT/cmdline-tools/cmdline-tools" "$SDK_ROOT/cmdline-tools/latest"
  rm -f "$CMDLINE_ZIP"
fi

export ANDROID_HOME="$SDK_ROOT"
export ANDROID_SDK_ROOT="$SDK_ROOT"
export PATH="$SDK_ROOT/cmdline-tools/latest/bin:$SDK_ROOT/platform-tools:$PATH"

# 3. Accept licenses & install Android 34 SDK + Build Tools
if [ ! -d "$SDK_ROOT/platforms/android-34" ] || [ ! -d "$SDK_ROOT/build-tools/34.0.0" ]; then
  echo "[2/4] Устанавливаю Android SDK 34 и build-tools..."
  yes | sdkmanager --licenses >/dev/null 2>&1 || true
  sdkmanager "platform-tools" "platforms;android-34" "build-tools;34.0.0"
fi

# 4. Download Gradle 8.7 if missing
if [ ! -x "$GRADLE_DIR/bin/gradle" ]; then
  echo "[3/4] Скачиваю Gradle $GRADLE_VER..."
  wget -q --show-progress -O "$SDK_ROOT/gradle.zip" \
    "https://services.gradle.org/distributions/gradle-${GRADLE_VER}-bin.zip"
  unzip -q "$SDK_ROOT/gradle.zip" -d "$SDK_ROOT"
  rm -f "$SDK_ROOT/gradle.zip"
fi

# 5. Write local.properties and build APK
echo "sdk.dir=$SDK_ROOT" > "$SCRIPT_DIR/local.properties"

echo "[4/4] Собираю EcoSync APK..."
cd "$SCRIPT_DIR"
"$GRADLE_DIR/bin/gradle" assembleDebug

APK_SRC="$SCRIPT_DIR/app/build/outputs/apk/debug/app-debug.apk"
APK_OUT="$SCRIPT_DIR/../EcoSync-debug.apk"
cp "$APK_SRC" "$APK_OUT"

echo ""
echo "=== ГОТОВО! ==="
echo "APK сохранён сюда: $APK_OUT"
echo "Можешь перекинуть его на телефон прямо через веб-панель EcoSync или по USB (adb install $APK_OUT)."
