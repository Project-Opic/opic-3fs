{{/* 同组件 pod 硬反亲和：初始调度强制打散到不同节点。
     3FS 各组件副本数 <= 节点数，硬反亲和保证任何两个实例不同节点。
     代价：某节点宕机后该组件少一个副本（其余副本继续服务）。 */}}
{{- define "3fs.podAntiAffinity" -}}
affinity:
  podAntiAffinity:
    requiredDuringSchedulingIgnoredDuringExecution:
      - labelSelector:
          matchLabels:
            app.kubernetes.io/name: {{ .root.Chart.Name }}
            app.kubernetes.io/instance: {{ .root.Release.Name }}
            app.kubernetes.io/component: {{ .component }}
        topologyKey: kubernetes.io/hostname
{{- end -}}

{{/* FDB pod 软反亲和：pod 数多于节点数，只做尽量打散（允许节点故障时重排）。 */}}
{{- define "3fs.fdbSoftAntiAffinity" -}}
affinity:
  podAntiAffinity:
    preferredDuringSchedulingIgnoredDuringExecution:
      - weight: 100
        podAffinityTerm:
          labelSelector:
            matchLabels:
              app.kubernetes.io/instance: {{ .root.Release.Name }}
              app.kubernetes.io/component: fdb
          topologyKey: kubernetes.io/hostname
{{- end -}}

{{/* eRDMA 设备目录（privileged pod 也显式挂载，保证任何 runtime 可见） */}}
{{- define "3fs.rdmaVolume" -}}
- name: rdma-devices
  hostPath:
    path: /dev/infiniband
    type: Directory
{{- end -}}

{{- define "3fs.rdmaMount" -}}
- name: rdma-devices
  mountPath: /dev/infiniband
  readOnly: true
{{- end -}}
