# 智校生活 AI 聊天助手

运行在钉钉智校生活电子班牌上的 Python AI 助手。程序轮询班牌聊天历史，调用 DeepSeek、Xiaomi MiMo、Kimi 或蚂蚁数科 MaaS 回复，并支持 Kimi 联网搜索、天气、NBA、电子宠物、定时任务、ntfy 联系人转发和微信通知 Webhook。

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

`message_processor.py`：拉取消息、去重、过滤语音/空消息，并在新账号首次轮询时记录历史水位线避免回复旧消息。

`message_assembler.py`：把带续行符的连续消息拼成一条。

`deepseek_api.py`：DeepSeek/MiMo/Kimi/蚂蚁 MaaS 聊天切换、重试、编码清理和 tool_call 处理。

`preferences.py` / `preferences.md`：长期偏好注入。`preferences.md` 里手写规矩，启动或每轮对话都会按文件修改时间自动读入，追加到系统提示后面；改完不用重启。

`weather.py`：天气查询。

`web_search.py`：Kimi Basic、Kimi Pro 联网搜索兼容逻辑。

`nba.py`：独立 NBA 模块，数据来自 ESPN `site.web.api` 记分牌（TheSportsDB、RapidAPI 依次兜底），不经过 AI；详见 [NBA.md](NBA.md)。

`pet.py`：电子宠物和任务数据。

`database.py`：SQLite 数据、设置、聊天记录和任务。

`message_bridge.py`、`message_sender.py`：ntfy 联系人通道和 150 字拆分。

`wechat_webhook.py`：接收手机转发器的微信通知，识别发送者用户名并清理元数据后直接发班牌（不再按内容关键词过滤）。

`web_admin.py`、`web_admin.html`：Web 控制台，查看状态、切换开关和模型，以及「模拟消息」页（双向模拟发送）。
`recall.py`：`/撤回` 命令，按发送记录匹配并撤回机器人最近消息。
`simulate.py`：模拟消息与平台历史预览逻辑。
`模拟消息操作模板.md`：模拟双向消息的标准流程和话术模板。

`runtime_switches.py`：运行期开关，Web 控制台和班牌命令共用、即时生效。

`monitor.py`：独立接口监控程序。

`ddns.py`：公网 IP 变化时更新 Cloudflare A 记录，独立运维脚本。

## 常用命令

```text
/help
/model
/switch chat deepseek
/switch chat xiaomimimo
/switch chat kimi
/switch chat maas
/switch search kimi_basic
/switch search kimi_pro
/weather
/weather hourly
/weather day 7
/weather date 11.22
/search 内容
/price 内容
/nba
/nba today
/nba date 1126
/nba team Lakers
/pet
/stats
/lyrics 晴天 周杰伦
/qitian
/qitian list all
/xuekao
/ipconfig
/web
/撤回
/撤回 2
```

`/ipconfig` 直接探测当前出口公网 IP（绕过代理，缓存 30 秒），并顺带给出 `home.dukeym.xyz` 的校外直连地址，方便在面板上确认 IP 有没有变。

模块帮助：`/task help`、`/weather help`、`/nba help`、`/m help`、`/mset help`、`/search help`、`/price help`、`/lyrics help`、`/qitian help`、`/xuekao help`、`/model help`、`/stats help`、`/web help`。`/help` 只列一级命令，二级用法用 `/xxx help` 看（也支持 `/help qitian`）。

歌词不走大模型（模型会以版权为由拒答），`/lyrics 歌名 歌手` 或直接说「晴天歌词」都行，实际是去 QQ 音乐 / 网易云 / LRCLIB 直查。细节见 `PROJECT_GUIDE.md` 4.2。

`/qitian` 查七天学堂成绩（`/qitian help` 看二级用法），数据来自手机上的成绩中心服务 `qitian-board`（8770，公网 `score.dukeym.xyz`），受 `config.QITIAN_ALLOWED_ACCOUNTS` 白名单限制：默认只有 `default`（杜酉莫家长）和 `dym` / `duyoumo_gege`（杜酉莫哥哥）能看，`jbx` 会收到「无权查看」。七天学堂 token 会因异地登录失效，失效后用手机侧脚本 `~/qt-token-sync.sh` 从 App 存储里同步最新 token。

`/switch chat` 和 `/switch search` 可以查看当前选择；`/model` 同时显示聊天模型和搜索模型。Kimi 聊天使用 `MOONSHOT_API_KEY`，Kimi 搜索使用同一个 Key；Basic 和 Pro 分别对应 Kimi 的两个搜索接口。Kimi 聊天模型由 `KIMI_MODEL` 决定，默认 `kimi-k3`（`kimi-k3.1-pro` 是推理模型，慢且容易限流；`moonshot-v1-8k` 已下架）。

## 分段发送（长消息续行）

班牌输入框字数有限，长内容可以分几条发：**行尾加一个反斜杠 `\`（中文输入法的全角 `＼` 也认）表示"这段还没说完"**，最后一段不带反斜杠，机器人把几段拼成一条再处理。

```text
第 1 条：请帮我总结下面这段通知，重点是时间和地点\
第 2 条：本周五下午三点在报告厅召开家长会，请各位家长\
第 3 条：准时参加，会前十分钟签到。
```

- 中间几段不会有任何回复，只有最后一段收尾后回一次，不刷屏。
- 只有普通文本拼接；`/` 开头的命令优先执行，没拼完的内容会被丢弃并提示一句。
- 默认 120 秒没有下文就放弃（`MESSAGE_SEGMENT_TIMEOUT`），拼接总长上限 2000 字（`MESSAGE_SEGMENT_MAX_CHARS`），超限整段作废。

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
/mset 主题名 -H
/mset -H 主题名
/m 消息内容
/mset off
```

`/m` 发送给当前联系人，对方回复会转发回班牌。监听只在 `bot.py` 启动，终端模式不监听。

绑定后默认只接收之后的新消息。加上 `-H`、`-hist` 或 `-history` 会在绑定后补发当天 0 点以来 ntfy 缓存的消息，选项放在主题名前后都可以；已经转发过的消息会自动去重。`/mset -h` 可查看模块帮助。

### 自建 ntfy 服务（国内访问）

`ntfy.sh` 在国内时通时不通，所以服务端已经自建了一个 ntfy 实例，公网地址 `https://ntfy.dukeym.xyz`，通过 Cloudflare Tunnel 暴露，只改 `.env` 里的 `NTFY_BASE_URL` 即可切换，代码无需改动。

手机端需要在 ntfy App 里把 **Server URL** 改成 `https://ntfy.dukeym.xyz`（或直接在浏览器 / 微信里打开 `https://ntfy.dukeym.xyz/主题名` 收发），主题名不变。部署细节见 [NTFY.md](NTFY.md)。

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
# 留空=转发器发来的通知全部转发；填写关键字才按内容过滤
WECHAT_WEBHOOK_KEYWORD=
```

请求地址：

```text
https://你的域名/wechat-webhook/你的secret
```

转发器发来的通知会全部转发（`WECHAT_WEBHOOK_KEYWORD` 留空即不按内容过滤）；服务端自动识别发送者用户名并清理短信转发器元数据，直接调用班牌接口，不经过 AI。内网运行时需要 Cloudflare Tunnel 等固定 HTTPS 入口；公网服务器可用反向代理转发到 8080。

## 验证码短信 Webhook

同一个 8080 服务上另开了一个路径收验证码短信，转发器里选 POST、模板同上：

```json
{"text":"[msg]"}
```

想带上发送方号码就用 `{"text":"[from]: [msg]"}`（服务端会识别 `号码: 正文` 的格式）。

请求地址（secret 留空时沿用 `WECHAT_WEBHOOK_SECRET`）：

```text
https://你的域名/sms-webhook/你的secret
```

`.env` 配置：

```env
SMS_WEBHOOK_SECRET=
# 留空=短信全部转发；填关键字（支持正则，多个词用 | 分隔）才按内容过滤
SMS_WEBHOOK_KEYWORD=验证码|校验码|动态码|动态密码|确认码|verification code
```

命中关键词的短信会带 `[短信] 号码 时间`（没号码时为 `[短信] 时间`）抬头发到班牌，不经过 AI；关键词不匹配的直接忽略（返回 `ignored`）。

## Web 控制台

`bot.py` 启动时会同时起一个 Flask 控制台，默认监听 `127.0.0.1:8081`，不阻塞轮询：

```text
http://127.0.0.1:8081
```

首次打开会要求输入用户名和密码（`.env` 里的 `WEB_ADMIN_USER` / `WEB_ADMIN_PASSWORD`），登录后 7 天内免密，右上角「退出」可以立即注销。

界面是「顶部标题 + 左侧边栏 + 内容区」的布局，所有功能入口（含服务状态、班牌账号切换、退出登录）都在侧边栏，边栏切换 9 个页面：

- 概览：8 张状态卡（服务状态、轮询间隔、消息总数、今日消息、当前模型、开关数、最后一条、PID）+ 常用开关 + 最近 5 条消息（始终是最新的 5 条，首页也会自动刷新）。
- 功能开关：AI 回复发送、联网搜索、每日天气推送、定时任务推送，改完立即生效，不用重启。
- 聊天模型、搜索模型：DeepSeek / 小米 MiMo / Kimi / 蚂蚁 MaaS，Kimi Basic / Pro，和 `/switch` 命令共用同一份状态。
- 消息记录、运行日志：条数可下拉切换（15/30/50 条、80/200/500 行）。
- 模拟消息（仅管理员）：模拟学生班牌端 / 家长端互相发消息，支持两个方向、单条最多 150 字，并从平台读取最近 30 条记录预览；详细用法和话术模板见 `模拟消息操作模板.md`。
- 网页终端（仅管理员）：侧边栏内嵌 xterm.js 的 Web SSH 终端，直接打开服务器 root shell，在外面也能应急修机器；支持断线重连、调整窗口大小，最多 4 个会话，4 小时无操作自动结束，访客账号不可见也不能调用。
- 账号：当前身份（默认「杜酉莫家长」，取 `WEB_ACCOUNT_NAME`），侧边栏底部可切换；下半部分是改密码表单，填原密码 + 两遍新密码即可，改完立即生效。
- 访客账号：默认 `jbx` / `123456`（`WEB_GUEST_USER` / `WEB_GUEST_PASSWORD`，只在首次建号时用一次），登录后只看到「概览」和「账号」两页，看不到开关、模型、消息记录、网页终端和别的班牌账号；在「账号」页可以自己改密码，改完就落库，`.env` 里的初始密码不再生效。

手机上（≤820px）是 Material 风格抽屉：顶栏左侧汉堡按钮，点开后侧边栏从左边滑出，遮罩点击即收。

`.env` 配置：

```env
WEB_ADMIN_ENABLED=true
WEB_ADMIN_HOST=127.0.0.1
WEB_ADMIN_PORT=8081
WEB_ADMIN_USER=admin
WEB_ADMIN_PASSWORD=自己设置的登录密码
WEB_ACCOUNT_NAME=杜酉莫家长
# 访客登录账号（可选）：只在第一次建号时生效，之后用页面里的改密码
WEB_GUEST_USER=jbx
WEB_GUEST_PASSWORD=123456
```

登录账号存在 `chat_bot.db` 的 `web_users` 表（密码只存 PBKDF2 哈希），所以改过密码以后 `.env` 里的值不再是口令，只当作首次建号的种子。

班牌账号存在 `chat_bot.db` 的 `chat_accounts` 表：`.env` 里原来的 `CHAT_* / UNIT_GUID / GUARDIAN_ID / STUDENT_* / LOGIN_GUID / DING_CORP_ID` 只在首次启动时建成 `id=default`（`owner=WEB_ADMIN_USER`）的默认账号；之后可以往表里加多个班牌账号（`owner` 填所属登录账号），`bot.py` 会为每个启用的账号分别轮询和回复，管理员在控制台能看到全部、访客只能看到自己名下的。Cookie 过期时 `chat_api.py` 会用 `authorization` 调登录接口 `V4LoginByDingUserId` 换新的 `acw_tc` 并写回数据库，另外每 `COOKIE_REFRESH_INTERVAL` 秒（默认 1500）主动刷新一次。

`WEB_ADMIN_HOST` 不是 `127.0.0.1` 时必须设置 `WEB_ADMIN_PASSWORD`，否则控制台拒绝启动。公网访问沿用现有 Cloudflare Tunnel，加一条 ingress 指向 `127.0.0.1:8081` 即可；打开域名登录一次，之后 7 天内免密。

## 域名与 DDNS

`home.dukeym.xyz` 是家里公网 IP 的直连入口（Cloudflare 上是一条 **DNS only 的 A 记录**，不走橙云），用来从校外按端口访问：

- `http://home.dukeym.xyz:8081/` 网页控制台
- `http://home.dukeym.xyz:8770/health` 成绩服务

家宽是动态 IP，`ddns.py` 每 5 分钟核对一次出口 IP，变了才改 Cloudflare（IP 未变不碰接口）。手机上由 `/etc/init.d/ddns` 拉起 `ddns_loop.sh` 常驻，`startall.sh` 里已包含它。

**注意**：这条走 HTTP 明文，登录密码在公网上是裸传的，日常用请走 `https://zxsh.dukeym.xyz` 那条隧道；DDNS 这条只当机房里隧道被墙/太慢时的备用入口。

## 长期偏好（preferences.md）

想固定「回答别客套」「成绩只给本人看」这类规矩，直接改项目根目录的 `preferences.md`：

- 一行一条，越短越好；单文件上限 4000 字，超了尾部会被截掉。
- `preferences.py` 按文件修改时间缓存，存盘后下一轮对话自动生效，**不用重启 bot**。
- 文件不存在或读不出来时静默跳过，不影响聊天。

## 配置和数据

配置模板在 `.env.example`。重要变量包括 `POLL_INTERVAL`、`FAST_POLL_INTERVAL`、`AI_SEND_ENABLED`、`DEEPSEEK_API_KEY`、`MIMO_API_KEY`、`MOONSHOT_API_KEY`、`KIMI_MODEL`、`RAPIDAPI_NBA_KEY`、`THESPORTSDB_KEY`、`NTFY_TOPIC`、`WECHAT_WEBHOOK_*` 和 `WEB_ADMIN_*`。班牌历史接口默认每 10 秒轮询一次，上课前后等高峰时段（`FAST_POLL_WINDOWS`）用 `FAST_POLL_INTERVAL`，默认 3 秒；不要再低于 1 秒，避免触发接口限流。

`.env`、SQLite 数据库、日志和临时附件都不应提交。正式机器人和终端模拟使用不同数据库。

## 测试和排查

```bash
python -m py_compile *.py
python -m unittest discover
git diff --check
```

修改真实发送功能时，优先使用终端模式或关闭 `AI_SEND_ENABLED` 测试。103 错误检查登录信息；模型编码错误检查 `deepseek_api.py`；ntfy 问题检查主题和 HTTPS；Webhook 问题检查 bot、端口、Tunnel 和 secret；NBA 问题先确认走的是 `site.web.api.espn.com`（`site.api` 会被 403），再看 TheSportsDB 和 RapidAPI 额度；控制台打不开检查 `WEB_ADMIN_*` 和 8081 端口占用。

接手时建议先读本文件，再读 `config.py`、`ai_service.py`、`bot.py` 和对应功能模块。新增命令时同时更新命令表、模块帮助和测试。
