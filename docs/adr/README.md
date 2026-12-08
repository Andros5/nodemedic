# Architecture decision records

Each record: context, decision, consequences, rejected alternatives.

- [ADR 0001: kind for the local cluster](0001-kind-for-the-local-cluster.md)
- [ADR 0002: Two Terraform root modules: 01-cluster and 02-bootstrap](0002-two-terraform-root-modules-01-cluster-and-02-bootstrap.md)
- [ADR 0003: Terraform installs only Argo CD; Argo CD owns every workload](0003-terraform-installs-only-argo-cd-argo-cd-owns-every-workload.md)
- [ADR 0004: Python and kopf for the controller](0004-python-and-kopf-for-the-controller.md)
- [ADR 0005: Remediation state lives in a NodeRemediation custom resource](0005-remediation-state-lives-in-a-noderemediation-custom-resource.md)
- [ADR 0006: The decision engine is a pure function](0006-the-decision-engine-is-a-pure-function.md)
- [ADR 0007: The API server is the only message bus](0007-the-api-server-is-the-only-message-bus.md)
- [ADR 0008: Drain through the Eviction API](0008-drain-through-the-eviction-api.md)
- [ADR 0009: A reset is simulated by the agent](0009-a-reset-is-simulated-by-the-agent.md)
- [ADR 0010: Ground truth is isolated by RBAC](0010-ground-truth-is-isolated-by-rbac.md)
- [ADR 0011: Evidence-pack copilot with a validator and a rule baseline](0011-evidence-pack-copilot-with-a-validator-and-a-rule-baseline.md)
- [ADR 0012: Every LLM call goes through the OpenAI-compatible API](0012-every-llm-call-goes-through-the-openai-compatible-api.md)
- [ADR 0013: llama.cpp server with the model baked into the image](0013-llamacpp-server-with-the-model-baked-into-the-image.md)
- [ADR 0014: One Python package and one image, several entrypoints](0014-one-python-package-and-one-image-several-entrypoints.md)
- [ADR 0015: kube-prometheus-stack for metrics and alerts; logs through the API](0015-kube-prometheus-stack-for-metrics-and-alerts-logs-through-th.md)
- [ADR 0016: The kill switch lives in a ConfigMap Argo CD does not revert](0016-the-kill-switch-lives-in-a-configmap-argo-cd-does-not-revert.md)
- [ADR 0017: The agent runs privileged on the node](0017-the-agent-runs-privileged-on-the-node.md)
- [ADR 0018: One incident per remediation, and episodes end at a recovery](0018-one-incident-per-remediation-and-episode-boundaries.md)
- [ADR 0019: The CI campaign replays evidence packs through the model afterwards](0019-the-ci-campaign-replays-evidence-packs-through-the-model.md)
