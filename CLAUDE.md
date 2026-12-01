# google-mcp

Google Ads、Analytics 4、AdMob 的本机 MCP 服务。用法见 `README.md`。谷歌相关的 MCP 代码都在这个仓库维护。

## 硬性约束

1. **仓库是公开的**：账号 ID、客户 ID、发布商 ID、项目 ID、邮箱、密钥、令牌、报表数据都不进仓库（示例用占位值）。它们放 `~/.config/google-mcp/`。
2. 令牌和客户端密钥不打印、不写进错误信息和日志。
3. 修改类工具：参数带 `apply: bool = False`，注解用 `WRITE`，执行后记 `changes.record`。能让服务端试运行的（Ads 的 `validateOnly`）必须先试运行。
4. 限制（预算上限、新系列暂停、花过钱不删）只能由账号主人决定放宽。不加能绕过它们的通用写入工具（比如原样转发 mutate）。
5. 拼进 GAQL 或资源名的外部输入先校验格式。
6. 对着真实账号验证时只用查询和 `apply=false`；`apply=true` 要账号主人同意具体那一项。

## 结构

`src/google_mcp/`：`server.py` 只放工具定义；`ads.py` `analytics.py` `admob.py` 是各产品逻辑；`api.py` 是 HTTP 和错误；`auth.py` 授权。

## 测试

只测防误操作的限制和响应换算（`tests/`，不连网络）。提交前跑 `uv run pytest` 和 `uv run ruff check . && uv run ruff format --check .`。
