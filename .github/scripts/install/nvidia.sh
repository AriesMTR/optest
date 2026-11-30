#!/usr/bin/env bash
set -euo pipefail

# Install Transformer Engine for FlagTrain on NVIDIA hardware.
# Only runs when REPOSITORY_NAME is FlagTrain.

if [[ "${REPOSITORY_NAME:-}" != "FlagTrain" ]]; then
  echo "Skipping Transformer Engine installation (not FlagTrain)"
  exit 0
fi

echo "Installing Transformer Engine for FlagTrain..."

# Install transformer-engine from PyPI with CUDA 12.x support
pip install transformer-engine[pytorch] --no-cache-dir

echo "Transformer Engine installed successfully"
