# 3fs-exporter：从 ClickHouse 读 3FS 字段级指标，暴露 Prometheus /metrics
# 构建：CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o bin/3fs-exporter .
# 运行：scratch（静态二进制，无 shell）
FROM scratch
LABEL org.opencontainers.image.title="3fs-exporter" \
      org.opencontainers.image.description="OPIC 3FS field-level metrics exporter (CH -> Prometheus)" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY 3fs-exporter /3fs-exporter
USER 65532:65532
ENTRYPOINT ["/3fs-exporter"]
