// Command 3fs-exporter 从 ClickHouse 读取 3FS 字段级指标，暴露为 Prometheus /metrics。
//
// 查询源：3fs.counters / 3fs.distributions（monitor_collector 写入）
// 指标：
//   opic_3fs_targets_total{node}                该节点 target 总数
//   opic_3fs_targets_healthy{node}              状态正常(public_state=1)的 target 数
//   opic_3fs_disk_usage_ratio{node}             数据盘使用率 (capacity-free)/capacity ∈[0,1]
//   opic_3fs_disk_free_bytes{node}              磁盘剩余字节
//   opic_3fs_disk_capacity_bytes{node}          磁盘总字节
//   opic_3fs_nodes_up                            集群在线 storage 节点数
// 用法：3fs-exporter -listen=:9230 -ch-url=http://clickhouse.monitor:8123 -user=default -pass=3fs-monitor
package main

import (
	"context"
	"flag"
	"io"
	"log"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

var (
	listen   = flag.String("listen", ":9230", "metrics listen address")
	chURL    = flag.String("ch-url", "http://clickhouse.monitor:8123", "ClickHouse HTTP endpoint")
	user     = flag.String("user", "default", "ClickHouse user")
	pass     = flag.String("pass", "3fs-monitor", "ClickHouse password")
	db       = flag.String("db", "3fs", "ClickHouse database")
	interval = flag.Duration("interval", 30*time.Second, "scrape interval")
)

var metrics = struct {
	targetsTotal  map[string]float64
	targetsOK     map[string]float64
	diskUsage     map[string]float64
	diskFree      map[string]float64
	diskCapacity  map[string]float64
	nodesUp       float64
	lastError     string
	checkedAt     time.Time
}{make(map[string]float64), make(map[string]float64), make(map[string]float64), make(map[string]float64), make(map[string]float64), 0, "", time.Time{}}

func chQuery(ctx context.Context, q string) (string, error) {
	u, err := url.Parse(*chURL + "/")
	if err != nil {
		return "", err
	}
	qp := u.Query()
	qp.Set("query", q)
	qp.Set("user", *user)
	qp.Set("password", *pass)
	qp.Set("database", *db)
	u.RawQuery = qp.Encode()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return "", err
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(resp.Body)
	if err != nil {
		return "", err
	}
	if resp.StatusCode != 200 {
		return "", errResp(string(b))
	}
	return string(b), nil
}

type errResp string
func (e errResp) Error() string { return string(e) }

func parseTSV(s string) [][]string {
	rows := [][]string{}
	for _, line := range strings.Split(s, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		rows = append(rows, strings.Split(line, "\t"))
	}
	return rows
}

func collect() {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	metrics.lastError = ""

	// target 状态（每个 target 的 public_state 存于 val，val=1 正常）
	s, err := chQuery(ctx, `SELECT host, toString(val) AS st, count() FROM counters WHERE metricName='storage.target_state' AND TIMESTAMP > now()-120 GROUP BY host, st`)
	if err != nil {
		metrics.lastError = "targets: " + err.Error()
		return
	}
	byNode := map[string]map[string]float64{}
	for _, r := range parseTSV(s) {
		if len(r) < 3 {
			continue
		}
		host := stripHost(r[0])
		state := r[1]
		n, _ := strconv.ParseFloat(r[2], 64)
		if byNode[host] == nil {
			byNode[host] = map[string]float64{}
		}
		byNode[host][state] = n
	}
	metrics.targetsTotal = map[string]float64{}
	metrics.targetsOK = map[string]float64{}
	for h, m := range byNode {
		var tot, ok float64
		for st, n := range m {
			tot += n
			if st == "1" {
				ok += n
			}
		}
		metrics.targetsTotal[h] = tot
		metrics.targetsOK[h] = ok
	}

	// 磁盘容量/可用（tag 为空，per-node 一条）
	s, err = chQuery(ctx, `SELECT host,
	    maxIf(val, metricName='storage.disk_info.capacity') AS cap,
	    maxIf(val, metricName='storage.disk_info.free') AS free
	  FROM counters WHERE metricName IN ('storage.disk_info.capacity','storage.disk_info.free')
	    AND TIMESTAMP > now()-120 GROUP BY host`)
	if err != nil {
		metrics.lastError = "disk: " + err.Error()
		return
	}
	metrics.diskUsage = map[string]float64{}
	metrics.diskFree = map[string]float64{}
	metrics.diskCapacity = map[string]float64{}
	var nodes float64
	for _, r := range parseTSV(s) {
		if len(r) < 3 {
			continue
		}
		host := stripHost(r[0])
		cap, _ := strconv.ParseFloat(r[1], 64)
		free, _ := strconv.ParseFloat(r[2], 64)
		metrics.diskCapacity[host] = cap
		metrics.diskFree[host] = free
		if cap > 0 {
			metrics.diskUsage[host] = (cap - free) / cap
		}
		nodes++
	}
	metrics.nodesUp = nodes
	metrics.checkedAt = time.Now()
}

func stripHost(h string) string {
	// "storage-3fs-10000(Node_10000)" -> "storage-3fs-10000"
	if i := strings.Index(h, "("); i > 0 {
		return h[:i]
	}
	return h
}

func handler(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	var b strings.Builder
	b.WriteString("# HELP opic_3fs_disk_capacity_bytes Data disk capacity (bytes) per storage node.\n")
	b.WriteString("# TYPE opic_3fs_disk_capacity_bytes gauge\n")
	for h, n := range metrics.diskCapacity {
		b.WriteString("opic_3fs_disk_capacity_bytes{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_disk_free_bytes Free data disk space (bytes) per storage node.\n")
	b.WriteString("# TYPE opic_3fs_disk_free_bytes gauge\n")
	for h, n := range metrics.diskFree {
		b.WriteString("opic_3fs_disk_free_bytes{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_disk_usage_ratio Data disk usage ratio (0..1) per storage node.\n")
	b.WriteString("# TYPE opic_3fs_disk_usage_ratio gauge\n")
	for h, n := range metrics.diskUsage {
		b.WriteString("opic_3fs_disk_usage_ratio{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 6, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_targets_total Total targets per storage node.\n")
	b.WriteString("# TYPE opic_3fs_targets_total gauge\n")
	for h, n := range metrics.targetsTotal {
		b.WriteString("opic_3fs_targets_total{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_targets_healthy Healthy targets per storage node.\n")
	b.WriteString("# TYPE opic_3fs_targets_healthy gauge\n")
	for h, n := range metrics.targetsOK {
		b.WriteString("opic_3fs_targets_healthy{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_nodes_up Number of online storage nodes.\n")
	b.WriteString("# TYPE opic_3fs_nodes_up gauge\n")
	b.WriteString("opic_3fs_nodes_up " + strconv.FormatFloat(metrics.nodesUp, 'f', 0, 64) + "\n")
	b.WriteString("# HELP opic_3fs_exporter_last_error Whether the last CH scrape failed.\n")
	b.WriteString("# TYPE opic_3fs_exporter_last_error gauge\n")
	if metrics.lastError != "" {
		b.WriteString("opic_3fs_exporter_last_error 1\n")
	} else {
		b.WriteString("opic_3fs_exporter_last_error 0\n")
	}
	b.WriteString("# EOF\n")
	io.WriteString(w, b.String())
}

func main() {
	flag.Parse()
	go func() {
		for {
			collect()
			time.Sleep(*interval)
		}
	}()
	http.HandleFunc("/metrics", handler)
	log.Printf("3fs-exporter listening on %s, ch=%s", *listen, *chURL)
	log.Fatal(http.ListenAndServe(*listen, nil))
}
