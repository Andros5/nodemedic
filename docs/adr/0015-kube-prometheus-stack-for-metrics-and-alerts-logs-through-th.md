# ADR 0015: kube-prometheus-stack for metrics and alerts; logs through the API

Status: accepted (v1.0, December 2026)

## Context

The project needs metrics, alerting rules, Alertmanager routing to the copilot and dashboards provisioned from Git.

## Decision

Use kube-prometheus-stack (Prometheus Operator, Alertmanager, Grafana, kube-state-metrics, node-exporter) with PodMonitors, PrometheusRules from `deploy/platform/rules` and dashboards from ConfigMaps through the Grafana sidecar. Retention 24 h (6 h on the laptop). The copilot reads logs through the Kubernetes API.

## Consequences

- Standard operator stack; every alert is unit-tested with promtool.
- No log store: logs older than the pods are gone. Loki is future work.

## Alternatives considered

Loki plus a log agent (a stateful store for little demo value); a hand-rolled Prometheus.
