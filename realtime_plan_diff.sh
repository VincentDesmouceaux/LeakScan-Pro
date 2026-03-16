#!/usr/bin/env bash
set -euo pipefail
OUT="${1:-$HOME/Desktop/plan_diff_out}"
MIN_AREA="${2:-800}"
GIF="${3:-1}"

mkdir -p "$OUT" "$HOME/plan_diff/rt/input"
REF="$HOME/plan_diff/rt/input/ref.png"
MAP="$HOME/plan_diff/rt/input/maps.png"

hash_file() { [ -f "$1" ] && /sbin/md5 -q "$1" 2>/dev/null || echo "NA"; }

last_ref=""; last_map=""
echo "[*] Watch: $REF & $MAP -> $OUT"

while :; do
  cur_ref="$(hash_file "$REF")"
  cur_map="$(hash_file "$MAP")"
  if [[ "$cur_ref" != "$last_ref" || "$cur_map" != "$last_map" ]]; then
    if [[ -f "$REF" && -f "$MAP" ]]; then
      ts="$(date +%Y%m%d_%H%M%S)"
      out_dir="$OUT/$ts"
      mkdir -p "$out_dir"
      args=( --ref "$REF" --map "$MAP" --out "$out_dir" --min-area "$MIN_AREA" )
      [[ "$GIF" == "1" ]] && args+=( --gif ) || args+=( --no-gif )
      echo "[*] Diff @ $ts → $out_dir"
      python ./plan_diff.py "${args[@]}" || echo "[!] plan_diff.py a échoué"
      cp -f "$out_dir"/00_overlay_boxes.png "$OUT"/last_overlay.png 2>/dev/null || true
      cp -f "$out_dir"/full_flip.gif "$OUT"/last_flip.gif 2>/dev/null || true
    fi
    last_ref="$cur_ref"; last_map="$cur_map"
  fi
  sleep 1
done
