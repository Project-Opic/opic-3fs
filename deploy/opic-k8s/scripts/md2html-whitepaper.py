#!/usr/bin/env python3
"""把白皮书 md 转成仓库风格的单文件 HTML（侧栏 + scrollspy + 打印样式）。

规则：
  - 提取 md 中的 <img src=...> 行，把相对路径改为白皮书目录可见的相对路径
  - 转义/渲染表格、代码块、标题
  - 生成 TOC 侧栏
"""
import html, re, sys, os

MD = "docs/opic-k8s/white-paper/kv-cache-3fs-whitepaper.md"
OUT = "docs/opic-k8s/white-paper/kv-cache-3fs-whitepaper.html"

lines = open(MD, encoding="utf-8").read().splitlines()

# ---- 收集标题用于 TOC（跳过代码块内的 # 注释行）----
toc = []  # (level, text, anchor)
in_fence = False
for ln in lines:
    if ln.strip().startswith("```"):
        in_fence = not in_fence
        continue
    if in_fence:
        continue
    m = re.match(r"^(#{1,3})\s+(.*)", ln)
    if m:
        lvl = len(m.group(1))
        txt = re.sub(r"[*`]", "", m.group(2)).strip()
        anchor = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", txt).strip("-").lower()
        toc.append((lvl, txt, anchor))

# ---- 渲染 ----
def render_table(rows):
    # rows: list of list[str]
    # 表头 = rows[0], 分隔行跳过；单元格也走 inline() 以渲染 **加粗** 与 `代码`
    head = rows[0]
    body = [r for r in rows[1:] if not all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in r if c)]
    h = "".join(f"<th>{inline(c)}</th>" for c in head)
    trs = ""
    for r in body:
        tds = "".join(f"<td>{inline(c)}</td>" for c in r)
        trs += f"<tr>{tds}</tr>"
    return f"<table><thead><tr>{h}</tr></thead><tbody>{trs}</tbody></table>"

def inline(t):
    t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", t)
    return t

out = []
i = 0
n = len(lines)
while i < n:
    ln = lines[i]
    s = ln.strip()
    if s.startswith("![") and "](" in s:
        alt, path = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", s).groups()
        out.append(f'<figure><img src="{path}" alt="{alt}"><figcaption>{alt}</figcaption></figure>')
    elif s.startswith("```"):
        lang = s[3:].strip()
        code = []
        i += 1
        while i < n and not lines[i].strip().startswith("```"):
            code.append(lines[i]); i += 1
        out.append(f'<pre><code class="lang-{html.escape(lang)}">' + html.escape("\n".join(code)) + "</code></pre>")
    elif re.match(r"^\|.*\|", s):
        tbl = []
        while i < n and re.match(r"^\|.*\|", lines[i].strip()):
            cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
            tbl.append(cells); i += 1
        out.append(render_table(tbl)); continue
    elif re.match(r"^#{1,3} ", s):
        lvl = len(re.match(r"^(#{1,3}) ", s).group(1))
        txt = re.sub(r"[*`#]", "", s).strip()
        anchor = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", txt).strip("-").lower()
        out.append(f'<h{lvl} id="{anchor}">{inline(txt)}</h{lvl}>')
    elif re.match(r"^[-*] ", s) and not re.match(r"^-\s*\[", s):
        ul = []
        while i < n and re.match(r"^[-*] ", lines[i].strip()):
            item = re.sub(r"^[-*] ", "", lines[i].strip())
            ul.append(f"<li>{inline(item)}</li>"); i += 1
        out.append("<ul>" + "".join(ul) + "</ul>"); continue
    elif re.match(r"^-\s*\[", s):
        ul = []
        while i < n and re.match(r"^-\s*\[", lines[i].strip()):
            it = lines[i].strip()
            hit = "x" in it.split("]")[0]
            text = it[it.find("] ")+2:]
            ul.append(f'<li class="chk">{"☑" if hit else "☐"} {inline(text)}</li>'); i += 1
        out.append("<ul>" + "".join(ul) + "</ul>"); continue
    elif re.match(r"^\d+\. ", s):
        ol = []
        while i < n and re.match(r"^\d+\. ", lines[i].strip()):
            item = re.sub(r"^\d+\. ", "", lines[i].strip())
            ol.append(f"<li>{inline(item)}</li>"); i += 1
        out.append("<ol>" + "".join(ol) + "</ol>"); continue
    elif not ln.strip():
        i += 1; continue
    elif s == "---":
        out.append("<hr>"); i += 1; continue
    elif s.startswith(">"):
        q = []
        while i < n and lines[i].strip().startswith(">"):
            q.append(inline(lines[i].strip()[1:].strip())); i += 1
        out.append("<blockquote>" + "<br>".join(q) + "</blockquote>"); continue
    else:
        out.append(f"<p>{inline(ln.strip())}</p>")
    i += 1

body = "\n".join(out)

# ---- 侧栏 TOC ----
nav = ['<div class="brand"><div class="brand-kicker">WHITE PAPER</div>'
       '<div class="brand-title">单副本 3FS · KV-Cache 卸载加速</div>'
       '<div class="brand-sub">技术白皮书 v1.0</div>'
       '<div class="brand-ver">2026-11-24 · 内部</div></div>',
       '<nav class="toc">']
for lvl, txt, anchor in toc:
    cls = "sub" if lvl > 2 else ""
    nav.append(f'<a class="{cls}" href="#{anchor}">{html.escape(txt)}</a>')
nav.append("</nav>")
navhtml = "\n".join(nav)

css = """
:root{
  --ink:#17212f; --muted:#5b6b7e; --line:#e2e8f0; --line-2:#eef2f7;
  --bg:#f6f8fb; --card:#ffffff; --accent:#0b66c3; --accent-2:#0b3d6b;
  --accent-soft:#e8f2fd; --warn:#b45309; --warn-soft:#fef3c7;
  --ok:#047857; --ok-soft:#ecfdf5; --bad:#b91c1c; --bad-soft:#fef2f2;
  --code-bg:#0f172a; --code-ink:#e2e8f0; --side:296px;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;color:var(--ink);background:var(--bg);
  font:15px/1.78 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif;}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
#progress{position:fixed;top:0;left:var(--side);right:0;height:3px;background:transparent;z-index:60}
#progress>i{display:block;height:100%;width:0;background:linear-gradient(90deg,#0b66c3,#38bdf8);transition:width .1s linear}
aside{position:fixed;top:0;left:0;bottom:0;width:var(--side);background:#fff;border-right:1px solid var(--line);
  overflow-y:auto;overscroll-behavior:contain;z-index:50}
aside::-webkit-scrollbar{width:8px}
aside::-webkit-scrollbar-thumb{background:#d7e0ea;border-radius:8px}
.brand{padding:22px 22px 18px;background:linear-gradient(135deg,#0b3d6b,#0b66c3);color:#fff}
.brand-kicker{font-size:11px;letter-spacing:2.4px;text-transform:uppercase;color:#bfdbfe;font-weight:600}
.brand-title{font-size:19px;font-weight:700;margin-top:6px;letter-spacing:.4px}
.brand-sub{font-size:12.5px;color:#dbeafe;margin-top:6px;line-height:1.55}
.brand-ver{display:inline-block;margin-top:12px;font-size:11.5px;background:rgba(255,255,255,.16);
  border:1px solid rgba(255,255,255,.24);border-radius:999px;padding:3px 10px}
nav.toc{padding:14px 10px 28px}
nav.toc a{display:block;position:relative;padding:6px 12px 6px 14px;margin:1px 0;color:#2b3a4d;
  text-decoration:none;font-size:13.5px;border-left:3px solid transparent;border-radius:0 6px 6px 0;line-height:1.45}
nav.toc a:hover{background:#f4f8fc;color:var(--accent)}
nav.toc a.sub{padding-left:30px;font-size:12.5px;color:#5b6b7e}
nav.toc a.active{background:var(--accent-soft);color:var(--accent);border-left-color:var(--accent);font-weight:600}
main{margin-left:var(--side);padding:48px 58px 90px;max-width:1080px}
h1{font-size:30px;line-height:1.35;margin:0 0 6px}
h1+blockquote{margin-top:10px}
h2{font-size:22px;border-bottom:2px solid var(--line-2);padding-bottom:8px;margin:46px 0 16px;scroll-margin-top:18px}
h2{color:var(--accent-2)}
h3{font-size:17px;margin:30px 0 10px;scroll-margin-top:18px}
p{margin:10px 0}
strong{color:var(--accent-2)}
table{border-collapse:collapse;width:100%;margin:14px 0;font-size:13.5px;background:#fff;
  border:1px solid var(--line);border-radius:8px;overflow:hidden}
th{background:var(--accent-2);color:#fff;text-align:left;padding:9px 12px;font-weight:600}
td{padding:8px 12px;border-top:1px solid var(--line);vertical-align:top}
tr:nth-child(even) td{background:#fafcff}
code{background:#eef3f9;border-radius:4px;padding:1px 6px;font-size:12.5px;font-family:"SF Mono",Menlo,Consolas,monospace}
pre{background:var(--code-bg);color:var(--code-ink);padding:16px 18px;border-radius:10px;overflow-x:auto;line-height:1.6}
pre code{background:none;color:inherit;padding:0}
blockquote{margin:14px 0;padding:12px 16px;background:var(--accent-soft);border-left:4px solid var(--accent);
  border-radius:0 8px 8px 0;color:#1e3a5f}
blockquote strong{color:var(--accent-2)}
hr{border:none;border-top:1px solid var(--line-2);margin:34px 0}
figure{margin:18px 0;text-align:center}
figure img{max-width:100%;border:1px solid var(--line);border-radius:10px;background:#fff}
figcaption{font-size:12.5px;color:var(--muted);margin-top:6px}
ul,ol{margin:8px 0;padding-left:26px}
li{margin:4px 0}
li.chk{list-style:none;margin-left:-20px}
@media print{
  aside{display:none}
  main{margin:0;padding:20px}
  #progress{display:none}
  body{background:#fff}
  a{color:inherit}
  pre,blockquote,table{page-break-inside:avoid}
}
"""

html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>基于单副本 3FS 的 KV-Cache 卸载加速技术白皮书</title>
<style>{css}</style>
</head>
<body>
<div id="progress"><i id="bar"></i></div>
<aside>{navhtml}</aside>
<main>
{body}
</main>
<script>
var bar=document.getElementById('bar');
addEventListener('scroll',function(){{
  var h=document.documentElement;
  var p=h.scrollTop/(h.scrollHeight-h.clientHeight)*100;
  bar.style.width=p+'%';
}});
var links=[].slice.call(document.querySelectorAll('nav.toc a'));
var secs=links.map(function(a){{return document.getElementById(a.getAttribute('href').slice(1));}});
addEventListener('scroll',function(){{
  var cur=-1;
  for(var i=0;i<secs.length;i++){{
    if(secs[i]&&secs[i].getBoundingClientRect().top<=100) cur=i;
  }}
  links.forEach(function(a,i){{a.classList.toggle('active',i===cur);}});
}});
</script>
</body>
</html>
"""
open(OUT, "w", encoding="utf-8").write(html_doc)
print(f"wrote {OUT} ({len(html_doc)} bytes, {len(toc)} TOC items)")
