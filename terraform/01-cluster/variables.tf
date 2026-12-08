variable "cluster_name" {
  description = "Name of the kind cluster (and the kubeconfig context kind-<name>)."
  type        = string
  default     = "nodemedic"
}

variable "profile" {
  description = "lite: control plane runs the system pods + 2 GPU workers (a 16 GB laptop). full: control plane, system worker and 3 GPU workers."
  type        = string
  default     = "lite"
  validation {
    condition     = contains(["lite", "full"], var.profile)
    error_message = "profile must be lite or full."
  }
}

variable "node_image" {
  description = "kindest/node image, pinned by digest (one minor behind kind's default)."
  type        = string
  default     = "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed"
}

variable "gpu_worker_cpus" {
  description = "docker update --cpus cap per worker, so a CPU fault on one node cannot slow the others. 0 disables it."
  type        = number
  default     = 2
}

variable "cgroupv1_compat" {
  description = "Only for hosts still on cgroup v1 with a restricted oom_score_adj (some cloud sandboxes). Leave false on WSL2, Codespaces and GitHub runners."
  type        = bool
  default     = false
}

variable "host_ports" {
  description = "NodePorts published on 127.0.0.1 through the control plane."
  type        = map(number)
  default = {
    grafana    = 30080
    argocd     = 30081
    copilot    = 30082
    prometheus = 30090
  }
}
