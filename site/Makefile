# Makefile — opic-3fs 文档站本地预览/构建
HUGO ?= hugo
THEME_DIR ?= /tmp/oink
BIND ?= 0.0.0.0
PORT ?= 9310

.PHONY: dev serve build

# 离线开发：以本地 oink 主题目录替换 Hugo Module（无需访问 Go Proxy）
dev:
	GOWORK=off HUGO_MODULE_WORKSPACE=off HUGO_MODULE_REPLACEMENTS='github.com/pgsty/oink -> $(abspath $(THEME_DIR))' $(HUGO) server --renderToMemory --bind $(BIND) --port $(PORT) --baseURL http://$(BIND):$(PORT)/opic-3fs/

# 在线开发：从 Go Proxy 拉取主题
serve:
	env -u HUGO_MODULE_REPLACEMENTS GOWORK=off HUGO_MODULE_WORKSPACE=off $(HUGO) server --bind $(BIND) --port $(PORT) --baseURL http://$(BIND):$(PORT)/opic-3fs/

build:
	env -u HUGO_MODULE_REPLACEMENTS GOWORK=off HUGO_MODULE_WORKSPACE=off $(HUGO) --cleanDestinationDir --gc --minify --environment production --printPathWarnings
