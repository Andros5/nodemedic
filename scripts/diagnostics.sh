#!/usr/bin/env bash
# Dump what you need to debug a failed run into one folder (used by CI on failure).
set -uo pipefail
out="${1:-diag}"
mkdir -p "$out"
kubectl get nodes -o wide --show-labels > "$out/nodes.txt" 2>&1
kubectl describe nodes > "$out/nodes-describe.txt" 2>&1
kubectl get pods -A -o wide > "$out/pods.txt" 2>&1
kubectl get events -A --sort-by=.lastTimestamp > "$out/events.txt" 2>&1
kubectl get noderemediations -o yaml > "$out/noderemediations.yaml" 2>&1
kubectl -n argocd get applications -o yaml > "$out/argocd-applications.yaml" 2>&1
kubectl -n nodemedic-chaos get configmap nodemedic-faults -o yaml > "$out/faults.yaml" 2>&1
for sel in component=controller component=agent component=copilot; do
  kubectl -n nodemedic logs -l "app.kubernetes.io/$sel" --all-containers --tail=2000 --prefix \
    > "$out/logs-${sel#component=}.txt" 2>&1
done
kubectl -n inference logs -l app.kubernetes.io/name=loadgen --tail=500 > "$out/logs-loadgen.txt" 2>&1
kubectl -n inference describe pods > "$out/inference-pods.txt" 2>&1
echo "diagnostics in $out/"
