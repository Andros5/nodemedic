#!/usr/bin/env bash
# Wait until Argo CD reports every application Synced/Healthy and the workloads are up.
set -euo pipefail
TIMEOUT="${TIMEOUT:-900}"
deadline=$(( $(date +%s) + TIMEOUT ))

echo "waiting for Argo CD applications (timeout ${TIMEOUT}s)"
while :; do
  rows=$(kubectl -n argocd get applications.argoproj.io \
    -o jsonpath='{range .items[*]}{.metadata.name}={.status.sync.status}/{.status.health.status}{"\n"}{end}' 2>/dev/null || true)
  if [[ -n "$rows" ]] && ! grep -qv '=Synced/Healthy$' <<<"$rows"; then
    echo "$rows"; break
  fi
  if (( $(date +%s) > deadline )); then
    echo "timed out; current state:"; echo "$rows"; exit 1
  fi
  sleep 10
done
kubectl -n nodemedic rollout status deploy/nodemedic-controller --timeout=300s
kubectl -n nodemedic rollout status ds/nodemedic-agent --timeout=300s
kubectl -n inference rollout status deploy/llm-server --timeout=600s
echo "NodeMedic is up"
