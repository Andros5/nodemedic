# ADR 0003: Terraform installs only Argo CD; Argo CD owns every workload

Status: accepted (v1.0, December 2026)

## Context

Two tools reconciling the same objects (Terraform `helm_release` and a GitOps controller) fight each other and hide drift.

## Decision

Terraform's last act is to install Argo CD and one root Application (a tiny local chart, because `kubernetes_manifest` needs the Application CRD at plan time). The root app renders `deploy/apps`, an app-of-apps with sync waves: wave 0 CRDs and kube-prometheus-stack, wave 1 rules/dashboards and the inference service, wave 2 NodeMedic. A Lua health check for `Application` makes the waves wait for health.

## Consequences

- One owner per object: Terraform for infrastructure lifecycle, Git for workloads.
- CI deploys the PR's commit SHA through the same path, so what is tested is what ships.
- A private repo needs a read token (`github_token` variable).

## Alternatives considered

A `helm_release` per chart from Terraform; plain `kubectl apply` scripts.
