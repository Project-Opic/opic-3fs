#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OPIC OINK 文档站通用浏览器回归（Playwright + Chromium）。

用法：
  python3 generic_site_test.py <BASE_URL> <OUT_DIR> <SITE_NAME> <SEARCH_KEYWORD>

覆盖：首页/四大栏目/文档全量/ADR/搜索/外观/机读输出/品牌回根/双路径/栏目卡片点击/全站站内链接/JS 异常。
"""
import html as html_mod
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'https://project-opic.github.io/opic-deploy/').rstrip('/')
OUT_DIR = sys.argv[2] if len(sys.argv) > 2 else '/tmp/opic-3fs-site-report'
SITE_NAME = sys.argv[3] if len(sys.argv) > 3 else 'OPIC 3FS'
KEYWORD = sys.argv[4] if len(sys.argv) > 4 else 'FoundationDB'
SLUG = BASE.rsplit('/', 1)[-1]
CHROMIUM = os.environ.get('CHROMIUM_PATH', '/usr/lib64/chromium-browser/headless_shell')

SHOTS = os.path.join(OUT_DIR, 'screenshots')
HTML_DIR = os.path.join(OUT_DIR, 'html')
os.makedirs(SHOTS, exist_ok=True)
os.makedirs(HTML_DIR, exist_ok=True)

from playwright.sync_api import sync_playwright  # noqa: E402

results = []
JS_ERRORS = []
page_holder = {}


def esc(s):
    return html_mod.escape(str(s))


def http_get(path):
    import subprocess
    import tempfile
    url = BASE + path
    last = None
    for attempt in range(3):
        fd, tmp = tempfile.mkstemp(prefix='e2e-http-')
        os.close(fd)
        try:
            proc = subprocess.run(
                ['curl', '-sS', '-L', '-o', tmp, '-w', '%{http_code}',
                 '--connect-timeout', '5', '--max-time', '12',
                 '--speed-limit', '2048', '--speed-time', '4',
                 '-A', 'opic-site-e2e/1.0', url],
                capture_output=True, text=True, timeout=35)
            code = int(proc.stdout.strip() or '0')
            body = open(tmp, encoding='utf-8', errors='replace').read()
            if code > 0:
                return code, body
            last = RuntimeError('curl failed: %s' % proc.stderr.strip()[:150])
        except Exception as e:
            last = e
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        time.sleep(2 + attempt * 2)
    raise last


class Case:
    def __init__(self, cid, name, expected):
        self.id, self.name, self.expected = cid, name, expected
        self.steps, self.status, self.actual = [], 'PASS', ''

    def step(self, desc, shot=None, note=''):
        self.steps.append({'desc': desc, 'shot': shot, 'note': note})
        print('    - %s%s' % (desc, ' [%s]' % note if note else ''))

    def fail(self, msg):
        self.status = 'FAIL'
        self.actual = str(msg)[:600]


def new_case(cid, name, expected):
    print('[RUN ] %s %s' % (cid, name))
    return Case(cid, name, expected)


def finish(c, actual=''):
    if actual and c.status == 'PASS':
        c.actual = actual[:800]
    results.append({'id': c.id, 'name': c.name, 'status': c.status, 'steps': c.steps,
                    'expected': c.expected, 'actual': c.actual or '见各步骤截图'})
    print('[%s] %s (%d steps)' % (c.status, c.id, len(c.steps)))


def shot(page, c, desc, note='', full=True):
    idx = len(c.steps) + 1
    name = '%s/S%02d.png' % (c.id, idx)
    path = os.path.join(SHOTS, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        page.wait_for_timeout(300)
        page.screenshot(path=path, full_page=full)
    except Exception as e:
        note = (note + ' ' if note else '') + '截图失败: %s' % e
        name = None
    c.step(desc, name, note)
    return name


def evidence(c, desc, rows):
    idx = len(c.steps) + 1
    name = '%s/S%02d.png' % (c.id, idx)
    path = os.path.join(SHOTS, name)
    table = '\n'.join('<tr><td>%s</td><td>%s</td><td><b class="%s">%s</b></td></tr>' % (
        esc(k), esc(v), cls, cls) for k, v, cls in rows)
    doc = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
body{font-family:-apple-system,'PingFang SC',sans-serif;margin:28px}
h2{border-bottom:2px solid #d0d7de;padding-bottom:6px}
table{border-collapse:collapse;width:100%%}td{border:1px solid #d0d7de;padding:8px}
.PASS{color:#1a7f37}.FAIL{color:#d1242f}</style></head><body>
<h2>%s · %s</h2><table><tr><th>检查项</th><th>实际值</th><th>判定</th></tr>%s</table></body></html>""" % (
        c.id, esc(desc), table)
    html_path = os.path.join(HTML_DIR, '%s-S%02d.html' % (c.id, idx))
    with open(html_path, 'w') as f:
        f.write(doc)
    page = page_holder['page']
    try:
        page.goto('file://' + html_path, timeout=30000)
        page.wait_for_timeout(300)
        page.screenshot(path=path, full_page=True)
    except Exception as e:
        c.step(desc, None, '证据页截图失败: %s' % e)
        return
    c.step(desc, name)


def main():
    started = time.strftime('%Y-%m-%d %H:%M:%S')
    with sync_playwright() as p:
        launch_kw = {'executable_path': CHROMIUM} if os.path.exists(CHROMIUM) else {}
        browser = p.chromium.launch(**launch_kw, args=['--no-sandbox', '--disable-dev-shm-usage'])
        ctx = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
        page = ctx.new_page()
        page.set_default_timeout(30000)
        page_holder['page'] = page
        current = {'id': ''}

        page.on('pageerror', lambda e: JS_ERRORS.append((current['id'], 'pageerror', str(e)[:200])))

        def on_console(msg):
            if msg.type == 'error' and 'favicon' not in msg.text and 'ERR_NETWORK_CHANGED' not in msg.text:
                JS_ERRORS.append((current['id'], 'console.error', msg.text[:200]))
        page.on('console', on_console)

        def goto(path, wait='domcontentloaded'):
            last = None
            for _ in range(4):
                try:
                    return page.goto(BASE + path, wait_until=wait, timeout=60000)
                except Exception as e:
                    last = e
                    page.wait_for_timeout(2000)
            raise last

        # TC-01 首页
        c = new_case('TC-01', '首页加载', 'HTTP 200，标题含站点名，四大板块可见')
        current['id'] = c.id
        try:
            code, _ = http_get('/')
            goto('/')
            page.wait_for_timeout(1200)
            shot(page, c, '打开首页并整页截图', 'HTTP %s' % code)
            title = page.title()
            txt = page.evaluate('document.body.innerText') or ''
            missing = [x for x in ['文档', '设计', '贡献', '博客'] if x not in txt]
            if code != 200 or SITE_NAME not in title or missing:
                c.fail('title=%s status=%s missing=%s' % (title, code, missing))
        except Exception as e:
            c.fail(str(e))
        finish(c, page.title())

        # TC-02 文档索引
        c = new_case('TC-02', '文档索引', 'HTTP 200，至少 8 个文档卡片')
        current['id'] = c.id
        try:
            resp = goto('/docs/')
            page.wait_for_timeout(1000)
            shot(page, c, '打开文档索引')
            cards = page.locator('a[href*="/docs/"]').count()
            if resp.status != 200 or cards < 8:
                c.fail('status=%s cards=%d' % (resp.status, cards))
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-03 设计索引
        c = new_case('TC-03', '设计索引', 'HTTP 200，包含 ADR-001/002/003 链接')
        current['id'] = c.id
        try:
            resp = goto('/design/')
            page.wait_for_timeout(800)
            shot(page, c, '打开设计索引')
            hrefs = page.evaluate("() => Array.from(document.querySelectorAll('a')).map(a => a.getAttribute('href')).filter(Boolean)")
            need = ['adr-001', 'adr-002', 'adr-003']
            if resp.status != 200 or not all(any(n in h for h in hrefs) for n in need):
                c.fail('status=%s hrefs=%s' % (resp.status, hrefs[:8]))
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-04 贡献
        c = new_case('TC-04', '贡献指南', 'SDD 与工作记忆两页可访问')
        current['id'] = c.id
        try:
            for path, key in [('/contribute/sdd-workflow/', 'SPEC'), ('/contribute/session-log/', 'Session Log')]:
                resp = goto(path)
                page.wait_for_timeout(600)
                txt = page.evaluate('document.body.innerText') or ''
                if resp.status != 200 or key not in txt:
                    c.fail('%s status=%s' % (path, resp.status))
                    break
            shot(page, c, '打开工作记忆规范页')
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-05 博客
        c = new_case('TC-05', '博客索引与文章', '索引与发布公告均可访问')
        current['id'] = c.id
        try:
            resp = goto('/blog/')
            page.wait_for_timeout(600)
            shot(page, c, '打开博客索引')
            resp2 = goto('/blog/2026-12-11-docs-launch/')
            page.wait_for_timeout(600)
            txt = page.evaluate('document.body.innerText') or ''
            if resp.status != 200 or resp2.status != 200 or '文档站上线' not in txt:
                c.fail('index=%s post=%s' % (resp.status, resp2.status))
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-06 文档全量
        docs = ['overview', 'quickstart', 'architecture', 'deployment', 'operations',
                'reference', 'security', 'domain', 'faq']
        c = new_case('TC-06', '文档全量巡检', '9 个 docs 子页全部 200 且正文非空')
        current['id'] = c.id
        try:
            for i, slug in enumerate(docs):
                resp = goto('/docs/%s/' % slug)
                page.wait_for_timeout(500)
                txt = page.evaluate('document.body.innerText') or ''
                if resp.status != 200 or len(txt) < 150:
                    c.fail('%s status=%s len=%d' % (slug, resp.status, len(txt)))
                    break
                if i in (0, 7):
                    shot(page, c, '巡检 /docs/%s/' % slug, 'HTTP 200')
            else:
                c.step('全部 9 页 200，正文均超过 150 字符')
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-07 ADR
        c = new_case('TC-07', 'ADR 三篇', 'ADR-001/002/003 可访问且含“被否决的备选”')
        current['id'] = c.id
        try:
            for n in ['001', '002', '003']:
                resp = goto('/design/adr-%s/' % n)
                page.wait_for_timeout(500)
                txt = page.evaluate('document.body.innerText') or ''
                if resp.status != 200 or '被否决的备选' not in txt:
                    c.fail('ADR-%s status=%s' % (n, resp.status))
                    break
            shot(page, c, '打开 ADR-001')
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-08 搜索
        c = new_case('TC-08', '离线全文搜索', '输入关键词能出现结果')
        current['id'] = c.id
        try:
            goto('/docs/')
            page.wait_for_timeout(1000)
            page.evaluate("() => document.querySelector('[data-td-shell-search-open], .td-nav-search-box, button[aria-label*=\"搜索\"]')?.click()")
            page.wait_for_timeout(500)
            inp = page.locator('.td-shell-search__input:visible').first
            if not inp.count():
                inp = page.locator('input[type="search"]:visible').first
            if not inp.count():
                c.fail('未找到搜索输入框')
            else:
                inp.fill(KEYWORD)
                found = False
                n = 0
                last = ''
                for _ in range(20):
                    page.wait_for_timeout(1000)
                    r = page.evaluate("""() => {
                      const list = document.querySelector('#td-shell-search-results');
                      return {n: list ? list.querySelectorAll('a, [role=option]').length : 0,
                              text: list ? list.innerText : ''};
                    }""")
                    n = r.get('n', 0)
                    last = r.get('text') or ''
                    if n > 0 or KEYWORD.lower() in last.lower():
                        found = True
                        break
                shot(page, c, '搜索「%s」并等待结果' % KEYWORD, '结果条目: %s' % n)
                if not found:
                    c.fail('搜索无结果: %s；面板文本=%r' % (KEYWORD, last[:200]))
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-09 外观
        c = new_case('TC-09', '外观切换', 'Slate 预设与暗色模式更新 <html> 属性')
        current['id'] = c.id
        try:
            goto('/docs/')
            page.wait_for_timeout(1500)
            if not page.evaluate("!!document.querySelector('[data-td-appearance-trigger]')"):
                page.reload(wait_until='domcontentloaded')
                page.wait_for_timeout(2000)
            page.evaluate("document.querySelector('[data-td-appearance-trigger]').click()")
            page.wait_for_timeout(600)
            page.evaluate('''() => {
              const root = document.querySelector('[data-td-appearance-modal]') || document;
              root.querySelector('label.td-appearance__preset:has(input[value="slate"])').click();
            }''')
            page.wait_for_timeout(600)
            page.evaluate('''() => {
              const root = document.querySelector('[data-td-appearance-modal]') || document;
              root.querySelector('label.td-appearance__mode:has(input[data-bs-theme-value="dark"])').click();
            }''')
            page.wait_for_timeout(600)
            page.evaluate("document.querySelector('[data-td-appearance-close]').click()")
            page.wait_for_timeout(600)
            shot(page, c, '切换为 Slate 暗色模式')
            attrs = page.evaluate('''() => ({
              preset: document.documentElement.getAttribute('data-td-preset'),
              theme: document.documentElement.getAttribute('data-bs-theme')
            })''')
            if attrs.get('preset') != 'slate' or attrs.get('theme') != 'dark':
                c.fail('外观属性未更新: %s' % attrs)
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-10 机读输出
        c = new_case('TC-10', '机读输出', 'llms.txt 含站点名，首页与文档页有 Markdown 输出')
        current['id'] = c.id
        rows = []
        for path, key in [('/llms.txt', SITE_NAME), ('/index.md', SITE_NAME), ('/docs/overview/index.md', '项目定位')]:
            try:
                code, body = http_get(path)
                ok = code == 200 and key in body
                rows.append((path, 'HTTP %d，含「%s」：%s' % (code, key, key in body), 'PASS' if ok else 'FAIL'))
                if not ok:
                    c.fail('%s HTTP %s' % (path, code))
            except Exception as e:
                rows.append((path, str(e), 'FAIL'))
                c.fail(str(e))
        evidence(c, '机读输出检查', rows)
        finish(c)

        # TC-11 品牌回根
        c = new_case('TC-11', '品牌回根', '子页点击 Logo 回到站点根，无双路径')
        current['id'] = c.id
        try:
            goto('/docs/reference/')
            page.wait_for_timeout(800)
            page.evaluate('''() => {
              const base = location.pathname.split('/').slice(0, 2).join('/') + '/';
              const a = document.querySelector('header a[href$="' + base + '"]') || document.querySelector('a[href$="' + base + '"]');
              if (a) a.click();
            }''')
            page.wait_for_timeout(1200)
            shot(page, c, '从参考手册点击 Logo 回到根入口', '最终 URL: %s' % page.url)
            if '/%s/%s/' % (SLUG, SLUG) in page.url or not page.url.rstrip('/').endswith('/' + SLUG):
                c.fail('回根 URL 异常: %s' % page.url)
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-12 双路径
        c = new_case('TC-12', '无双路径链接', '首页与文档索引不含 /slug/slug/')
        current['id'] = c.id
        bad = []
        for path in ['/', '/docs/']:
            goto(path)
            page.wait_for_timeout(600)
            links = page.evaluate('''() => Array.from(document.querySelectorAll('[href],[src]'))
                .flatMap(e => [e.getAttribute('href'), e.getAttribute('src')]).filter(Boolean)''')
            bad.extend([l for l in links if '/%s/%s/' % (SLUG, SLUG) in l])
        evidence(c, '双路径链接检查', [('命中数', str(len(bad)), 'PASS' if not bad else 'FAIL')])
        if bad:
            c.fail('发现双路径: %s' % bad[:3])
        finish(c, 'bad=%d' % len(bad))

        # TC-13 栏目与无尾斜杠
        c = new_case('TC-13', '栏目索引与无尾斜杠跳转', '/docs/ /design/ /contribute/ /blog/ 均 200，/design 跳转 /design/')
        current['id'] = c.id
        try:
            for path in ['/docs/', '/design/', '/contribute/', '/blog/']:
                resp = goto(path)
                page.wait_for_timeout(500)
                if resp.status != 200:
                    c.fail('%s HTTP %s' % (path, resp.status))
                    break
            resp = goto('/design')
            page.wait_for_timeout(800)
            shot(page, c, '无尾斜杠 /design 跳转', '最终 URL: %s' % page.url)
            if resp.status != 200 or not page.url.endswith('/design/'):
                c.fail('/design 跳转异常: %s' % page.url)
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-14 内容完整性
        c = new_case('TC-14', '内容完整性', '项目定位页含“职责/边界/架构”等结构内容')
        current['id'] = c.id
        try:
            goto('/docs/overview/')
            page.wait_for_timeout(700)
            txt = page.evaluate('document.body.innerText') or ''
            if len(txt) < 600 or not any(k in txt for k in ['职责', '边界', '架构', '能力']):
                c.fail('正文过短或缺少结构: len=%d' % len(txt))
            shot(page, c, '打开项目定位页')
        except Exception as e:
            c.fail(str(e))
        finish(c)

        # TC-15 栏目卡片逐一点击（真实点击回归，覆盖 OINK v1.7.0 相对卡片链接 404 盲区）
        c = new_case('TC-15', '栏目卡片逐一点击', '/docs/ /design/ /contribute/ /blog/ 全部卡片带尾斜杠且点击后到达正确页面')
        current['id'] = c.id
        rows = []
        try:
            for idx_path, min_cards in [('/docs/', 9), ('/design/', 3), ('/contribute/', 2), ('/blog/', 1)]:
                resp = goto(idx_path)
                page.wait_for_timeout(700)
                cards = page.evaluate("""() => Array.from(document.querySelectorAll('.td-content-card a.td-content-card__title'))
                    .map(a => ({href: a.getAttribute('href'), title: a.textContent.trim()}))""")
                if len(cards) < min_cards and (resp is None or resp.status != 200):
                    page.wait_for_timeout(3000)
                    resp = goto(idx_path)
                    page.wait_for_timeout(800)
                    cards = page.evaluate("""() => Array.from(document.querySelectorAll('.td-content-card a.td-content-card__title'))
                        .map(a => ({href: a.getAttribute('href'), title: a.textContent.trim()}))""")
                if len(cards) < min_cards:
                    c.fail('%s 卡片数 %d < %d' % (idx_path, len(cards), min_cards))
                    break
                for i, card in enumerate(cards):
                    href, title = card['href'], card['title']
                    code, _ = http_get(urllib.parse.urlparse(href).path.replace('/' + SLUG + '/', '/', 1))
                    goto(idx_path)
                    page.wait_for_timeout(400)
                    page.locator('.td-content-card a.td-content-card__title').nth(i).click()
                    page.wait_for_load_state('domcontentloaded')
                    page.wait_for_timeout(500)
                    exp_path = urllib.parse.urlparse(href).path.rstrip('/')
                    act_path = urllib.parse.urlparse(page.url).path.rstrip('/')
                    ptitle = page.title()
                    ok = (href.startswith('/' + SLUG + '/') and href.endswith('/')
                          and exp_path == act_path and code == 200 and '404' not in ptitle)
                    if not ok:
                        c.fail('%s 卡片「%s」href=%s HTTP=%s 点击后=%s 标题=%s' % (idx_path, title, href, code, page.url, ptitle))
                        break
                    if i == 0:
                        shot(page, c, '点击 %s 首张卡片「%s」' % (idx_path, title), '到达 %s' % page.url)
                rows.append((idx_path, '%d 张卡片全部 200 且跳转正确' % len(cards), 'PASS' if c.status == 'PASS' else 'FAIL'))
                if c.status == 'FAIL':
                    break
        except Exception as e:
            c.fail(str(e))
        if rows:
            evidence(c, '栏目卡片点击汇总', rows)
        finish(c)

        # TC-16 全站关键页所有站内链接 HTTP 巡检
        c = new_case('TC-16', '全站站内链接巡检', '首页及主要栏目页所有 /%s/ 站内链接均返回 200' % SLUG)
        current['id'] = c.id
        seed_pages = ['/', '/docs/', '/docs/overview/', '/docs/reference/', '/docs/quickstart/',
                      '/design/', '/design/adr-001/', '/design/adr-002/', '/design/adr-003/',
                      '/contribute/', '/contribute/sdd-workflow/', '/contribute/session-log/', '/blog/']
        all_links, bad_links = {}, []
        try:
            for sp in seed_pages:
                goto(sp)
                page.wait_for_timeout(400)
                hrefs = page.evaluate("""() => Array.from(document.querySelectorAll('a[href]'))
                    .map(a => a.getAttribute('href')).filter(h => h && h.startsWith('/'))""")
                for h in hrefs:
                    u = urllib.parse.urlparse(h)
                    if u.path.startswith('/' + SLUG + '/') or u.path == '/' + SLUG:
                        all_links[u.path] = sp
            paths = sorted(all_links)
            fetched = page.evaluate("""async (paths) => {
              const out = [];
              for (let i = 0; i < paths.length; i += 4) {
                const rs = await Promise.all(paths.slice(i, i + 4).map(async (u) => {
                  for (let a = 0; a < 2; a++) {
                    try { const r = await fetch(u, {signal: AbortSignal.timeout(12000)}); return {u, status: r.status}; }
                    catch (e) { if (a === 1) return {u, status: 0}; }
                  }
                }));
                out.push(...rs);
              }
              return out;
            }""", paths)
            bad_links = [(x['u'], 'HTTP %s (来源 %s)' % (x['status'], all_links.get(x['u'], '')))
                         for x in fetched if x['status'] != 200]
            rows = [('发现唯一站内链接', str(len(all_links)), 'PASS'),
                    ('非 200 链接数', str(len(bad_links)), 'PASS' if not bad_links else 'FAIL')]
            for lp, info in bad_links[:10]:
                rows.append((lp, info, 'FAIL'))
            evidence(c, '全站站内链接巡检', rows)
            if bad_links:
                c.fail('%d 个非 200 链接: %s' % (len(bad_links), bad_links[:3]))
        except Exception as e:
            c.fail(str(e))
        finish(c, 'unique_links=%d bad=%d' % (len(all_links), len(bad_links)))

        # TC-17 JS 异常
        c = new_case('TC-17', 'JS 异常审计', 'pageerror / console.error 数量为 0')
        current['id'] = c.id
        rows = [('错误总数', str(len(JS_ERRORS)), 'PASS' if not JS_ERRORS else 'FAIL')]
        for i, (cid, kind, txt) in enumerate(JS_ERRORS[:8], 1):
            rows.append(('#%d %s %s' % (i, cid, kind), txt, 'FAIL'))
        evidence(c, 'JS 异常审计', rows)
        if JS_ERRORS:
            c.fail('%d 个 JS 错误' % len(JS_ERRORS))
        finish(c, 'JS_ERRORS=%d' % len(JS_ERRORS))

        browser.close()

    passed = sum(1 for r in results if r['status'] == 'PASS')
    failed = sum(1 for r in results if r['status'] == 'FAIL')
    L = ['# %s 文档站浏览器自动化测试报告' % SITE_NAME, '',
         '**测试时间**：' + started,
         '**测试地址**：' + BASE,
         '**测试工具**：Playwright 驱动 Chromium（headless_shell），逐步截图',
         '**用例总数**：%d  **通过**：%d  **失败**：%d  **通过率**：%.1f%%' % (
             len(results), passed, failed, 100.0 * passed / max(1, len(results))), '',
         '## 用例明细', '']
    for r in results:
        L += ['### %s %s' % (r['id'], r['name']), '',
              '- **状态**：%s' % r['status'], '- **预期**：%s' % r['expected'],
              '- **实际**：%s' % r['actual'], '']
        for i, s in enumerate(r['steps'], 1):
            line = '%d. %s' % (i, s['desc'])
            if s.get('note'):
                line += '（%s）' % s['note']
            if s.get('shot'):
                line += '  ![%s](screenshots/%s)' % (s['desc'], s['shot'])
            L.append(line)
        L.append('')
    with open(os.path.join(OUT_DIR, 'report.md'), 'w') as f:
        f.write('\n'.join(L))
    print('\nSUMMARY total=%d pass=%d fail=%d -> %s' % (
        len(results), passed, failed, os.path.join(OUT_DIR, 'report.md')))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
