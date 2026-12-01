# google-mcp

Google Ads、Analytics 4、AdMob、Google Play 的本机 MCP 服务。用法见 `README.md`。

## 硬性约束

1. **只做 Composio 做不了或做不全的**：加新产品前先查 Composio；那边够用的不在这里实现。Ads（要预算保护）和 Analytics（要编辑权限）是账号主人定的例外。
2. **仓库是公开的**：账号 ID、发布商 ID、项目 ID、包名、邮箱、密钥、令牌、报表数据都不进仓库（示例用占位值）。它们放 `~/.config/google-mcp/`。
3. 令牌和客户端密钥不打印、不写进错误信息和日志。
4. 修改类工具：参数带 `apply: bool = False`，注解用 `WRITE`，执行后记 `changes.record`。能让服务端试运行的先试运行。
5. 限制（预算上限、新系列暂停、花过钱不删、默认不打断审核、预览不上传）只能由账号主人决定放宽。不加能原样转发任意写请求的工具。
6. 拼进 URL、GAQL 或资源名的外部输入先校验格式。
7. 对着真实账号验证时只用查询和 `apply=false`；`apply=true` 要账号主人同意具体那一项。

## 结构

`src/google_mcp/`：`server.py` 只放工具定义；`ads.py` `analytics.py` `admob.py` `play.py` 是各产品逻辑；`api.py` 是 HTTP 和错误；`auth.py` 授权。

## 测试

只测防误操作的限制和响应换算（`tests/`，不连网络）。提交前跑 `uv run pytest` 和 `uv run ruff check . && uv run ruff format --check .`。
