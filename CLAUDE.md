# google-mcp

AdMob、Google Play、Analytics 4 编辑操作的本机 MCP 服务。用法见 `README.md`。

## 硬性约束

1. **只做 Composio 做不了或做不全的**：加新产品或工具前先查 Composio，那边够用就用那边的：Google Ads 和 Analytics 查询走 Composio，Analytics 只在这里做编辑。
2. **仓库是公开的**：账号 ID、发布商 ID、项目 ID、包名、邮箱、密钥、令牌、报表数据都不进仓库（示例用占位值）。它们放 `~/.config/google-mcp/`。
3. 令牌和客户端密钥不打印、不写进错误信息和日志。
4. 修改类工具：参数带 `apply: bool = False`，注解用 `WRITE`，执行后记 `changes.record`。能让服务端试运行的先试运行。
5. 限制（默认不打断审核、预览不上传）只能由账号主人决定放宽。不加能原样转发任意写请求的工具。
6. 拼进 URL 或资源名的外部输入先校验格式。
7. 对着真实账号验证时只用查询和 `apply=false`；`apply=true` 要账号主人同意具体那一项。

## 结构

`src/google_mcp/`：`server.py` 只放工具定义；`analytics.py` `admob.py` `play.py` 是各产品逻辑；`api.py` 是 HTTP 和错误；`auth.py` 授权。

## 测试

只测防误操作的限制和响应换算（`tests/`，不连网络）。提交前跑 `uv run pytest` 和 `uv run ruff check . && uv run ruff format --check .`。
