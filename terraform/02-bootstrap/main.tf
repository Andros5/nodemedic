resource "helm_release" "argocd" {
  name             = "argocd"
  namespace        = "argocd"
  create_namespace = true
  repository       = "https://argoproj.github.io/argo-helm"
  chart            = "argo-cd"
  version          = var.argocd_chart_version
  wait             = true
  timeout          = 600

  # Trimmed for a laptop: no Dex, no notifications, one replica of everything, HTTP UI.
  values = [yamlencode({
    global = {
      nodeSelector = { "nodemedic.io/pool" = "system" }
      tolerations = [{
        key      = "node-role.kubernetes.io/control-plane"
        operator = "Exists"
        effect   = "NoSchedule"
      }]
    }
    dex            = { enabled = false }
    notifications  = { enabled = false }
    applicationSet = { replicas = 1 }
    configs = {
      params = {
        "server.insecure"             = true
        "timeout.reconciliation"      = "60s"
        "controller.diff.server.side" = true
      }
      cm = {
        "admin.enabled"       = true
        "exec.enabled"        = false
        "statusbadge.enabled" = true
        # Argo CD stopped assessing Application health by default; without this the app-of-apps
        # sync waves would not wait for one wave to be healthy before starting the next.
        "resource.customizations.health.argoproj.io_Application" = <<-LUA
          hs = {}
          hs.status = "Progressing"
          hs.message = ""
          if obj.status ~= nil then
            if obj.status.health ~= nil then
              hs.status = obj.status.health.status
              if obj.status.health.message ~= nil then
                hs.message = obj.status.health.message
              end
            end
          end
          return hs
        LUA
      }
    }
    server = {
      service = {
        type          = "NodePort"
        nodePortHttp  = var.argocd_node_port
        nodePortHttps = var.argocd_node_port + 1000
      }
      resources = { requests = { cpu = "50m", memory = "128Mi" }, limits = { memory = "256Mi" } }
    }
    controller = {
      resources = { requests = { cpu = "100m", memory = "256Mi" }, limits = { memory = "768Mi" } }
    }
    repoServer = {
      resources = { requests = { cpu = "50m", memory = "128Mi" }, limits = { memory = "512Mi" } }
    }
    redis = {
      resources = { requests = { cpu = "20m", memory = "32Mi" }, limits = { memory = "128Mi" } }
    }
  })]
}

# Credentials for a private repository. Argo CD picks up any Secret with this label.
resource "kubernetes_secret_v1" "repo" {
  count = var.github_token == "" ? 0 : 1

  metadata {
    name      = "nodemedic-repo"
    namespace = "argocd"
    labels = {
      "argocd.argoproj.io/secret-type" = "repository"
    }
  }
  data = {
    type     = "git"
    url      = var.repo_url
    username = "x-access-token"
    password = var.github_token
  }
  depends_on = [helm_release.argocd]
}

# The root Application renders deploy/apps, which creates one Application per component.
# A local chart rather than kubernetes_manifest: the Application CRD does not exist at plan time.
resource "helm_release" "root" {
  name      = "nodemedic-root"
  namespace = "argocd"
  chart     = "${path.module}/root-app"
  wait      = false

  values = [yamlencode({
    repoURL        = var.repo_url
    targetRevision = var.target_revision
    apps = {
      profile         = var.profile
      repoURL         = var.repo_url
      targetRevision  = var.target_revision
      argocdNamespace = "argocd"
      image = {
        repository = var.image_repository
        tag        = var.image_tag
        pullPolicy = var.image_pull_policy
      }
      inference = {
        engine   = var.inference_engine
        loadRate = var.load_rate
        image    = { repository = var.llm_image_repository, tag = var.llm_image_tag }
      }
      copilot = {
        mode       = var.copilot_mode
        llmBaseUrl = var.copilot_llm_base_url
        llmModel   = var.copilot_llm_model
      }
    }
  })]
  depends_on = [helm_release.argocd, kubernetes_secret_v1.repo]
}
