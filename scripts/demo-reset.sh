#!/usr/bin/env bash
# Return the demo cluster to a clean state: no faults, every GPU node reset, released and
# uncordoned, remediation history deleted (so backoff and repeat-offender counters restart).
set -euo pipefail
NM="${NM:-uv run nodemedic}"

$NM chaos campaign restore-policy
$NM chaos clear
for node in $(kubectl get nodes -l nodemedic.io/gpu=true -o jsonpath='{.items[*].metadata.name}'); do
  $NM ops reset --node "$node"
done
sleep 30
for node in $(kubectl get nodes -l nodemedic.io/gpu=true -o jsonpath='{.items[*].metadata.name}'); do
  $NM ops release --node "$node"
done
kubectl delete noderemediations --all --wait=false
kubectl -n tenant-batch delete pods --all --ignore-not-found --wait=false
echo "demo reset done"
