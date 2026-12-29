#!/usr/bin/env bash
set -euo pipefail

# Registers system-wide EcoSync hotkeys in Linux Mint (Cinnamon) without removing existing shortcuts.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLI="python3 $SCRIPT_DIR/ecosync_hotkey.py"

if ! command -v gsettings >/dev/null 2>&1 || ! command -v dconf >/dev/null 2>&1; then
  echo "Ошибка: не найдены gsettings/dconf (нужен Linux Mint Cinnamon)."
  exit 1
fi

SCHEMA="org.cinnamon.desktop.keybindings"
BASE_PATH="/org/cinnamon/desktop/keybindings/custom-keybindings"

declare -A KEYS=(
  ["ecosync-play"]="EcoSync: Пауза / Играть|<Super><Alt>space|$CLI play_pause"
  ["ecosync-next"]="EcoSync: Следующий трек|<Super><Alt>Right|$CLI next"
  ["ecosync-prev"]="EcoSync: Предыдущий трек|<Super><Alt>Left|$CLI previous"
  ["ecosync-vol-up"]="EcoSync: Громкость +5%|<Super><Alt>Up|$CLI vol_up"
  ["ecosync-vol-down"]="EcoSync: Громкость -5%|<Super><Alt>Down|$CLI vol_down"
  ["ecosync-mute"]="EcoSync: Mute|<Super><Alt>m|$CLI mute"
  ["ecosync-to-phone"]="EcoSync: На телефон (плеер + наушники)|<Super><Alt>p|$CLI handoff_phone"
  ["ecosync-to-pc"]="EcoSync: На ПК (плеер + наушники)|<Super><Alt>c|$CLI handoff_pc"
  ["ecosync-bt-swap"]="EcoSync: Перекинуть только наушники (ПК <-> Телефон)|<Super><Alt>s|$CLI bt_swap"
  ["ecosync-bt"]="EcoSync: Подкл/Откл наушники|<Super><Alt>h|$CLI bt_toggle"
)

CURRENT_LIST="$(gsettings get "$SCHEMA" custom-list)"

for id in "${!KEYS[@]}"; do
  IFS="|" read -r name binding cmd <<< "${KEYS[$id]}"
  dconf write "$BASE_PATH/$id/name" "'$name'"
  dconf write "$BASE_PATH/$id/command" "'$cmd'"
  dconf write "$BASE_PATH/$id/binding" "['$binding']"

  if [[ "$CURRENT_LIST" != *"'$id'"* ]]; then
    if [[ "$CURRENT_LIST" == "@as []" || "$CURRENT_LIST" == "[]" ]]; then
      CURRENT_LIST="['$id']"
    else
      CURRENT_LIST="${CURRENT_LIST%]*}, '$id']"
    fi
  fi
done

gsettings set "$SCHEMA" custom-list "$CURRENT_LIST"

echo "=== Глобальные горячие клавиши EcoSync установлены в Linux Mint ==="
echo "  Super + Alt + Space  -> Пауза / Играть"
echo "  Super + Alt + ← / →  -> Пред / След трек"
echo "  Super + Alt + ↑ / ↓  -> Громкость +5% / -5%"
echo "  Super + Alt + M      -> Mute"
echo "  Super + Alt + P      -> Перекинуть плеер и наушники на телефон"
echo "  Super + Alt + C      -> Перекинуть плеер и наушники на ПК"
echo "  Super + Alt + S      -> Перекинуть ТОЛЬКО наушники (ПК <-> Телефон)"
echo "  Super + Alt + H      -> Подкл / Откл наушники"
echo "(Их можно в любой момент поменять в «Клавиатура → Комбинации клавиш → Дополнительные комбинации».)"
