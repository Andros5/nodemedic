{{- define "apps.source" -}}
repoURL: {{ .Values.repoURL }}
targetRevision: {{ .Values.targetRevision }}
{{- end }}

{{- define "apps.meta" -}}
namespace: {{ .root.Values.argocdNamespace }}
annotations:
  argocd.argoproj.io/sync-wave: {{ .wave | quote }}
finalizers:
  - resources-finalizer.argocd.argoproj.io
labels:
  app.kubernetes.io/part-of: nodemedic
{{- end }}

{{- define "apps.sync" -}}
syncPolicy:
  {{- toYaml .Values.syncPolicy | nindent 2 }}
  retry:
    limit: 10
    backoff: {duration: 10s, factor: 2, maxDuration: 3m}
  syncOptions:
    - CreateNamespace=true
    - ServerSideApply=true
    - RespectIgnoreDifferences=true
{{- end }}
