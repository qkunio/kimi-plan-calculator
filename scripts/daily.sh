#!/usr/bin/env bash
# Run serially because both models share quota counters and rotating OAuth tokens.
set -euo pipefail
mkdir -p out
case "${MODEL_SCOPE:-both}" in
  both) targets=(primary flash) ;;
  primary|flash) targets=("$MODEL_SCOPE") ;;
  *) exit 2 ;;
esac
failed=0
for target in "${targets[@]}"; do
  model=${KIMI_MODEL:-k3.1-pro}
  data=data
  chart=charts/latest_7d.png
  if [[ $target == flash ]]; then
    model=${KIMI_FLASH_MODEL:-k3.2-flash}
    data=data/k3.2-flash
    chart=charts/k3.2-flash_7d.png
  fi
  case "$1" in
    measure)
      token_file=out/rotated_kimi_refresh_token.txt
      if [[ -s $token_file ]]; then
        export KIMI_REFRESH_TOKEN="$(<"$token_file")"
      fi
      if kimi-plan-calculator measure --model "$model" --data-dir "$data" --chart-out "$chart" \
          --report-out "out/$target.md" --meta-out "out/$target.json" --rotated-token-out "$token_file"; then
        touch "out/$target.ready"
      else
        failed=1
      fi
      ;;
    send)
      if [[ ${SKIP_MEASURE:-false} != true && ! -f out/$target.ready ]]; then
        continue
      fi
      token_file=out/rotated_feishu_refresh_token.txt
      if [[ -s $token_file ]]; then
        export FEISHU_USER_REFRESH_TOKEN="$(<"$token_file")"
      fi
      python scripts/send_feishu.py --data-dir "$data" --chart-path "$chart" \
        --post-out "out/$target-card.json" --rotated-token-out "$token_file" \
        --identity "${FEISHU_IDENTITY:-auto}" "${@:2}" || failed=1
      ;;
    *) exit 2 ;;
  esac
done
exit "$failed"
