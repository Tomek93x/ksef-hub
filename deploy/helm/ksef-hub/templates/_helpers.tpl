{{- define "ksefhub.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "ksefhub.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "ksefhub.selector" -}}
app.kubernetes.io/name: {{ .root.Chart.Name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "ksefhub.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}
{{- end -}}

{{/* Environment shared by every container: ConfigMap + Secret. */}}
{{- define "ksefhub.env" -}}
envFrom:
  - configMapRef:
      name: {{ include "ksefhub.fullname" . }}-config
  - secretRef:
      name: {{ .Values.secrets.existingSecret }}
{{- end -}}

{{/* Wait for the database (and, with migrated=true, for the newest migration). */}}
{{- define "ksefhub.waitForDb" -}}
- name: wait-for-db
  image: {{ include "ksefhub.image" .root }}
  imagePullPolicy: {{ .root.Values.image.pullPolicy }}
  command: ["ksef-hub", "wait-for-db", "--timeout", "900"{{ if .migrated }}, "--migrated"{{ end }}]
  {{- include "ksefhub.env" .root | nindent 2 }}
  securityContext: {{- toYaml .root.Values.securityContext | nindent 4 }}
  resources:
    requests: {cpu: 10m, memory: 64Mi}
    limits: {memory: 256Mi}
{{- end -}}

{{/* Pod-level settings shared by every workload. */}}
{{- define "ksefhub.podCommon" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{- toYaml . | nindent 2 }}
{{- end }}
securityContext: {{- toYaml .Values.podSecurityContext | nindent 2 }}
automountServiceAccountToken: false
{{- end -}}
