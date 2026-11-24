// Command 3fs-exporter 从 ClickHouse 读取 3FS 字段级指标，暴露为 Prometheus /metrics。
//
// 查询源：3fs.counters / 3fs.distributions（monitor_collector 写入）
// 指标：
//
//	opic_3fs_targets_total{node}                该节点 target 总数
//	opic_3fs_targets_healthy{node}              状态正常(public_state=1)的 target 数
//	opic_3fs_disk_usage_ratio{node}             数据盘使用率 (capacity-free)/capacity ∈[0,1]
//	opic_3fs_disk_free_bytes{node}              磁盘剩余字节
//	opic_3fs_disk_capacity_bytes{node}          磁盘总字节
//	opic_3fs_nodes_up                            集群在线 storage 节点数
//
// 用法：3fs-exporter -listen=:9230 -ch-url=http://clickhouse.monitor:8123 -user=default -pass=3fs-monitor
package main

import (
	"context"
	"flag"
	"html"
	"io"
	"log"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"sync"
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

// snapshot 是一次采集的完整结果；collect() 整体替换，读侧只读旧副本，
// 避免 collect 写 map 与 /metrics 并发读造成 data race。
type snapshot struct {
	targetsTotal map[string]float64
	targetsOK    map[string]float64
	diskUsage    map[string]float64
	diskFree     map[string]float64
	diskCapacity map[string]float64
	nodesUp      float64
	// 层别（按 ReplicaCount 区分冷/热）
	chainCountByReplica map[string]float64 // replica -> 链数
	chainServingFull    map[string]float64 // replica -> SERVING-FULL 链数
	chainServingPartial map[string]float64 // replica -> SERVING-PARTIAL 链数
	chainUnavailable    map[string]float64 // replica -> UNAVAILABLE 链数
	lastError    string
	checkedAt    time.Time
}

var (
	mu      sync.RWMutex
	metrics = snapshot{
		targetsTotal: map[string]float64{}, targetsOK: map[string]float64{},
		diskUsage: map[string]float64{}, diskFree: map[string]float64{},
		diskCapacity: map[string]float64{},
		chainCountByReplica: map[string]float64{},
		chainServingFull:    map[string]float64{},
		chainServingPartial: map[string]float64{},
		chainUnavailable:    map[string]float64{},
	}
)

func commit(m snapshot) {
	mu.Lock()
	metrics = m
	mu.Unlock()
}

func load() snapshot {
	mu.RLock()
	defer mu.RUnlock()
	return metrics
}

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
		// 错误信息里带完整请求 URL（含 password=...），对外暴露前必须脱敏。
		return "", errResp(scrubSecret(err.Error()))
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(resp.Body)
	if err != nil {
		return "", err
	}
	if resp.StatusCode != 200 {
		return "", errResp(scrubSecret(string(b)))
	}
	return string(b), nil
}

// scrubSecret 去掉错误文本里的口令，避免通过 /metrics 或落地页泄露 CH 密码。
var secretRe = regexp.MustCompile(`(password|pass)=[^&"'\s]*`)

func scrubSecret(s string) string {
	return secretRe.ReplaceAllString(s, "$1=***")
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
	m := snapshot{
		targetsTotal: map[string]float64{}, targetsOK: map[string]float64{},
		diskUsage: map[string]float64{}, diskFree: map[string]float64{},
		diskCapacity: map[string]float64{},
		chainCountByReplica: map[string]float64{},
		chainServingFull:    map[string]float64{},
		chainServingPartial: map[string]float64{},
		chainUnavailable:    map[string]float64{},
	}

	// target 状态（每个 target 的 public_state 存于 val，val=1 正常）
	s, err := chQuery(ctx, `SELECT host, toString(val) AS st, count() FROM counters WHERE metricName='storage.target_state' AND TIMESTAMP > now()-120 GROUP BY host, st`)
	if err != nil {
		m.lastError = "targets: " + err.Error()
		commit(m)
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
	m.targetsTotal = map[string]float64{}
	m.targetsOK = map[string]float64{}
	for h, states := range byNode {
		var tot, ok float64
		for st, n := range states {
			tot += n
			if st == "1" {
				ok += n
			}
		}
		m.targetsTotal[h] = tot
		m.targetsOK[h] = ok
	}

	// 磁盘容量/可用（tag 为空，per-node 一条）
	s, err = chQuery(ctx, `SELECT host,
	    maxIf(val, metricName='storage.disk_info.capacity') AS cap,
	    maxIf(val, metricName='storage.disk_info.free') AS free
	  FROM counters WHERE metricName IN ('storage.disk_info.capacity','storage.disk_info.free')
	    AND TIMESTAMP > now()-120 GROUP BY host`)
	if err != nil {
		m.lastError = "disk: " + err.Error()
		commit(m)
		return
	}
	m.diskUsage = map[string]float64{}
	m.diskFree = map[string]float64{}
	m.diskCapacity = map[string]float64{}
	var nodes float64
	for _, r := range parseTSV(s) {
		if len(r) < 3 {
			continue
		}
		host := stripHost(r[0])
		cap, _ := strconv.ParseFloat(r[1], 64)
		free, _ := strconv.ParseFloat(r[2], 64)
		m.diskCapacity[host] = cap
		m.diskFree[host] = free
		if cap > 0 {
			m.diskUsage[host] = (cap - free) / cap
		}
		nodes++
	}
	m.nodesUp = nodes

	// 层别链状态：instance 列 = ReplicaCount（1=冷层 RF=1，2=热层 RF=2）
	// 这个指标每分钟稳定上报，比 storage.target.used_size 可靠。
	s, err = chQuery(ctx, `SELECT toString(instance) AS rc, tag, sum(val) AS n
	  FROM counters WHERE metricName='MgmtdService.ChainStatus'
	    AND TIMESTAMP > now()-300 GROUP BY rc, tag`)
	if err != nil {
		m.lastError = "chainstatus: " + err.Error()
	} else {
		for _, r := range parseTSV(s) {
			if len(r) < 3 {
				continue
			}
			rc, st := r[0], r[1]
			n, _ := strconv.ParseFloat(r[2], 64)
			switch st {
			case "SERVING-FULL":
				m.chainServingFull[rc] = n
			case "SERVING-PARTIAL":
				m.chainServingPartial[rc] = n
			case "UNAVAILABLE":
				m.chainUnavailable[rc] = n
			}
		}
	}

	// 层别链总数（用于算比例）
	s, err2 := chQuery(ctx, `SELECT toString(instance) AS rc, sum(val) AS n
	  FROM counters WHERE metricName='MgmtdService.ChainCountByReplica'
	    AND TIMESTAMP > now()-300 GROUP BY rc`)
	if err2 != nil {
		m.lastError = "chaincount: " + err2.Error()
	} else {
		for _, r := range parseTSV(s) {
			if len(r) < 2 {
				continue
			}
			n, _ := strconv.ParseFloat(r[1], 64)
			m.chainCountByReplica[r[0]] = n
		}
	}

	m.checkedAt = time.Now()
	commit(m)
}

func stripHost(h string) string {
	// "storage-3fs-10000(Node_10000)" -> "storage-3fs-10000"
	if i := strings.Index(h, "("); i > 0 {
		return h[:i]
	}
	return h
}

func handler(w http.ResponseWriter, r *http.Request) {
	m := load()
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	var b strings.Builder
	b.WriteString("# HELP opic_3fs_disk_capacity_bytes Data disk capacity (bytes) per storage node.\n")
	b.WriteString("# TYPE opic_3fs_disk_capacity_bytes gauge\n")
	for h, n := range m.diskCapacity {
		b.WriteString("opic_3fs_disk_capacity_bytes{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_disk_free_bytes Free data disk space (bytes) per storage node.\n")
	b.WriteString("# TYPE opic_3fs_disk_free_bytes gauge\n")
	for h, n := range m.diskFree {
		b.WriteString("opic_3fs_disk_free_bytes{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_disk_usage_ratio Data disk usage ratio (0..1) per storage node.\n")
	b.WriteString("# TYPE opic_3fs_disk_usage_ratio gauge\n")
	for h, n := range m.diskUsage {
		b.WriteString("opic_3fs_disk_usage_ratio{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 6, 64) + "\n")
	}
	// 层别：按 ReplicaCount 区分冷（RF=1）/热（RF=2）
	b.WriteString("# HELP opic_3fs_chains_total Total chains by replica count (1=cold RF=1, 2=hot RF=2).\n")
	b.WriteString("# TYPE opic_3fs_chains_total gauge\n")
	for rc, n := range m.chainCountByReplica {
		b.WriteString("opic_3fs_chains_total{replicas=\"" + rc + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_chains_serving_full Chains in SERVING-FULL by replica count.\n")
	b.WriteString("# TYPE opic_3fs_chains_serving_full gauge\n")
	for rc, n := range m.chainServingFull {
		b.WriteString("opic_3fs_chains_serving_full{replicas=\"" + rc + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_chains_degraded Chains NOT fully serving (partial + unavailable) by replica count.\n")
	b.WriteString("# TYPE opic_3fs_chains_degraded gauge\n")
	allRC := map[string]struct{}{}
	for rc := range m.chainCountByReplica { allRC[rc] = struct{}{} }
	for rc := range m.chainServingFull { allRC[rc] = struct{}{} }
	for rc := range m.chainServingPartial { allRC[rc] = struct{}{} }
	for rc := range m.chainUnavailable { allRC[rc] = struct{}{} }
	for rc := range allRC {
		deg := m.chainServingPartial[rc] + m.chainUnavailable[rc]
		b.WriteString("opic_3fs_chains_degraded{replicas=\"" + rc + "\"} " + strconv.FormatFloat(deg, 'f', 0, 64) + "\n")
	}

	b.WriteString("# HELP opic_3fs_targets_total Total targets per storage node.\n")
	b.WriteString("# TYPE opic_3fs_targets_total gauge\n")
	for h, n := range m.targetsTotal {
		b.WriteString("opic_3fs_targets_total{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_targets_healthy Healthy targets per storage node.\n")
	b.WriteString("# TYPE opic_3fs_targets_healthy gauge\n")
	for h, n := range m.targetsOK {
		b.WriteString("opic_3fs_targets_healthy{node=\"" + h + "\"} " + strconv.FormatFloat(n, 'f', 0, 64) + "\n")
	}
	b.WriteString("# HELP opic_3fs_nodes_up Number of online storage nodes.\n")
	b.WriteString("# TYPE opic_3fs_nodes_up gauge\n")
	b.WriteString("opic_3fs_nodes_up " + strconv.FormatFloat(m.nodesUp, 'f', 0, 64) + "\n")
	b.WriteString("# HELP opic_3fs_exporter_last_error Whether the last CH scrape failed.\n")
	b.WriteString("# TYPE opic_3fs_exporter_last_error gauge\n")
	if m.lastError != "" {
		b.WriteString("opic_3fs_exporter_last_error 1\n")
	} else {
		b.WriteString("opic_3fs_exporter_last_error 0\n")
	}
	b.WriteString("# EOF\n")
	io.WriteString(w, b.String())
}

func rootHandler(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path != "/" {
		http.NotFound(w, r)
		return
	}
	m := load()
	state := "ok"
	if m.lastError != "" {
		state = "error"
	}
	total, healthy := 0.0, 0.0
	for _, n := range m.targetsTotal {
		total += n
	}
	for _, n := range m.targetsOK {
		healthy += n
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	io.WriteString(w, `<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>OPIC 3FS Exporter</title>
<style>body{font:14px/1.6 -apple-system,"Segoe UI",Roboto,sans-serif;color:#1f2937;background:#f8fafc;margin:0;padding:40px}
.card{max-width:760px;margin:auto;background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:28px 32px;box-shadow:0 4px 16px rgba(15,23,42,.06)}
h1{font-size:20px;margin:0 0 4px}p.sub{color:#6b7280;margin:0 0 20px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:18px 0}
.kv{border:1px solid #eef2f7;border-radius:10px;padding:12px 14px;background:#fbfdff}
.kv b{display:block;font-size:12px;color:#6b7280;font-weight:600;letter-spacing:.02em}
.kv span{font-size:22px;font-weight:700}
a{color:#2563eb}
code{background:#f1f5f9;padding:2px 6px;border-radius:4px}
.err{color:#b91c1c;font-weight:600}
</style></head><body><div class="card">
<h1>OPIC 3FS Exporter</h1>
<p class="sub">从 ClickHouse 读取 3FS 字段级指标，供 Prometheus 抓取（<code>`+*listen+`</code>）</p>
<div class="grid">
  <div class="kv"><b>STORAGE 节点在线</b><span>`+fmtNum(m.nodesUp)+`</span></div>
  <div class="kv"><b>TARGET 健康 / 总数</b><span>`+fmtNum(healthy)+` / `+fmtNum(total)+`</span></div>
  <div class="kv"><b>采集状态</b><span class="`+errClass(state)+`">`+state+`</span></div>
  <div class="kv"><b>最近采集</b><span style="font-size:13px">`+fmtTime(m.checkedAt)+`</span></div>
</div>
<p>抓取端点：<a href="/metrics">/metrics</a>　健康检查：<a href="/healthz">/healthz</a></p>
`+recentErr(m.lastError)+`
<p class="sub" style="margin-top:18px">指标：<code>opic_3fs_nodes_up</code>、<code>opic_3fs_targets_healthy</code>、
<code>opic_3fs_disk_usage_ratio</code>、<code>opic_3fs_exporter_last_error</code>。
日志与趋势请看 <a href="https://grafana.opic-dev.ccoe.vip">Grafana</a>。</p>
</div></body></html>`)
}

func fmtNum(f float64) string { return strconv.FormatFloat(f, 'f', 0, 64) }

func fmtTime(t time.Time) string {
	if t.IsZero() {
		return "尚未采集"
	}
	return t.Local().Format("2006-01-02 15:04:05")
}

func errClass(s string) string {
	if s != "ok" {
		return "err"
	}
	return ""
}

func recentErr(e string) string {
	if e == "" {
		return ""
	}
	return "<p class=\"err\">最近错误：" + html.EscapeString(e) + "</p>"
}

func healthHandler(w http.ResponseWriter, r *http.Request) {
	m := load()
	w.Header().Set("Content-Type", "text/plain")
	if m.lastError != "" {
		w.WriteHeader(http.StatusServiceUnavailable)
		io.WriteString(w, "degraded: "+m.lastError+"\n")
		return
	}
	io.WriteString(w, "ok\n")
}

func main() {
	flag.Parse()
	go func() {
		for {
			collect()
			time.Sleep(*interval)
		}
	}()
	http.HandleFunc("/", rootHandler)
	http.HandleFunc("/healthz", healthHandler)
	http.HandleFunc("/metrics", handler)
	log.Printf("3fs-exporter listening on %s, ch=%s", *listen, *chURL)
	log.Fatal(http.ListenAndServe(*listen, nil))
}
