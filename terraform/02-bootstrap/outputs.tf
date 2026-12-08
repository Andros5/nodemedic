output "argocd_url" {
  value = "http://localhost:${var.argocd_node_port}"
}

output "argocd_admin_password_command" {
  value = "kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d"
}

output "grafana_url" {
  value = "http://localhost:30080 (admin / nodemedic, anonymous viewer on)"
}

output "copilot_url" {
  value = "http://localhost:30082/incidents"
}
