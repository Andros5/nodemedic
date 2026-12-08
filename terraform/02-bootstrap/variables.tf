variable "profile" {
  description = "lite (laptop, 2 GPU workers) or full (Codespaces/CI, 3 GPU workers)."
  type        = string
  default     = "lite"
  validation {
    condition     = contains(["lite", "full"], var.profile)
    error_message = "profile must be lite or full."
  }
}

variable "argocd_chart_version" {
  description = "argo-cd Helm chart version (Argo CD v3.6)."
  type        = string
  default     = "10.20.4"
}

variable "repo_url" {
  description = "Git repository Argo CD syncs from."
  type        = string
  default     = "https://github.com/Andros5/nodemedic.git"
}

variable "target_revision" {
  description = "Branch, tag or commit SHA to deploy (CI passes the PR's SHA)."
  type        = string
  default     = "main"
}

variable "github_token" {
  description = "Read-only token for a private repo (fine-grained PAT, Contents: read). Empty for a public repo."
  type        = string
  default     = ""
  sensitive   = true
}

variable "image_repository" {
  type    = string
  default = "nodemedic"
}

variable "image_tag" {
  type    = string
  default = "dev"
}

variable "image_pull_policy" {
  type    = string
  default = "IfNotPresent"
}

variable "inference_engine" {
  description = "llamacpp (real 0.5B model) or stub (fake OpenAI server, no download)."
  type        = string
  default     = "llamacpp"
}

variable "llm_image_repository" {
  type    = string
  default = "nodemedic-llm"
}

variable "llm_image_tag" {
  type    = string
  default = "dev"
}

variable "copilot_mode" {
  description = "llm or baseline-only."
  type        = string
  default     = "llm"
}

variable "copilot_llm_base_url" {
  description = "OpenAI-compatible endpoint for the copilot (Ollama on the host by default)."
  type        = string
  default     = "http://host.docker.internal:11434/v1"
}

variable "copilot_llm_model" {
  type    = string
  default = "qwen3.5:2b"
}

variable "argocd_node_port" {
  type    = number
  default = 30081
}

variable "load_rate" {
  description = "Requests per second from the load generator (lower it on a two-CPU CI runner)."
  type        = number
  default     = 2
}
