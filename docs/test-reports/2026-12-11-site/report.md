# OPIC 3FS 文档站浏览器自动化测试报告

**测试时间**：2026-12-11 13:40:24
**测试地址**：https://project-opic.github.io/opic-3fs
**测试工具**：Playwright 驱动 Chromium（headless_shell），逐步截图
**用例总数**：17  **通过**：17  **失败**：0  **通过率**：100.0%

## 用例明细

### TC-01 首页加载

- **状态**：PASS
- **预期**：HTTP 200，标题含站点名，四大板块可见
- **实际**：OPIC 3FS — 智算文件系统发行版

1. 打开首页并整页截图（HTTP 200）  ![打开首页并整页截图](screenshots/TC-01/S01.png)

### TC-02 文档索引

- **状态**：PASS
- **预期**：HTTP 200，至少 8 个文档卡片
- **实际**：见各步骤截图

1. 打开文档索引  ![打开文档索引](screenshots/TC-02/S01.png)

### TC-03 设计索引

- **状态**：PASS
- **预期**：HTTP 200，包含 ADR-001/002/003 链接
- **实际**：见各步骤截图

1. 打开设计索引  ![打开设计索引](screenshots/TC-03/S01.png)

### TC-04 贡献指南

- **状态**：PASS
- **预期**：SDD 与工作记忆两页可访问
- **实际**：见各步骤截图

1. 打开工作记忆规范页  ![打开工作记忆规范页](screenshots/TC-04/S01.png)

### TC-05 博客索引与文章

- **状态**：PASS
- **预期**：索引与发布公告均可访问
- **实际**：见各步骤截图

1. 打开博客索引  ![打开博客索引](screenshots/TC-05/S01.png)

### TC-06 文档全量巡检

- **状态**：PASS
- **预期**：9 个 docs 子页全部 200 且正文非空
- **实际**：见各步骤截图

1. 巡检 /docs/overview/（HTTP 200）  ![巡检 /docs/overview/](screenshots/TC-06/S01.png)
2. 巡检 /docs/domain/（HTTP 200）  ![巡检 /docs/domain/](screenshots/TC-06/S02.png)
3. 全部 9 页 200，正文均超过 150 字符

### TC-07 ADR 三篇

- **状态**：PASS
- **预期**：ADR-001/002/003 可访问且含“被否决的备选”
- **实际**：见各步骤截图

1. 打开 ADR-001  ![打开 ADR-001](screenshots/TC-07/S01.png)

### TC-08 离线全文搜索

- **状态**：PASS
- **预期**：输入关键词能出现结果
- **实际**：见各步骤截图

1. 搜索「FoundationDB」并等待结果（结果条目: 4）  ![搜索「FoundationDB」并等待结果](screenshots/TC-08/S01.png)

### TC-09 外观切换

- **状态**：PASS
- **预期**：Slate 预设与暗色模式更新 <html> 属性
- **实际**：见各步骤截图

1. 切换为 Slate 暗色模式  ![切换为 Slate 暗色模式](screenshots/TC-09/S01.png)

### TC-10 机读输出

- **状态**：PASS
- **预期**：llms.txt 含站点名，首页与文档页有 Markdown 输出
- **实际**：见各步骤截图

1. 机读输出检查  ![机读输出检查](screenshots/TC-10/S01.png)

### TC-11 品牌回根

- **状态**：PASS
- **预期**：子页点击 Logo 回到站点根，无双路径
- **实际**：见各步骤截图

1. 从参考手册点击 Logo 回到根入口（最终 URL: https://project-opic.github.io/opic-3fs/）  ![从参考手册点击 Logo 回到根入口](screenshots/TC-11/S01.png)

### TC-12 无双路径链接

- **状态**：PASS
- **预期**：首页与文档索引不含 /slug/slug/
- **实际**：bad=0

1. 双路径链接检查  ![双路径链接检查](screenshots/TC-12/S01.png)

### TC-13 栏目索引与无尾斜杠跳转

- **状态**：PASS
- **预期**：/docs/ /design/ /contribute/ /blog/ 均 200，/design 跳转 /design/
- **实际**：见各步骤截图

1. 无尾斜杠 /design 跳转（最终 URL: https://project-opic.github.io/opic-3fs/design/）  ![无尾斜杠 /design 跳转](screenshots/TC-13/S01.png)

### TC-14 内容完整性

- **状态**：PASS
- **预期**：项目定位页含“职责/边界/架构”等结构内容
- **实际**：见各步骤截图

1. 打开项目定位页  ![打开项目定位页](screenshots/TC-14/S01.png)

### TC-15 栏目卡片逐一点击

- **状态**：PASS
- **预期**：/docs/ /design/ /contribute/ /blog/ 全部卡片带尾斜杠且点击后到达正确页面
- **实际**：见各步骤截图

1. 点击 /docs/ 首张卡片「项目定位」（到达 https://project-opic.github.io/opic-3fs/docs/overview/）  ![点击 /docs/ 首张卡片「项目定位」](screenshots/TC-15/S01.png)
2. 点击 /design/ 首张卡片「ADR-001」（到达 https://project-opic.github.io/opic-3fs/design/adr-001/）  ![点击 /design/ 首张卡片「ADR-001」](screenshots/TC-15/S02.png)
3. 点击 /contribute/ 首张卡片「SDD 工作流」（到达 https://project-opic.github.io/opic-3fs/contribute/sdd-workflow/）  ![点击 /contribute/ 首张卡片「SDD 工作流」](screenshots/TC-15/S03.png)
4. 点击 /blog/ 首张卡片「文档站上线」（到达 https://project-opic.github.io/opic-3fs/blog/2026-12-11-docs-launch/）  ![点击 /blog/ 首张卡片「文档站上线」](screenshots/TC-15/S04.png)
5. 栏目卡片点击汇总  ![栏目卡片点击汇总](screenshots/TC-15/S05.png)

### TC-16 全站站内链接巡检

- **状态**：PASS
- **预期**：首页及主要栏目页所有 /opic-3fs/ 站内链接均返回 200
- **实际**：unique_links=31 bad=0

1. 全站站内链接巡检  ![全站站内链接巡检](screenshots/TC-16/S01.png)

### TC-17 JS 异常审计

- **状态**：PASS
- **预期**：pageerror / console.error 数量为 0
- **实际**：JS_ERRORS=0

1. JS 异常审计  ![JS 异常审计](screenshots/TC-17/S01.png)
