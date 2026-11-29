# 智校生活 AI 聊天助手

运行在钉钉智校生活电子班牌上的 Python AI 助手。程序轮询班牌聊天历史，调用 DeepSeek、Xiaomi MiMo 或 Kimi 回复，并支持 Kimi 联网搜索、天气、NBA、电子宠物、定时任务、ntfy 联系人转发和微信通知 Webhook。

完整交接说明见 [PROJECT_GUIDE.md](PROJECT_GUIDE.md)。新接手的人应先读该文件，再修改代码。

## 快速开始

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python bot.py
```

`.env` 必须填写聊天平台登录信息和模型密钥，不能提交到 Git。终端测试使用：

```bash
python terminal_chat.py
```

终端模式使用独立数据库，不启动 ntfy 和微信 Webhook，也不会向真实班牌发送消息。

## 核心文件

`bot.py`：正式入口，轮询、发送回复、执行任务并启动 Webhook。

`terminal_chat.py`：终端模拟入口。

`ai_service.py`：命令分发、帮助信息和普通 AI 对话。

`chat_api.py`：班牌接口、登录状态和 103 自动恢复。

`message_processor.py`：拉取消息和去重。

`deepseek_api.py`：DeepSeek/MiMo/Kimi 聊天切换、重试、编码清理和 tool_call 处理。

`weather.py`：天气查询。

`web_search.py`：Kimi Basic、Kimi Pro 联网搜索兼容逻辑。

`nba.py`：独立 NBA 模块，使用 RapidAPI，不经过 AI；详见 [NBA.md](NBA.md)。

`pet.py`：电子宠物和任务数据。

`database.py`：SQLite 数据、设置、聊天记录和任务。

`message_bridge.py`、`message_sender.py`：ntfy 联系人通道和 150 字拆分。

`wechat_webhook.py`：接收手机转发器的微信通知，筛选班主任消息后直接发班牌。

`monitor.py`：独立接口监控程序。

## 常用命令

```text
/help
/model
/switch chat deepseek
/switch chat xiaomimimo
/switch chat kimi
/switch search kimi_basic
/switch search kimi_pro
/weather
/weather hourly
/weather day 7
/weather date 11.22
/search 内容
/price 内容
/nba
/nba date 1126
/nba team Lakers
/pet
/stats
```

模块帮助：`/task help`、`/weather help`、`/nba help`、`/m help`、`/mset help`、`/search help`、`/price help`、`/model help`、`/stats help`。

`/switch chat` 和 `/switch search` 可以查看当前选择；`/model` 同时显示聊天模型和搜索模型。Kimi 聊天使用 `MOONSHOT_API_KEY`，Kimi 搜索使用同一个 Key；Basic 和 Pro 分别对应 Kimi 的两个搜索接口。

## 定时任务

```text
/task HH:MM 内容
/task list
/task cancel 编号
/task pause 编号
/task resume 编号
```

也支持“每天 07:30 背单词”等自然语言任务。`bot.py` 主循环负责执行到期任务。

## ntfy 联系人

```text
/mset 主题名
/m 消息内容
/mset off
```

`/m` 发送给当前联系人，对方回复会转发回班牌。监听只在 `bot.py` 启动，终端模式不监听。

## 微信 Webhook

短信转发器选择 POST，消息模板填写：

```json
{"text":"[msg]"}
```

`.env` 配置：

```env
WECHAT_WEBHOOK_HOST=0.0.0.0
WECHAT_WEBHOOK_PORT=8080
WECHAT_WEBHOOK_SECRET=自己设置的随机字符串
WECHAT_WEBHOOK_KEYWORD=班主任
```

请求地址：

```text
https://你的域名/wechat-webhook/你的secret
```

只包含“班主任”的通知会被转发，直接调用班牌接口，不经过 AI。内网运行时需要 Cloudflare Tunnel 等固定 HTTPS 入口；公网服务器可用反向代理转发到 8080。

## 配置和数据

配置模板在 `.env.example`。重要变量包括 `POLL_INTERVAL`、`FAST_POLL_INTERVAL`、`AI_SEND_ENABLED`、`DEEPSEEK_API_KEY`、`MIMO_API_KEY`、`MOONSHOT_API_KEY`、`KIMI_MODEL`、`RAPIDAPI_NBA_KEY`、`NTFY_TOPIC` 和 `WECHAT_WEBHOOK_*`。当前班牌历史接口默认每 1 秒轮询一次；不要再低于 1 秒，避免触发接口限流。

`.env`、SQLite 数据库、日志和临时附件都不应提交。正式机器人和终端模拟使用不同数据库。

## 测试和排查

```bash
python -m py_compile *.py
python -m unittest discover
git diff --check
```

修改真实发送功能时，优先使用终端模式或关闭 `AI_SEND_ENABLED` 测试。103 错误检查登录信息；模型编码错误检查 `deepseek_api.py`；ntfy 问题检查主题和 HTTPS；Webhook 问题检查 bot、端口、Tunnel 和 secret；NBA 问题检查 RapidAPI key 和额度。

接手时建议先读本文件，再读 `config.py`、`ai_service.py`、`bot.py` 和对应功能模块。新增命令时同时更新命令表、模块帮助和测试。
