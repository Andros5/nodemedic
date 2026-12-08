#!/usr/bin/env bash
# Static checks for everything that is not Python: charts, manifests, Terraform, rules, Dockerfiles.
# A missing tool is skipped with a warning locally; CI sets LINT_STRICT=1 so it fails instead.
set -euo pipefail
cd "$(dirname "$0")/.."
STRICT="${LINT_STRICT:-0}"
K8S_VERSION="${K8S_VERSION:-1.36.0}"
fail=0

have() {
  if command -v "$1" >/dev/null 2>&1; then return 0; fi
  if [[ "$STRICT" == "1" ]]; then echo "missing tool: $1" >&2; fail=1; else echo "skip: $1 not installed"; fi
  return 1
}
step() { echo; echo "== $*"; }

if have helm; then
  step "helm lint + kubeconform"
  for chart in deploy/charts/*/ deploy/platform/ deploy/apps/ terraform/02-bootstrap/root-app/; do
    helm lint --quiet "$chart" || fail=1
    for values in "$chart"values-*.yaml; do
      [[ -e "$values" ]] || continue
      helm lint --quiet "$chart" -f "$values" || fail=1
    done
  done
  if have kubeconform; then
    for chart in deploy/charts/*/ deploy/platform/ deploy/apps/; do
      helm template ci "$chart" --namespace ci \
        | kubeconform -strict -summary -ignore-missing-schemas \
            -kubernetes-version "$K8S_VERSION" \
            -schema-location default \
            -schema-location 'deploy/schemas/{{ .ResourceKind }}{{ .KindSuffix }}.json' \
        || fail=1
    done
  fi
fi

if have terraform; then
  step "terraform fmt + validate"
  terraform fmt -check -recursive terraform || fail=1
  for stack in terraform/*/; do
    terraform -chdir="$stack" init -backend=false -input=false >/dev/null && terraform -chdir="$stack" validate || fail=1
  done
fi

if have tflint; then
  step "tflint"
  for stack in terraform/*/; do
    tflint --chdir="$stack" --minimum-failure-severity=warning || fail=1
  done
fi

if have promtool; then
  step "promtool"
  promtool check rules deploy/platform/rules/*.yaml || fail=1
  promtool test rules tests/rules/*.yaml || fail=1
fi

if have hadolint; then
  step "hadolint"
  hadolint Dockerfile images/*/Dockerfile || fail=1
fi

exit "$fail"
