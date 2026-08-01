# Notebooks

User-facing exploration and experiments. Things to do here:

- One-off analysis (look at a checkpoint, plot a metric, sanity-check data).
- Sketch ideas before promoting them to `src/{{package_name}}/`.

Things **not** to do here:

- Production training/eval logic — that goes in `src/`, called from `scripts/`.
- Long-running jobs — use `launch/local.sh` or `launch/slurm.sh`.
