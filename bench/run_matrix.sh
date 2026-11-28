#!/usr/bin/env bash
# Reproduce a benchmark batch with the calibrated harness.
# Usage (from repo root):  PY=/path/to/python bash bench/run_matrix.sh <out_dir> [baseline|cp1|cp2|cp3|cp4|final]
# Logs (*.log contain borrower PII from the original code) are written to $LOGDIR, never into bench/.
set -u
OUT=${1:?out dir}; SET=${2:-baseline}; PY=${PY:-python}; LOGDIR=${LOGDIR:-${TMPDIR:-/tmp}/voiz-bench-logs}
mkdir -p "$OUT" "$LOGDIR"; export PYTHONDONTWRITEBYTECODE=1
run() { name=$1; shift; echo "### $name: python -m sim.run_campaign $*" > "$OUT/$name.txt"; t0=$SECONDS
  "$PY" bench/tools/run_hires.py sim.run_campaign --log "$LOGDIR/$name.log" --json "$OUT/$name.json" "$@" >> "$OUT/$name.txt" 2>&1
  L="$LOGDIR/$name.log"
  echo "wall=$((SECONDS-t0))s worker_unhandled_errors=$(grep -c 'unhandled error' "$L")" >> "$OUT/$name.txt"
  # CP3+ log events (0 / empty on older code)
  echo "max_channels_in_use=$(grep -o 'channels_in_use=[0-9]*' "$L" | cut -d= -f2 | sort -n | tail -1)"        "max_starts_in_window=$(grep -o 'starts_in_window=[0-9]*' "$L" | cut -d= -f2 | sort -n | tail -1)"        "vendor_rejected_events=$(grep -c 'event=vendor_rejected' "$L")"        "channels_held_for_reconciliation=$(grep -c 'event=channel_held_for_reconciliation' "$L")"        "claim_rejected=$(grep -c 'event=claim_rejected' "$L")"        "compliance_deferred=$(grep -c 'event=compliance_deferred' "$L")"        "call_timeouts=$(grep -c 'event=call_timeout' "$L")" >> "$OUT/$name.txt"; }
case $SET in
  baseline)
    run default_s7 --seed 7; run default_s11 --seed 11; run default_s7_rep2 --seed 7
    run replicas3_s7 --replicas 3 --seed 7; run replicas1_s7 --replicas 1 --seed 7
    run hang005_s11 --hang-rate 0.05 --seed 11; run hang0_s7 --hang-rate 0 --seed 7; run hang0_s11 --hang-rate 0 --seed 11
    run conc120_s7 --concurrency 120 --seed 7; run conc120_hang0_s7 --concurrency 120 --hang-rate 0 --seed 7
    run conc20_hang0_s7 --concurrency 20 --hang-rate 0 --seed 7 ;;
  cp1)
    run default_s7 --seed 7; run default_s11 --seed 11; run hang005_s11 --hang-rate 0.05 --seed 11 ;;
  cp2)
    run default_s7 --seed 7; run default_s11 --seed 11; run replicas3_s7 --replicas 3 --seed 7
    run hang005_s11 --hang-rate 0.05 --seed 11; run hang0_s7 --hang-rate 0 --seed 7 ;;
  cp4)
    run default_s7 --seed 7; run default_s11 --seed 11 ;;
  final)
    run default_s7 --seed 7; run default_s7_rep2 --seed 7; run default_s11 --seed 11; run default_s11_rep2 --seed 11
    run replicas3_s7 --replicas 3 --seed 7; run hang005_s11 --hang-rate 0.05 --seed 11
    run conc120_s7 --concurrency 120 --seed 7; run conc20_s7 --concurrency 20 --seed 7
    run hang0_s7 --hang-rate 0 --seed 7; run conc20_hang0_s7 --concurrency 20 --hang-rate 0 --seed 7
    run conc120_hang0_s7 --concurrency 120 --hang-rate 0 --seed 7 ;;
  cp3)
    run default_s7 --seed 7; run default_s11 --seed 11; run replicas3_s7 --replicas 3 --seed 7
    run hang005_s11 --hang-rate 0.05 --seed 11; run conc120_s7 --concurrency 120 --seed 7 ;;
esac
