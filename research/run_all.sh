#!/usr/bin/env bash
# Reproduces every number in docs/RESEARCH.md (about 5 minutes on 4 cores).
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m research.grid            > reports/grid_dev.log 2>&1
python3 -m research.walkforward     > reports/walkforward.txt 2>&1
python3 -m research.holdout         > reports/holdout.txt 2>&1
python3 -m research.ecb_robustness "${ECB_PARQUET:-raw_data/karmane/data.parquet}" > reports/ecb_robustness.txt 2>&1
python3 -m research.seasonality     > reports/seasonality.txt 2>&1
python3 -m research.ml              > reports/ml.txt 2>&1
echo "done - see reports/"
