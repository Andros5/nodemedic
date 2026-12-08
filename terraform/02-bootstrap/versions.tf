terraform {
  required_version = ">= 1.9"
  required_providers {
    helm = {
      source  = "hashicorp/helm"
      version = "3.3.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "3.6.0"
    }
  }
}

# Stack 1 writes its state locally; this stack reads the kubeconfig path from it, so the two
# stacks can be applied and destroyed separately (ADR 0002).
data "terraform_remote_state" "cluster" {
  backend = "local"
  config = {
    path = "${path.module}/../01-cluster/terraform.tfstate"
  }
}

locals {
  kubeconfig = data.terraform_remote_state.cluster.outputs.kubeconfig_path
  context    = data.terraform_remote_state.cluster.outputs.kube_context
}

provider "kubernetes" {
  config_path    = local.kubeconfig
  config_context = local.context
}

provider "helm" {
  kubernetes = {
    config_path    = local.kubeconfig
    config_context = local.context
  }
}
