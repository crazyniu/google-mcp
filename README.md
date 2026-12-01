# google-mcp

一个本机运行的 MCP 服务（stdio），让 Claude Code 等客户端管理 **Google Ads**、查询 **Google Analytics 4** 和 **AdMob**。
直接调 Google 官方 REST 接口，用账号主人自己的 OAuth 客户端授权，不经过第三方服务。

## 工具

| 分类 | 只读 | 修改（默认只预览） |
|---|---|---|
| Google Ads | `ads_list_accounts` `ads_campaigns` `ads_query` | `ads_set_campaign_status` `ads_set_ad_group_status` `ads_rename_campaign` `ads_set_budget` `ads_set_target_cpi` `ads_set_ad_texts` `ads_change_ad_asset` `ads_change_location` `ads_create_app_campaign` `ads_remove_campaign` |
| Analytics 4 | `ga_list_properties` `ga_report` `ga_realtime_report` `ga_metadata` `ga_property_settings` | `ga_create_custom_dimension` `ga_create_custom_metric` `ga_create_key_event` |
| AdMob | `admob_inventory` `admob_report` | `admob_create_ad_unit` |

限制：

- AdMob 官方接口没有修改、删除广告位的方法；新建广告位的接口可能只对 Google 白名单账号开放。
- `ads_create_app_campaign` 只建 Google Play 应用安装系列。
- 不含 Google Play 发版、YouTube。

## 防误操作

- 修改类工具默认 `apply=false`：Ads 走 Google 的 `validateOnly` 校验，GA 和 AdMob 只做本地检查和预览。账号主人同意后才用 `apply=true`。
- 修改类工具标了 `destructiveHint`。不要在客户端里把它们设成自动放行。
- 启用中的每日预算合计不超过 `config.json` 的 `ads.daily_budget_cap`（账号货币）。没写上限时，不能启用、加预算、新建系列；调低预算和暂停总是可以。
- 新建系列一律是暂停状态；花过钱的系列不删；不改共享预算；不删最后一个投放地区。
- 每次执行的修改追加到 `~/.config/google-mcp/changes.jsonl`。

预算上限写在本机文件里，能改本机文件的程序也能改它。它防的是手误和模型误操作，不是权限隔离；账户级的兜底请在 Google Ads 后台设置。

## 安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。

1. 在一个 Google Cloud 项目里启用接口：

   ```bash
   gcloud services enable googleads.googleapis.com analyticsadmin.googleapis.com \
     analyticsdata.googleapis.com admob.googleapis.com --project <项目ID>
   ```

2. 同一项目里建“桌面应用”类型的 OAuth 客户端，下载的 JSON 存为 `~/.config/google-mcp/client.json`（权限 600）。
3. 参照 [`config.example.json`](config.example.json) 写 `~/.config/google-mcp/config.json`。
4. 授权（浏览器可以在另一台机器上）：

   ```bash
   uv run google-mcp auth start            # 打开打印出的链接并同意
   uv run google-mcp auth finish           # 粘贴跳转后打不开的 127.0.0.1 完整网址
   uv run google-mcp check                 # 只读自检
   ```

5. 注册到 Claude Code（新开的会话生效）：

   ```bash
   claude mcp add --scope user google -- uv run --quiet --frozen --directory <本仓库绝对路径> google-mcp
   ```

环境变量 `GOOGLE_MCP_HOME` 换配置目录，`GOOGLE_MCP_CREDENTIALS` 换凭据文件。

## 开发

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
