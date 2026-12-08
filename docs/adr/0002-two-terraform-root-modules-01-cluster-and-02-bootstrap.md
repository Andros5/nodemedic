# ADR 0002: Two Terraform root modules: 01-cluster and 02-bootstrap

Status: accepted (v1.0, December 2026)

## Context

The Helm and Kubernetes providers need a kubeconfig that only exists after the cluster is created. Configuring a provider from a resource created in the same state is a known Terraform anti-pattern: plans fail or silently use stale values when the cluster is replaced.

## Decision

Split the infrastructure into two root modules. `terraform/01-cluster` creates the kind cluster and caps worker CPUs. `terraform/02-bootstrap` reads the kubeconfig path through `terraform_remote_state` and installs Argo CD plus the root Application.

## Consequences

- Each stack plans cleanly from scratch; `make down` destroys them in reverse order.
- Two state files to keep side by side (local backend; fine for a lab).

## Alternatives considered

One module with providers wired to `kind_cluster` outputs; `-target` two-phase applies.
