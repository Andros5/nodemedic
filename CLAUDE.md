# NodeMedic: notes for coding agents

A self-healing GPU cluster simulator on kind. Read `docs/architecture.md` first.

## Commands
- `uv sync --all-groups` once; `make test` (unit + property), `make lint` (Python + charts,
  Terraform, promtool, hadolint), `make up` / `make down` (lite profile; `PROFILE=full`).
- `make e2e` needs a running cluster; `make demo`, `make demo-reset`, `make status`.
- Dashboards are generated: edit `scripts/gen_dashboards.py`, then run it. CI fails if the
  JSON in `deploy/platform/dashboards` is stale.

## Rules
- Everything in the repo is in English (code, docs, commits).
- `controller/decide.py` and `controller/state_machine.py` stay pure and fully typed
  (mypy strict); all I/O goes through `KubePort`. Keep their branch coverage >= 90%.
- The copilot never writes to the cluster and has no RBAC on `nodemedic-chaos` (the ground
  truth). Do not widen its ClusterRole.
- Every alert in `deploy/platform/rules` needs a promtool test in `tests/rules` and a
  section in `docs/runbook.md`.
- Never force anything: drains use the Eviction API, failures go to a human (Failed,
  Quarantined), not to a retry loop.
- Conventional, imperative commit messages; one PR per change, CI green before merge.
