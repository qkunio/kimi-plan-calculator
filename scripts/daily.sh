#!/usr/bin/env bash
# Run serially because both models share quota counters and rotating OAuth tokens.
set -euo pipefail
mkdir -p out
case "${MODEL_SCOPE:-both}" in
  both) targets=(primary flash) ;;
  primary|flash) targets=("$MODEL_SCOPE") ;;
  *) exit 2 ;;
esac
if [[ $1 == send ]]; then
  if [[ ${SKIP_MEASURE:-false} != true ]]; then
    for target in "${targets[@]}"; do
      [[ -f out/$target.ready ]] || exit 1
    done
  fi
  exec python scripts/send_feishu.py --include-flash \
    --rotated-token-out out/rotated_feishu_refresh_token.txt \
    --identity "${FEISHU_IDENTITY:-auto}" "${@:2}"
fi
[[ $1 == measure ]] || exit 2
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
done
exit "$failed"
