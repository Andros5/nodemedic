locals {
  gpu_count = var.profile == "full" ? 3 : 2

  gpu_taint_patch = yamlencode({
    kind = "JoinConfiguration"
    nodeRegistration = {
      taints = [{ key = "nodemedic.io/gpu", value = "true", effect = "NoSchedule" }]
    }
  })

  # In lite, the control plane also runs the system components: no NoSchedule taint.
  control_plane_patch = var.profile == "lite" ? yamlencode({
    kind             = "InitConfiguration"
    nodeRegistration = { taints = [] }
  }) : yamlencode({ kind = "InitConfiguration" })

  compat_patches = var.cgroupv1_compat ? [
    yamlencode({ kind = "KubeletConfiguration", failCgroupV1 = false }),
    yamlencode({ kind = "KubeProxyConfiguration", oomScoreAdj = 0 }),
  ] : []

  containerd_patches = var.cgroupv1_compat ? [
    "[plugins.\"io.containerd.cri.v1.runtime\"]\n  restrict_oom_score_adj = true\n",
  ] : []

  system_labels = { "nodemedic.io/pool" = "system" }

  gpu_workers = [
    for i in range(local.gpu_count) : {
      labels = {
        "nodemedic.io/pool"  = "gpu"
        "nodemedic.io/gpu"   = "true"
        "nodemedic.io/alias" = "gpu-${i + 1}"
      }
    }
  ]
}

resource "kind_cluster" "this" {
  name           = var.cluster_name
  node_image     = var.node_image
  wait_for_ready = true

  kind_config {
    kind                      = "Cluster"
    api_version               = "kind.x-k8s.io/v1alpha4"
    containerd_config_patches = local.containerd_patches

    node {
      role                   = "control-plane"
      labels                 = var.profile == "lite" ? local.system_labels : {}
      kubeadm_config_patches = concat([local.control_plane_patch], local.compat_patches)

      dynamic "extra_port_mappings" {
        for_each = var.host_ports
        content {
          container_port = extra_port_mappings.value
          host_port      = extra_port_mappings.value
          listen_address = "127.0.0.1"
          protocol       = "TCP"
        }
      }
    }

    dynamic "node" {
      for_each = var.profile == "full" ? [1] : []
      content {
        role                   = "worker"
        labels                 = local.system_labels
        kubeadm_config_patches = local.compat_patches
      }
    }

    dynamic "node" {
      for_each = local.gpu_workers
      content {
        role                   = "worker"
        labels                 = node.value.labels
        kubeadm_config_patches = concat([local.gpu_taint_patch], local.compat_patches)
      }
    }
  }
}

# Nodes share the host CPUs; capping each worker keeps a CPU fault local to its node.
resource "terraform_data" "cpu_caps" {
  count            = var.gpu_worker_cpus > 0 ? 1 : 0
  triggers_replace = [kind_cluster.this.id, var.gpu_worker_cpus]

  provisioner "local-exec" {
    # bash on every host: Terraform defaults to cmd.exe on Windows (Git Bash provides bash).
    interpreter = ["bash", "-c"]
    command     = <<-EOT
      for n in $(docker ps --filter "label=io.x-k8s.kind.cluster=${var.cluster_name}" \
                  --filter "label=io.x-k8s.kind.role=worker" --format '{{.Names}}'); do
        docker update --cpus ${var.gpu_worker_cpus} "$n" >/dev/null
      done
    EOT
  }
}
