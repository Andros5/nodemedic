{{- define "nodemedic.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag }}
{{- end }}

{{- define "nodemedic.labels" -}}
app.kubernetes.io/part-of: nodemedic
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}

{{- define "nodemedic.system" -}}
nodeSelector:
  {{- toYaml .Values.systemNodeSelector | nindent 2 }}
tolerations:
  {{- toYaml .Values.systemTolerations | nindent 2 }}
{{- end }}
