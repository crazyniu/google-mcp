# google-mcp

一个本机运行的 MCP 服务（stdio），只做 [Composio](https://composio.dev) 做不了的部分：**AdMob**、**Google Play**，
以及 **Google Analytics 4 的编辑**（Composio 的默认连接不能编辑）。Google Ads、Analytics 查询、YouTube、Drive 等走 Composio。

直接调 Google 官方 REST 接口，用账号主人自己的 OAuth 客户端授权。

## 工具

| 产品 | 只读 | 修改（默认只预览） |
|---|---|---|
| Analytics 4 | — | `ga_create_custom_dimension` `ga_create_custom_metric` `ga_create_key_event` |
| AdMob | `admob_inventory` `admob_report` | `admob_create_ad_unit` |
| Google Play | `play_overview` `play_reviews` `play_vitals` | `play_release` `play_update_listing` `play_upload_images` `play_reply_review` |

限制：

- AdMob 官方接口没有修改、删除广告位的方法；新建广告位的接口可能只对 Google 白名单账号开放。
- Play 接口不能新建应用，部分问卷和声明只能在网页后台填；评论接口只给最近一周有文字的评论。

## 防误操作

- 修改类工具默认 `apply=false`，账号主人同意后才用 `apply=true`。它们标了 `destructiveHint`，不要在客户端里设成自动放行。
- 发版和商店文案默认在“有改动正在审核中”时报错，不撤掉审核；要撤掉重送得显式传 `cancel_in_review=true`。
- 发版预览不上传文件；分阶段发布时保留正在全量发布的版本。
- 每次执行的修改追加到 `~/.config/google-mcp/changes.jsonl`。

## 安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。

1. 在一个 Google Cloud 项目里启用接口：

   ```bash
   gcloud services enable analyticsadmin.googleapis.com admob.googleapis.com \
     androidpublisher.googleapis.com playdeveloperreporting.googleapis.com --project <项目ID>
   ```

2. 同一项目里建“桌面应用”类型的 OAuth 客户端，下载的 JSON 存为 `~/.config/google-mcp/client.json`（权限 600）。
3. 参照 [`config.example.json`](config.example.json) 写 `~/.config/google-mcp/config.json`。
4. 授权（浏览器可以在另一台机器上）：

   ```bash
   uv run google-mcp auth start            # 打开打印出的链接并同意
   uv run google-mcp auth finish           # 粘贴跳转后打不开的 127.0.0.1 完整网址
   uv run google-mcp check                 # 只读自检
   ```

5. 注册到 MCP 客户端。以 Claude Code 为例（新开的会话生效）：

   ```bash
   claude mcp add --scope user google -- uv run --quiet --frozen --directory <本仓库绝对路径> google-mcp
   ```

环境变量 `GOOGLE_MCP_HOME` 换配置目录，`GOOGLE_MCP_CREDENTIALS` 换凭据文件。

## 开发

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
