# NodeMedic: one entry point for the laptop (lite), Codespaces/CI (full) and the sandbox.
# Native make on Windows cannot resolve /bin/bash; run it from Git Bash, whose bash is on PATH.
ifeq ($(OS),Windows_NT)
SHELL := bash
else
SHELL := /bin/bash
endif
.DEFAULT_GOAL := help

PROFILE   ?= lite
CLUSTER   ?= nodemedic
IMAGE     ?= nodemedic:dev
LLM_IMAGE ?= nodemedic-llm:dev
TF_VARS   ?=
KUBECONFIG_PATH := $(CURDIR)/terraform/01-cluster/nodemedic-config
export KUBECONFIG := $(KUBECONFIG_PATH)
UV ?= uv

.PHONY: help
help: ## Show the targets
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n",$$1,$$2}'

# ---------------------------------------------------------------- dev loop
.PHONY: sync lint test fmt
sync: ## Install the Python environment
	$(UV) sync --all-groups

lint: ## ruff, mypy, helm lint, terraform fmt/validate, promtool, kubeconform
	$(UV) run ruff check src tests eval
	$(UV) run ruff format --check src tests eval
	$(UV) run mypy src
	./scripts/lint-k8s.sh

fmt: ## Auto-format
	$(UV) run ruff check --fix src tests eval
	$(UV) run ruff format src tests eval
	terraform fmt -recursive terraform

test: ## Unit and property tests with coverage
	$(UV) run pytest

# ---------------------------------------------------------------- cluster
.PHONY: images cluster bootstrap up down
images: ## Build the images and load them into kind
	docker build -t $(IMAGE) .
	docker build -t $(LLM_IMAGE) images/llm-server
	-kind load docker-image $(IMAGE) $(LLM_IMAGE) --name $(CLUSTER)

cluster: ## Terraform stack 1: the kind cluster
	terraform -chdir=terraform/01-cluster init -input=false
	terraform -chdir=terraform/01-cluster apply -input=false -auto-approve -var profile=$(PROFILE) $(TF_VARS)

bootstrap: ## Terraform stack 2: Argo CD and the root app
	terraform -chdir=terraform/02-bootstrap init -input=false
	terraform -chdir=terraform/02-bootstrap apply -input=false -auto-approve -var profile=$(PROFILE) $(TF_VARS)

up: cluster images bootstrap ## Cluster + images + GitOps, then wait for the apps
	./scripts/wait-ready.sh

down: ## Destroy everything (both stacks)
	-terraform -chdir=terraform/02-bootstrap destroy -input=false -auto-approve -var profile=$(PROFILE) $(TF_VARS)
	terraform -chdir=terraform/01-cluster destroy -input=false -auto-approve -var profile=$(PROFILE) $(TF_VARS)

# ---------------------------------------------------------------- demo
.PHONY: demo demo-reset status
demo: ## Inject a fatal Xid on gpu-2 and follow the remediation
	$(UV) run nodemedic chaos inject --node gpu-2 --fault xid-79
	kubectl get noderemediations -w

demo-reset: ## Clear every fault, reset nodes, uncordon, delete remediations
	./scripts/demo-reset.sh

status: ## Nodes, remediations and the active faults
	kubectl get nodes -L nodemedic.io/alias,nodemedic.io/quarantined
	kubectl get noderemediations
	$(UV) run nodemedic chaos list

# ---------------------------------------------------------------- evaluation
.PHONY: e2e campaign report
e2e: ## End-to-end tests against the running cluster
	$(UV) run pytest tests/e2e -m e2e -p no:cacheprovider --no-cov -v

campaign: ## Run the fault campaign (N faults, default 50)
	$(UV) run nodemedic chaos campaign run --count $${N:-50} --name $${NAME:-campaign-v1}

report: ## Turn the campaign ledger + Prometheus into eval/reports/<name>.md
	$(UV) run python eval/analyze.py --name $${NAME:-campaign-v1}
