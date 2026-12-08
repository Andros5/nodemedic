"""Names that the agent, the controller, the chaos CLI and the copilot must agree on."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "nodemedic.io"

# Namespaces
SYSTEM_NAMESPACE: Final = "nodemedic"
CHAOS_NAMESPACE: Final = "nodemedic-chaos"
INFERENCE_NAMESPACE: Final = "inference"

# Node labels
LABEL_GPU: Final = f"{DOMAIN}/gpu"
LABEL_POOL: Final = f"{DOMAIN}/pool"
LABEL_ALIAS: Final = f"{DOMAIN}/alias"
LABEL_QUARANTINED: Final = f"{DOMAIN}/quarantined"
LABEL_CONTROL_PLANE: Final = "node-role.kubernetes.io/control-plane"

# Node annotations used for the reset handshake (decision 7: the API server is the only bus)
ANN_RESET_REQUEST: Final = f"{DOMAIN}/reset-request"
ANN_RESET_ACK: Final = f"{DOMAIN}/reset-ack"
ANN_LAST_RESET_AT: Final = f"{DOMAIN}/last-reset-at"
ANN_CHECKS_PASSED: Final = f"{DOMAIN}/checks-passed"

# Chaos ground truth (the copilot has no RBAC on this namespace)
FAULTS_CONFIGMAP: Final = "nodemedic-faults"
LABEL_CHAOS: Final = f"{DOMAIN}/chaos"

# Policy
POLICY_CONFIGMAP: Final = "nodemedic-policy"

# CRD
CRD_GROUP: Final = DOMAIN
CRD_VERSION: Final = "v1alpha1"
CRD_PLURAL: Final = "noderemediations"
CRD_KIND: Final = "NodeRemediation"

# Ports
AGENT_METRICS_PORT: Final = 9400
AGENT_COLLECTIVE_PORT: Final = 9471
CONTROLLER_METRICS_PORT: Final = 9402
COPILOT_PORT: Final = 8080
LOADGEN_METRICS_PORT: Final = 9403

# GPU simulation
GPUS_PER_NODE: Final = 8
GPU_MODEL: Final = "SIM-H100"
