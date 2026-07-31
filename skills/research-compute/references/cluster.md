# Site compute reference — UNFILLED PLACEHOLDER

> **THIS FILE IS AN UNFILLED TEMPLATE.** No site-specific values have been
> entered below. `research-compute` treats the presence of this marker as "no
> site details resolved" and falls back to asking the user, per the
> resolution order in `../SKILL.md`. Once filled in — here or in a
> project-local override such as `docs/cluster.md` — remove this marker.

## Scheduler and version

<!-- e.g. Slurm 23.x, PBS Pro, LSF. Leave blank until filled in. -->

## Partitions / queues

<!-- Names, intended use of each (debug vs. production), walltime limits. -->

## Account or project code

<!-- Flags such as -A/--account, and which account to use for which kind of job. -->

## GPU types available

<!-- Per-partition GPU model, count per node, and how to request a specific type. -->

## Module loads / environment activation

<!-- module load / conda / venv / container commands needed before a job runs. -->

## Storage paths

- Data:
- Checkpoints:
- Logs:

## Fairshare / quota tooling

<!-- Commands or dashboards for checking priority, usage, and remaining quota. -->

## Submission and monitoring commands

<!-- Site-specific wrappers or conventions layered on top of the scheduler's
     own submit/queue/cancel commands, if any. -->

## Site quirks

<!-- Anything that would surprise someone new to this site: login-node
     restrictions, home-directory quotas, required SSH multiplexing, Duo/2FA,
     naming conventions for job scripts, etc. -->
