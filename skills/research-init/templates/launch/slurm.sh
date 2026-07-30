#!/usr/bin/env bash
#SBATCH --job-name={{project_name}}
#SBATCH --output=logs/%x-%j.out
#SBATCH --error=logs/%x-%j.err
#SBATCH --time=01:00:00
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
# #SBATCH --partition=<partition>        # your cluster's GPU partition
# #SBATCH -A <account>                   # your cluster's billing account, if required

set -euo pipefail
cd "$SLURM_SUBMIT_DIR"
mkdir -p logs

# module load <cuda-module>              # if your site uses environment modules

# This is a generic starting point with placeholders, not a site-configured
# script. research-compute holds the canonical, up-to-date version (partitions,
# accounts, module loads, storage paths, submission discipline) — defer to it
# before submitting anything beyond a local smoke test.
srun pixi run python scripts/train.py "$@"
