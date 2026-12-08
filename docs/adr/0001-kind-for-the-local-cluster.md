# ADR 0001: kind for the local cluster

Status: accepted (v1.0, December 2026)

## Context

NodeMedic needs a multi-node Kubernetes cluster that runs on an 8 GB laptop, in a 4-core Codespace and on a GitHub Actions runner, and that behaves like upstream Kubernetes so that what is learned transfers to real fleets.

## Decision

Use kind (Kubernetes in Docker) with a pinned `kindest/node` image, created by Terraform through the `tehcyx/kind` provider. GPU workers are ordinary kind nodes labelled `nodemedic.io/gpu=true` and tainted `nodemedic.io/gpu=true:NoSchedule`, like a real GPU pool.

## Consequences

- Upstream kubeadm Kubernetes, the same one Kubernetes' own CI uses; multi-node is a config file.
- Nodes share the host kernel and CPUs: `/proc/pressure` is VM-wide and one busy node slows the others. The agent reads the node container's own cgroup, and Terraform caps each GPU worker with `docker update --cpus`.
- Each node has its own network namespace, so `tc netem` on one node's `eth0` stays local.
- On hosts still on cgroup v1 the kubelet and containerd need compatibility settings (`cgroupv1_compat` variable).

## Alternatives considered

k3d (k3s diverges from upstream: different datastore, bundled components); minikube (heavier and slower for several nodes).
