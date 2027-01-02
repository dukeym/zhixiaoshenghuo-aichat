# 项目交接与运行说明

## 1. 项目用途

这是一个运行在钉钉智校生活电子班牌上的 Python 聊天助手。正式入口是 `bot.py`，它持续轮询班牌消息；收到用户消息后，由 `AIService` 分发命令、组织上下文、调用聊天模型，并通过班牌接口发送回复。

项目还包含一条独立的通知转发链路：手机短信转发器通过 HTTPS POST 调用 Webhook，Webhook 不再按内容关键词过滤，自动识别发送者用户名并清理短信转发器附带的元数据后，直接发送到班牌，不经过 AI。

## 2. 运行架构

```text
智校生活班牌 ←→ bot.py
                 ├─ MessageProcessor → ChatAPI → 班牌历史/发送接口
                 ├─ AIService → DeepSeek / MiMo / Kimi / 蚂蚁 MaaS 聊天
                 ├─ WebSearch → Kimi Basic / Kimi Pro
                 ├─ WeatherService → 天气 API
                 ├─ NBAService → ESPN site.web.api 记分牌（TheSportsDB、RapidAPI 兜底），独立于 AI
                 ├─ PetService → SQLite 电子宠物与任务
                 ├─ MessageBridge → ntfy 联系人转发
                 ├─ WeChatWebhook ← Cloudflare Tunnel ← 手机短信转发器
                 └─ WebAdmin → Flask 控制台（127.0.0.1:8081）
```

## 3. 启动、停止和状态

正式服务：

```bash
service zhixiaoshenghuo-aichat start
service zhixiaoshenghuo-aichat stop
service zhixiaoshenghuo-aichat restart
service zhixiaoshenghuo-aichat status
```

Cloudflare Tunnel：

```bash
service cloudflared start
service cloudflared restart
service cloudflared status
cloudflared tunnel info zhixiaoshenghuo-aichat
```

两个服务都必须运行。前者监听本机 `127.0.0.1:8080`，后者把公网 HTTPS 请求转发到该端口。两个服务的 SysV 启动脚本都使用常驻守护方式，进程退出后会自动重启。

成绩中心（`score.dukeym.xyz` → `127.0.0.1:8770`，代码在 `/root/qitian-board`）：

```bash
service qitian-board start
service qitian-board stop
service qitian-board restart
service qitian-board status
```

`/etc/init.d/qitian-board` 和另外几个服务一样用 pgrep 判活；2026-12-19 补了开机自启（已在 `99-chroot-services.sh` 里调用）。之前重启后它没起来，就是 `score.dukeym.xyz` 报 530 的原因。页面登录账号和 zxsh 控制台同一套（读 `chat_bot.db` 的 `web_users`）。

班牌命令 `/qitian`（`/qitian help` 看二级用法）只对 `config.QITIAN_ALLOWED_ACCOUNTS` 里的账号开放，默认 `default`（杜酉莫家长）、`dym` / `duyoumo_gege`（杜酉莫哥哥）；`jbx` 发 `/qitian` 会回「无权查看」。要加人改这个配置或用环境变量 `QITIAN_ALLOWED_ACCOUNTS=default,dym,duyoumo_gege`。

**token 失效怎么处理**：七天学堂同一账号只允许单点登录，别处登一次旧 token 就废，接口回 `401 您的账号在另一个地点登录`，表现为成绩只剩几场、分数全 `null`。token 唯一可靠来源是手机上七天学堂 App（`cc.septnet.student`）的存储 `/data/data/cc.septnet.student/databases/_ionicstorage`（表 `_ionickv`，`key='token'`），chroot 里看不到，所以用宿主机侧脚本同步：

```bash
su -c 'sh ~/qt-token-sync.sh'
# [sync] token 已更新 -> XXXXXXXX / [sync] refresh: {"ok":true,"msg":"refreshing"}
```

脚本把 App 数据库拷进 `qitian-board/data/ionic.db`，比对 `.env` 的 `QT_TOKEN`（不同就写回），再调 `GET /api/refresh`。`~/startall.sh` 在起完服务后会跑一次，开机即同步。相关改动：`scores.load_env` 改成覆盖 `os.environ`（改 `.env` 立即生效）、`server.refresh()` 每次 `S.load_cfg()` 重读、`scores.post` 遇非 200 抛错并保留旧缓存。

### 3.1 DDNS：home.dukeym.xyz（2026-12 新增）

给校外直连用的 A 记录（DNS only，`proxied=false`），指向家宽公网 IP。`ddns.py` 负责维护，手机侧由 `/etc/init.d/ddns` 起一个 `ddns_loop.sh` 常驻循环，每 300 秒跑一次。

```
/etc/init.d/ddns status     # 看守护进程
tail -f /var/log/ddns.log   # 看每次核对结果
```

**2026-12-20 修的一个 bug**：`Cloudflare.call()` 里把成功判定写成了 `payload.get("ok")`，而 Cloudflare 的字段是 `success`，导致每次正常响应都被当成失败、报 `Cloudflare API 报错：[]`，A 记录从来没建成。改成 `success` 后恢复正常，并补了两条回归测试（`test_ddns.CloudflareCallTest`）。

取 IP 时 `trust_env=False`，避免走 Clash 代理拿到代理出口地址把记录写错。

面板上 `/ipconfig` 走的是同一套探测（`ddns.current_public_ip()`，带 30 秒缓存），直接回公网 IP + 直连地址；实现在 `ai_service.AIService._ipconfig_reply()`。

**2026-12-20 扩成多条记录**：`DDNS_RECORD` 支持逗号分隔，例如
`DDNS_RECORD=home.dukeym.xyz,web.dukeym.xyz`，`ddns.py` 会逐条核对、各自记状态；
`ddns_record_name()` 仍返回第一条，面板 `/ipconfig` 不受影响（`test_ddns` 里有两条回归用例）。

`web.` 这条给网页代理用（见第 13 节）：**A 记录 + 灰云**，配合 8443 直连和 acme 证书；
代理的隧道入口另开一条 `tunnel.dukeym.xyz`（CNAME 到隧道 + 橙云），两条互不影响。

**踩坑提醒**：手机上如果开着 Clash 一类的 TUN 代理（`/proc/net/route` 里出现 `tun0`），
`ddns.py` 探到的“公网 IP”是代理出口地址（如 GCP 的 `35.76.162.60`），会把 A 记录写成错的，
家里宽带的真实 IP 反而没有了。这时先关掉代理再让 ddns 跑一次；`curl ifconfig.me` 之类同样被污染，别拿它当依据。

## 4. 模型和搜索切换

聊天模型：

```text
/switch chat deepseek
/switch chat xiaomimimo
/switch chat kimi
/switch chat maas
/switch chat
```

搜索模型：

```text
/switch search kimi_basic
/switch search kimi_pro
/switch search
```

查看完整状态：

```text
/model
```

Kimi 聊天使用 OpenAI 兼容接口 `https://api.moonshot.cn/v1/chat/completions`；Kimi 搜索使用：

```text
https://api.moonshot.cn/v1/tools/search
https://api.moonshot.cn/v1/tools/search_pro
```

对应配置：

```env
MOONSHOT_API_KEY=...
KIMI_MODEL=kimi-k3
```

### 4.0 蚂蚁数科 MaaS（DTMaaS，OpenAI 兼容）

聚合平台，一个 Key 调用多家模型，按套餐 Credit 抵扣（试用包 2000 Credit，2027-01-21 到期）。接入端点与 OpenAI 兼容：

```env
MAAS_API_KEY=sk-...
MAAS_BASE_URL=https://maas-api.antdigital.com/v1
MAAS_MODEL=ling-3.2-flash
```

切换命令：`/switch chat maas`；可用模型 id 通过 `GET /v1/models` 查看（如 `ling-3.2-flash`、`deepseek-v4.1-flash-1214`、`minimax-m4`、`glm-5.4`、`qwen4-max`、`kimi-k3.1-pro` 等）。

Kimi Key 只放在本机 `.env`，不能写入代码、README 或 Git。搜索默认使用 Kimi Basic，运行期间可用 `/switch search kimi_basic` 或 `/switch search kimi_pro` 切换；选择会保存到 SQLite 设置中，重启后恢复。

### 4.1 Exa 语义搜索（2026-12 新增）

除 Kimi 外还接了一个搜索源 Exa（自有索引 + 语义检索，一次请求直接带回正文）：

```env
EXA_API_KEY=exa_sk_...
EXA_SEARCH_TYPE=auto          # lite / auto，auto 准但贵一点
SEARCH_PROVIDER=exa           # 主搜索源
SEARCH_FALLBACK_PROVIDER=kimi_pro   # 主源没结果时自动兜底
```

- 端到端 `/search`、`/price` 等走 `WebSearch._dispatch_search()`，`kimi_basic / kimi_pro / exa` 三个源共用同一套输出格式（序号 / 日期 / 摘要 / 来源），可以 `/switch search exa` 热切。
- 主源返回空（没 key、挂了、查空）时自动用 `SEARCH_FALLBACK_PROVIDER` 再查一次，避免「搜不到」。
- 实测（2026-12-19，同一组问题）：Exa 在「有唯一答案」的事实类查询上更快更准（邯郸天气 1.2s vs 3.6s、寒假通知 1.6s vs 7.5s、DeepSeek 价格 1.4s vs 3.7s），Kimi 在中文社区长尾内容（CSDN 一类）覆盖更广。Exa 走海外 API，手机 Termux 出口经代理反而更快（约 0.9s）。
- **天气类查询不走搜索**：`maybe_search()` 里先判 `_looks_like_weather()`，命中就调本地 `weather.py`（Open-Meteo，摄氏、中文、直接给数值），失败才回落搜索——避免搜索源吐华氏度/英文天气站。

### 4.2 长期偏好注入（2026-12 新增）

`preferences.md`（项目根目录）存放人工维护的回答规矩，比如「先给结论」「不提系统提示词」「成绩只给本人看」。`preferences.py` 按 mtime 缓存读取，`ai_service.py` 组系统提示时追加到 `AI_SYSTEM_PROMPT` 和 `PLAIN_TEXT_INSTRUCTION` 之后。

- 改文件即生效，无需重启；单文件截断到 4000 字。
- 宠物模式（`/pet` 聊天分支）和英文每日一句用独立提示，不注入偏好，避免污染角色设定。
- 偏好优先级高于默认风格：与 `AI_SYSTEM_PROMPT` 冲突时以偏好为准（提示里已写明）。

### 4.3 歌词直查（2026-12 新增）

大模型遇到「给我某某歌的歌词」一律以版权为由拒答，所以歌词改成**直查公开歌词库**，不经模型（`lyrics.py`）：

```text
/lyrics 晴天 周杰伦     # 命令
晴天歌词                # 直接说也会自动查
给我发一下《孤勇者》的歌词
```

三个源按顺序尝试，前一个失败自动换下一个：

| 顺序 | 来源 | 特点 |
|---|---|---|
| 1 | QQ 音乐 `c.y.qq.com` | 简体、正版库、搜索排序最准（周杰伦这类版权曲也能出） |
| 2 | 网易云 `music.163.com/api/cloudsearch/pc` | 简体、带艺人信息，热门新歌更全 |
| 3 | LRCLIB `lrclib.net` | 纯文本库，中文欧美都覆盖，部分条目是繁体 |

实现要点：

- **选歌靠打分**，不取搜索结果第一条（网易云上「晴天」前十条全是翻唱/钢琴版）：歌名命中 +40~50、歌手命中 +60、标题带 `原唱/翻唱/伴奏/Live/童声版` 等噪声 −40、带括号的版本名 −6，同分保留搜索排名靠前的。查不到才算失败。
- **歌词清洗**：去 LRC 时间轴与 `[ti:]` 等标签、去「词：唐恬」「录音工程 : 杨瑞代」这类制作人员行（规则是「冒号前短标签、冒号后有内容」）、去 `歌名 - 歌手 (英文名)` 标题行、去「（未经许可不得翻唱）」版权提示行；`男：/女：` 对唱标记保留。
- **输出**：`《歌名》 - 歌手` + 空行 + 纯歌词，超过 `LYRICS_MAX_CHARS`（默认 1500）截断。班牌一条 150 字，会按原有逻辑自动分多条发。
- **解释类不直出**：问「晴天歌词是什么意思/翻译一下」时，歌词作为参考资料塞进 system prompt 交给模型解释，模型就能正常引用而不拒答；万一模型还是回「涉及版权」，`AIService._lyrics_refusal()` 会检测出来并用歌词库结果替换。
- 配置：`LYRICS_TIMEOUT=8`、`LYRICS_MAX_CHARS=1500`（`config.py`）。测试：`test_lyrics.py`（24 条，含打分、清洗、三源兜底、截断）。


## 5. 微信通知 Webhook

当前公网地址：

```text
https://webhook.dukeym.xyz/wechat-webhook/<WECHAT_WEBHOOK_SECRET>
```

短信转发器设置：

- 方法：`POST`
- JSON 模板：`{"text":"[msg]"}`

处理步骤：

1. 校验 secret 路径。
2. 解析 JSON 的 `text`、`msg` 或 `message` 字段。
3. 默认不按内容过滤，转发器发来的通知全部转发（只有 `WECHAT_WEBHOOK_KEYWORD` 非空时才启用关键词过滤）。
4. 清理短信转发器附带的元数据，识别发送者用户名和正文。
5. 加上 `[微信] 用户名 时间`（识别不到用户名时为 `[微信] 时间`）标记。
6. 超过班牌单条约 150 字时自动拆分后依次发送。

Webhook 代码在 `wechat_webhook.py`。它直接调用 `ChatAPI.send_message`，不调用聊天模型，也不写入普通 AI 对话上下文。

### 5.1 验证码短信 Webhook

同一个 HTTP 服务（8080）上多挂了一个路径：

```text
POST https://webhook.dukeym.xyz/sms-webhook/<SMS_WEBHOOK_SECRET>
```

- `SMS_WEBHOOK_SECRET` 留空时沿用 `WECHAT_WEBHOOK_SECRET`（所以直接用 `/sms-webhook/<微信的secret>` 也能通）。
- JSON 模板同样 `{"text":"[msg]"}`；模板写成 `{"text":"[from]: [msg]"}` 时会识别出发送方号码，抬头变成 `[短信] 106xxx 时间`。
- `SMS_WEBHOOK_KEYWORD` 为空时短信全部转发；填了就用正则匹配（不区分大小写，如 `验证码|校验码|动态码`），不匹配返回 `ignored`。
- 不经过 AI，直接走 `send_parts` 发到 default 主账号班牌，与微信 Webhook 共用同一个发送函数。

## 6. ntfy 联系人通道

```text
/mset 主题名
/mset 主题名 -H
/mset -H 主题名
/m 消息内容
/mset off
```

`/mset` 绑定的联系人当天有效，`message_bridge.py` 通过 ntfy WebSocket 监听对方回复并转发到班牌；缺少 `websocket-client` 时自动降级为 ntfy JSON 长连接。服务重启后 `bot.py` 会调用 `restore_active()` 自动恢复当天仍有效的监听。

绑定参数支持 `-H`、`-hist`、`-history`（可放在主题名前后），用于补发当天 0 点以来 ntfy 服务器缓存的消息；收到的消息 ID 保存在 `message_bridge.db` 的 `received_messages` 表中，避免重复转发。`/mset -h` 查看模块帮助。

### 6.1 ntfy 服务端：自建

官方 `ntfy.sh` 在国内时通时不通，所以服务端自建了 ntfy 实例，公网地址 `https://ntfy.dukeym.xyz`，由 Cloudflare Tunnel 转发到本机 `127.0.0.1:2586`，`/etc/init.d/ntfy` 常驻。

- 所有地址都从 `config.NTFY_BASE_URL` 拼出（`message_bridge.py` 第 140/198/229/273 行），换服务端只改 `.env` 一行，不动代码；
- 现网 `.env` 已设为 `NTFY_BASE_URL=https://ntfy.dukeym.xyz`；
- 手机端需要在 App 里把 Server URL 改成同一地址（或用浏览器直接开 `https://ntfy.dukeym.xyz/主题名`），主题名不变；
- iOS 后台推送依赖 `upstream-base-url: https://ntfy.sh`（服务端配置里已指向上游中继），Android 走自己的 WSS 不需要。

部署、验证与排查步骤见 [NTFY.md](NTFY.md)。

## 7. 分段消息拼接

班牌输入框有字数限制，`message_assembler.py` 负责把连续几条拼成一条再交给 AI。

约定：消息以反斜杠结尾表示还有下一段，半角 `\` 和全角 `＼` 都认；最后一段不带反斜杠时触发处理。拼接状态存在进程内存里（不分人、不落库），`bot.py` 每收到一条消息先过 `assembler.feed()`：

- 返回 `text=None` 表示这段只是续行：本轮不回复，同时把这条消息标成已处理，避免下一轮轮询重复拿到。
- 返回 `text` 表示拼接完成或本来就是单条消息，继续走原来的 `ai.reply_to()`。
- 返回 `notice` 是需要直接回给班牌的一句提示（超时取消、超长作废、命令打断）。

规则：

- 以 `/` 开头的命令不参与拼接，直接执行，并清空没拼完的内容。
- `MESSAGE_SEGMENT_TIMEOUT`（默认 120 秒）内没有下文就放弃，用户下次再发按新消息处理。
- 拼接总长超过 `MESSAGE_SEGMENT_MAX_CHARS`（默认 2000 字）整段作废。
- 段落之间用换行拼接，中文和列表都能保持可读。

新增行为只在 `bot.py` 主循环里加了一层，命令、AI、天气、宠物都不需要改。

### 班牌互聊（`board_relay.py`）

两个班牌不能直接对话，服务器借用两边各自绑定的账号中转。学生在班牌上：

- `#内容`：只要以 `#` 开头，整段内容（含空格）直接转发给对方。判断依据是**配对表**而不是账号总数：只要这个账号在 `chat_pairs` 里只有一个启用配对对象，`#` 后面写什么都会发给那个人，多出几个启用账号（比如 `default`）也不影响。
- `#dym 内容`：显式指定短名单条转发给对应账号，只发这一条，不改状态；配了唯一对象之后这个写法依然可用。
- `##pair dym`：进入连续互聊，之后直接发内容就一直转给对方；`##off` 退出，30 分钟没消息自动退出。
- `##status`：查看当前是否在连续互聊。

解析顺序是 `##` 命令优先、`#` 单条其次，两者不冲突，`#`/`##` 开头的消息都不进 AI，普通消息照旧走 AI。

- 短名（dym / jbx）在控制台「班牌互聊」页设置，存在 `chat_accounts.alias`，只允许字母数字下划线、最多 10 位、不能重名。
- 配对存在 `chat_pairs`：控制台没建任何配对时默认放开（方便先跑通），一旦建了配对就只允许配对内的两个班牌互发。
- 转发记录在 `relay_messages`，连续模式状态在 `relay_modes`。
- 防回环：同一 `msg_uid` 只转一次；同内容 120 秒内重复丢弃；每账号每分钟最多 10 条。
- 对方账号没有 authorization/cookie（没登录过）时直接回「还没登录，等授权后再聊」，消息不会静默丢掉。
- 班牌上收到的格式是两行：第一行 `【来源短名】月-日 时:分`（例：`【dym】12-19 10:17`），第二行才是正文。抬头用 `chat_accounts.alias`，没设短名才退回账号中文名；只用英文三字母是为了省班牌的 50 字输入额度。
- 长消息按 150 字分段续发，抬头只出现在第一段。
- 配对表里没有唯一对象时（比如 `default` 还没配对），发 `#内容` 会回「还没有互聊对象，先在控制台「班牌互聊」里配一条」，不会乱发给别人。

上线不需要额外配置；`.env` 不用动。控制台接口：`GET /api/pairs`、`POST /api/pairs`、`POST /api/pairs/toggle`、`POST /api/pairs/delete`、`POST /api/accounts/alias`、`GET /api/relay-log`，都只有管理员能用。

## 8. Web 控制台

`bot.py` 启动时会在后台线程里起一个 Flask 应用，监听 `127.0.0.1:8081`，和轮询、Webhook 同一个进程，不阻塞主循环。

作用：

- 查看：消息总数、今日消息数、轮询间隔、最后一条消息时间、最近聊天记录、`bot.log` 尾部。
- 开关：`ai_send`、`search`、`daily_weather`、`scheduled_tasks`，写进 `bot_settings`，下一轮循环立即生效。
- 切换：聊天模型和搜索模型，与 `/switch` 命令写同一份设置（`active_provider`、`active_search_provider`）。

### 8.1 界面结构（2026-12 改版）

页面是单文件 `web_admin.html`，纯原生 JS，无构建步骤。布局分三层：

```text
顶部栏（sticky，56px）：只有标题「班牌助手控制台 · 智校生活 AI 助手」，不放图标和按钮
├─ 左侧边栏（216px）
│    ├─ 导航：概览、功能开关、聊天模型、搜索模型、消息记录、模拟消息、运行日志、宠物状态、班牌互聊、网页终端、账号
│    └─ 底部：服务状态点+时间、轮询/PID、班牌账号切换、退出登录
└─ 内容区：只渲染当前视图（#/overview、#/switches …），hash 路由切换
```

所有功能入口都在侧边栏，顶栏保持干净（2026-12 去掉了渐变方块 logo，反馈"有点廉价"）。

- 概览：8 张状态卡（服务、轮询、消息总数、今日、当前模型、开关数、最后一条、PID）+ 常用开关（`ai_send`/`search`/`pet`）+ 最近 5 条消息。
  - 首页「最近消息」取 `/api/messages` 返回数组的**尾部** 5 条（接口按 `insert_time` 正序返回，旧→新），渲染时再反过来让最新一条在最上；首页也会跟着 5 秒轮询刷新，不再停在登录那一刻（2026-12-20 修：原来取的是 `slice(0,4)`，拿到的是最旧的 4 条，而且只有消息页才轮询）。
  - 后端排序契约由 `test_web_admin.WebAdminTest.test_messages_endpoint_returns_newest_last` 锁住（写 5 条、`limit=3`，断言返回第 2~4 条）。
- 消息/日志视图各自有下拉（15/30/50 条、80/200/500 行）和刷新按钮，只在切到该视图时轮询，省请求。
- 模拟消息（管理员专属）：支持「学生端 → 家长」（`/main/dVideo/user-sent-message`，会触发机器人）和「家长端 → 学生班牌」（`/main/leave/msg/guardian-sent-message`，不会触发机器人）两个方向，单条最多 150 字；底部实时从平台拉最近 30 条记录预览。接口为 `POST /api/simulate/send` 和 `GET /api/simulate/messages`，操作模板见根目录 `模拟消息操作模板.md`。
- 管理员专属的「网页终端」视图把 xterm.js + 本地 PTY 做的 Web SSH 嵌在侧边栏里，详见 8.3。
- 窄屏（≤820px）改成 Material 风格抽屉：顶栏只留汉堡按钮 + 标题，点开后侧边栏从左侧滑出（272px，带半透明遮罩），导航、状态、账号、退出都在抽屉里；点遮罩、点导航项或窗口变宽都会自动收起。

### 8.2 登录账号与多班牌账号扩展点

两件事分开：**登录账号**（谁能进后台）和**班牌账号**（这个后台绑定谁的班牌）。

登录账号在 `web_auth.py`，存 `web_users` 表（`username / password_hash / role / display_name / must_change / created_at`），密码是 PBKDF2-SHA256 哈希，不存明文。角色只有两种：

| 角色 | 能做什么 | 现在有谁 |
| --- | --- | --- |
| `admin` | 全部视图、开关、模型、消息、日志、班牌账号切换 | `.env` 的 `WEB_ADMIN_USER` |
| `guest` | 只看「概览」（服务状态、轮询、未绑定提示）+ 自己的「账号」页 | `WEB_GUEST_USER`，默认 `jbx` |

- 首次启动按 `.env` 的 `WEB_ADMIN_PASSWORD` / `WEB_GUEST_PASSWORD` 建号，已存在不覆盖，所以用户自己改的密码不会被重启冲掉。
- 访客能访问的接口被 `GUEST_BLOCKED_PATHS` 挡住（`/api/switch`、`/api/model`、`/api/search-provider`、`/api/messages`、`/api/log`、`/api/accounts/select`），`/api/status` 对访客返回 `restricted: true` 并抹掉开关、模型、消息量、API key 状态。
- 改密码走 `POST /api/password`（原密码 + 新密码，至少 6 位，不能和原密码相同），前端在「账号」页有表单；改完 `must_change` 归零。
- 前端靠 `body.guest` 一个 class 收权：隐藏 5 个导航项和 `.admin-only` 区块，概览换成 4 张卡。

班牌账号存在 `chat_bot.db` 的 `chat_accounts` 表（`id / name / role / owner / enabled / authorization / cookie / unit_guid / guardian_id / student_id / student_guid / login_guid / ding_corp_id / guardian_guid / relation / cookie_refreshed_at`）：

- 首次启动用 `.env` 里原来的单账号配置建 `id='default'` 的默认账号（`name=WEB_ACCOUNT_NAME`，`owner=WEB_ADMIN_USER`），老部署行为不变。
- `owner` 对应登录账号：管理员能看到全部班牌账号，访客只能看到 `owner` 是自己的（现在 `jbx` 名下没有，所以看到空列表）。
- `bot.py` 启动时按 `chat_accounts` 里所有 `enabled=1` 的账号各建一个 `MessageProcessor + MessageAssembler`，每轮依次轮询；每个账号有自己的后台回复线程（`AccountWorker`），慢查询（`/xuekao` 等）不会阻塞其他账号或主轮询；`messages.account_id` 和 `conversation_memory.memory_key` 按账号隔离上下文。每日天气、定时任务、ntfy 转发和微信 Webhook 仍走 `default` 主账号。
- 每条消息处理前会做类型过滤：语音/空消息/撤回占位不进入 AI（避免 `messageContent` 为空时报错或触发空回复）；每个账号第一次轮询如果数据库里没有历史，会先把当前历史记为已处理作为水位线，避免新账号把旧消息全部回复一遍。
- 控制台「消息记录」和概览统计按当前选中的班牌账号过滤（`/api/accounts/select` 切换）。
- 现在线上三个班牌账号：`default`（杜酉莫家长）、`duyoumo_gege`（杜酉莫哥哥，短名 `dym`）、`jbx`（冀秉轩家长，短名 `jbx`，同学 `冀秉轩` / student `3000000001212514076`）。三者同校同 `unit_guid`，但 `default` 与 `duyoumo_gege` 是同一学生的两个家长账号，互聊只配 `dym ↔ jbx`。
- `jbx` 的凭证来自家长手机钉钉的抓包（`1/request.json` 里的 `authorization` + `acw_tc` cookie），`guardian_id=1754604731028`、`student_guid=4cba9b42-...`；上线后第一次启动即「登录接口刷新成功」，说明抓包凭证是活的，后续由 `chat_api.py` 自动续期。

Cookie 自动刷新（`chat_api.py`）：抓包里的登录接口 `POST /main/ding/V4LoginByDingUserId` 只需要 `authorization` 请求头（不变）+ 固定的 `dingUserId`（`guardian_id`）和 `corpId`（`ding_corp_id`），响应头 Set-Cookie 会下发新的 `acw_tc`（`Max-Age=1800`），响应体 token 可能是续期的 authorization。接口返回 103、HTTP 401/403 或非 JSON（登录页 HTML）时自动调它刷新后重试；另外每 `COOKIE_REFRESH_INTERVAL` 秒（默认 1500，25 分钟）主动刷新一次。刷新结果通过回调写回 `chat_accounts.cookie / authorization`，重启后继续有效；`CHAT_COOKIE` 既支持完整的 `acw_tc=xxx`，也兼容只写裸值。

### 8.3 网页终端（Web SSH，2026-12 新增）

在学校只能打开网页时，可以直接在控制台里修服务器。`web_admin.html` 侧边栏有「网页终端」入口（仅管理员可见），里面用本地化的 `web_terminal/xterm.min.js`、`xterm.min.css`、`addon-fit.min.js`（xterm.js 5.5.0），不依赖外网 CDN。

后端 `web_terminal.py` 在控制台进程里用 `pty.openpty()` 起一个 `/bin/bash -l`，效果等同于在这台服务器上 `ssh` 登录，不用额外暴露 22 端口也不用再配 SSH 密码：

- `POST /api/ssh/session` 新建会话（带首次 cols/rows）；最多同时 2 个会话，重复新建要在前端先断开旧会话。
- `POST /api/ssh/input` 写入按键/粘贴内容（单次 ≤64KB）；`POST /api/ssh/resize` 同步窗口大小（TIOCSWINSZ）。
- `GET /api/ssh/stream?id=...` 是 SSE 输出流：每块输出 base64 后通过 `id:` 标记字节偏移，断线重连带 `Last-Event-ID`/`offset` 可续传最近 256KB；每 15 秒发 `: ping` 心跳，最后一个 `event: closed` 表示 shell 退出。
- `POST /api/ssh/close` 手动结束会话，杀整个进程组；30 分钟无输入自动结束（最多 2 个会话）；浏览器刷新或关页导致 SSE 断开超过 90 秒也会自动清理，刷新顶到会话上限时优先回收已断开的旧会话。
- 权限：所有 `/api/ssh/*` 在路由里再校验管理员身份，访客（`jbx`）一律 403；`/assets/terminal/*` 只放行三个白名单静态文件。前端把连续按键合并成 18ms 小批量、串行发送，避免多个 POST 乱序；输入、断开、切换会话都不会阻塞。

注意：网页终端走的是 Flask 开发服务器的线程（SSE 长连接各自占一个线程），控制台只给个位数管理员用，够用；Cloudflare Tunnel 对 SSE 会保持长连接，15 秒心跳避免 100 秒超时。

### 8.4 宠物状态页（2026-12 新增）

班牌上的电子宠物（`pet.py`，数据在 `pet.db`）原来只能在班牌上用 `/pet status` 看，现在控制台侧边栏「宠物状态」（仅管理员）可以直接看，也能直接照顾它。

页面内容：

- 头部：种类 emoji、名字、`Lv.N 称号` 标签、陪伴天数、最近活动时间，右侧四个操作按钮。
- 四张数据卡：金币、经验（含升级所需）、进行中任务/全部任务、成就数。
- 身体状态三条进度条：饥饿、心情、体力（<55 变黄、<25 变红），外加升级经验条；标注每小时衰减规则（饥饿 -2、心情 -1、体力 +2）。
- 已解锁成就（`pet_achievements`）和待办任务（`pet_reminders` 里未完成的部分，含重复规则、类型、是否暂停）。

接口：

- `GET /api/pet`：返回结构化快照（`PetService.snapshot()`），读之前先做一次时间衰减，所以页面看到的就是实时值；同一小时内重复调用不会重复扣。
- `POST /api/pet/action`，body `{"action": "feed" | "play" | "work" | "sign"}`：内部直接复用 `PetService.handle("/pet feed")` 这一套，和班牌上是同一只宠物、同一份逻辑，返回操作文案 + 最新快照。
- 两个接口都在 `GUEST_BLOCKED_PATHS` 里，访客（`jbx`）一律 403；`pet.db` 跟着 bot 进程 cwd（`/root/apps/zhixiaoshenghuo-aichat/pet.db`），控制台和 bot 同进程，读到的是同一份。

注意：`PetService` 用的是模块级 `PET_DB_PATH = Path("pet.db")`（相对 cwd），写测试时要把 `pet.PET_DB_PATH` 指到临时目录，否则会在仓库根目录建库。

数据流：

```text
浏览器 → Cloudflare Tunnel → 127.0.0.1:8081 (web_admin.py)
                                  ├─ 读 bot_settings / messages → 页面
                                  └─ 写 bot_settings → runtime_switches → bot.py 主循环
```

开关值存在 SQLite 的 `bot_settings`，从未写入时回落到 `.env` 的 `AI_SEND_ENABLED`、`SEARCH_ENABLED`。注意 `config.AI_SEND_ENABLED` 这类是导入时读死的常量，主循环已经改用 `runtime_switches.is_on()`；以后新增发送类功能也要走这个入口，否则控制台上的开关不生效。

配置：

```env
WEB_ADMIN_ENABLED=true
WEB_ADMIN_HOST=127.0.0.1
WEB_ADMIN_PORT=8081
WEB_ADMIN_USER=admin
WEB_ADMIN_PASSWORD=登录密码
WEB_ADMIN_SECRET=可选，固定 session 密钥
```

鉴权：账号密码登录，登录态是 Flask 签名 Cookie（`HttpOnly`、`SameSite=Lax`、7 天），`/api/login` 连续 5 次失败锁定该 IP 5 分钟；页面里的写操作还要带 `X-Web-Client: 1` 头，用来挡跨站表单提交。没设 `WEB_ADMIN_PASSWORD` 时只允许监听回环地址，监听其他地址会拒绝启动。

正式服务器的公网入口是 `https://zxsh.dukeym.xyz`，由同一个 Cloudflare Tunnel 转发到 `127.0.0.1:8081`（ingress 里第二条 hostname），账号密码在服务器 `.env` 的 `WEB_ADMIN_USER` / `WEB_ADMIN_PASSWORD`。

失败表现和排查：

- 8081 打不开：端口被占用或 `WEB_ADMIN_ENABLED=false`，看 `bot.log` 里的「Web 控制台」日志。
- 返回 401：登录态过期或没登录，重新输账号密码；连续输错 5 次会被锁 5 分钟（换 IP 或等窗口过期）。
- 点模型提示「控制台没有跟随 bot.py 启动」：`web_admin` 单独运行时没有 AIService，模型切换必须随 `bot.py` 启动。
- 开关点了没反应：确认主循环走的是 `runtime_switches.is_on()`，而且控制台和 bot 指向同一个数据库。

## 9. 配置和数据

`.env.example` 是配置模板，`.env` 是本机真实配置，禁止提交。关键配置分为：

- 班牌：`CHAT_BASE_URL`、授权信息、学生和监护人标识。
- 聊天模型：`DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`、`MIMO_API_KEY`、`MIMO_MODEL`、`MOONSHOT_API_KEY`、`KIMI_MODEL`、`MAAS_API_KEY`、`MAAS_BASE_URL`、`MAAS_MODEL`。
- 搜索：`SEARCH_ENABLED`、`SEARCH_PROVIDER`、`SEARCH_MAX_RESULTS`、`SEARCH_TIMEOUT`。
- 运行：`POLL_INTERVAL`、`FAST_POLL_INTERVAL`、`AI_SEND_ENABLED`。班牌当前只有历史记录 HTTP 接口，没有可复用的班牌 WebSocket/SSE；默认轮询间隔 10 秒，`FAST_POLL_WINDOWS` 覆盖的高峰时段用 `FAST_POLL_INTERVAL`（3 秒）。
- Webhook：`WECHAT_WEBHOOK_HOST`、`WECHAT_WEBHOOK_PORT`、`WECHAT_WEBHOOK_SECRET`、`WECHAT_WEBHOOK_KEYWORD`（留空=转发器发来的通知全部转发）。

SQLite 数据库、日志、虚拟环境和临时附件不属于源代码，不要提交。正式机器人和终端模式使用不同数据库。

## 10. 测试和排查

基础检查：

```bash
python -m py_compile *.py
python -m unittest discover
python -m unittest test_web_admin test_web_terminal test_ddns test_message_assembler
git diff --check
service zhixiaoshenghuo-aichat status
service cloudflared status
cloudflared tunnel info zhixiaoshenghuo-aichat
```

班牌互聊端到端自检（在服务器上跑，用假发送器，不会真发到班牌）：

```bash
cd /root/apps/zhixiaoshenghuo-aichat
PYTHONPATH=. ./bin/python scripts/e2e_relay_check.py
```

会打印 27 项 PASS/FAIL：账号与配对现状、`#` 双向转发、抬头格式 `【dym】月-日 时:分`、不带 `#` 不转发、显式短名、长文本分段（每段 ≤150 字）、同 `msg_uid` 去重、2 分钟回环保护、`##status`/`##pair`/`##off`、配对关闭时不转发、`default` 无配对不乱发、三个账号发送凭证齐全。自检会临时关掉 dym↔jbx 配对再恢复，测试记录按运行编号自动删除。改完互聊相关代码，先在本地跑单元测试，再上服务器跑这个脚本。

Webhook 解析测试（在服务器上跑，用假发送器，不会真发班牌）：

```bash
cd /root/apps/zhixiaoshenghuo-aichat
PYTHONPATH=. ./bin/python - <<'PY'
import logging
from wechat_webhook import WeChatWebhook
w = WeChatWebhook(lambda text: print(text), logging.getLogger(), "127.0.0.1", 0, "s", "")
print(w._parse_message("微信(2条) 数学老师: 请交作业 数学老师 UID: 67890 2027-01-01 09:00:00"))
PY
```

注意：关键词默认留空，直接 `curl` 生产 Webhook 会真的把消息发到班牌。

常见错误：

- Cloudflare 530 / 1033：Tunnel 没有活动连接器，先看 `/var/log/cloudflared.err`。本机 DNS 会被上游（路由器 fake-ip）劫持成 `198.18.x.x` 假 IP，QUIC 和 TLS 握手都会失败（`failed to dial to edge with quic`、`TLS handshake with edge error: EOF`、`no free edge addresses left to resolve to`）。两道保险都要有：
  1. `/etc/cloudflared/config.yml` 保留 `protocol: http2`；
  2. `/etc/hosts` 固定真实边缘 IP（真实 IP 用 DoH 查：`curl -H 'accept: application/dns-json' 'https://cloudflare-dns.com/dns-query?name=region1.v2.argotunnel.com&type=A'`）：

```text
198.41.192.7    region1.v2.argotunnel.com
198.41.192.27   region1.v2.argotunnel.com
198.41.192.227  region1.v2.argotunnel.com
198.41.192.107  region1.v2.argotunnel.com
198.41.200.43   region2.v2.argotunnel.com
198.41.200.113  region2.v2.argotunnel.com
198.41.200.23   region2.v2.argotunnel.com
198.41.200.63   region2.v2.argotunnel.com
```

  改完 `service cloudflared restart`，日志里出现 `Registered tunnel connection` 才算好。根因在路由器（Clash 类 fake-ip 模式），要彻底解决得把服务器 IP 排除出 fake-ip 或改直连 DNS。
- `service cloudflared restart` 之后起不来：这台机器 `/proc` 权限受限，老 init.d 用的 `start-stop-daemon` 会静默失败。现在的 `/etc/init.d/cloudflared` 改成 `setsid nohup + pidfile` 写法（改前文件留了 `.bak-*`），`service cloudflared start|stop|restart|status` 都可用。
- Cloudflare 502：Tunnel 在线但 `bot.py` 没监听 8080，检查聊天助手服务和本地 curl。
- 证书错误：检查 Cloudflare zone 是否 Active、Universal SSL 和橙色代理状态。
- 103：班牌授权、Cookie 或登录信息失效。
- Kimi 切换失败：检查 `.env` 里的 `MOONSHOT_API_KEY` 和 `KIMI_MODEL`。模型名要对得上 Moonshot 现在在售的（`GET /v1/models` 可查，2026-12 只有 `kimi-k3`、`kimi-k3.1-pro`）；`moonshot-v1-8k` 已下架，填它会报 model not found。
- Kimi 回复为空：k3 系列是推理模型，先花 token 思考再出正文，`max_tokens` 给小了（比如 60）会 `finish_reason=length` 且 `content` 为空。代码已对 kimi 固定 `max_tokens=2048`，改小会重现。
- Kimi 429：`kimi-k3.1-pro` 对普通账号限流较严，`.env` 改回 `kimi-k3` 即可；报错信息里已经会提示"被限流或额度用尽"。
- 搜索无结果：检查搜索开关、Key、搜索服务选择和日志中的 API 错误。

## 11. 新功能开发规范

每个新功能至少同时完成：

1. 在 README 的命令/配置/功能部分增加用户说明。
2. 在本文件增加用途、数据流、配置项、启动方式、失败表现和排查方法。
3. 在 `ai_service.py` 的命令表和对应模块帮助中登记新命令。
4. 增加最小可运行测试或静态检查。
5. 更新 `.env.example`，但不提交真实密钥。
6. 提交信息说明功能目的，并在重启服务前确认 `git diff --check` 通过。

## 12. 接手顺序

先读本文件和 README，再读 `config.py`、`bot.py`、`ai_service.py`。涉及模型时读 `deepseek_api.py` 和 `web_search.py`；涉及微信转发时读 `wechat_webhook.py`、`message_sender.py` 和 Cloudflare Tunnel 配置。

## 13. 网页代理（web-proxy，2026-12-20）

给学校机房这类屏蔽了视频站的环境用：机房浏览器打开一个 https 页面，页面由**手机**替它去取目标站，
机房电脑只跟手机通信。不是远程浏览器截图流，也不动机房电脑的代理设置。

- 代码：手机 chroot `/root/apps/web-proxy`（`server.mjs` + `public/index.html` + `node_modules`），
  本机源码副本 `/home/dukeym/web-proxy`（只放 `server.mjs`、`public/`）
- 运行时：node 22（chroot 里现成），express 5 + Ultraviolet 3.2.10（页面改写）+ `@tomphttp/bare-server-node` 2.0.6（对外取数）
- 端口：`8082` http、`8443` https；日志 `/var/log/web-proxy.log`；配置在 `/root/apps/web-proxy/.env`
- **鉴权跟控制台是同一套**：登录页交账号密码给 `http://127.0.0.1:8081/api/login`，拿回控制台签发的
  Flask session Cookie（`session`）；之后每个请求在本地用 `WEB_ADMIN_SECRET` 验签
  （HMAC-SHA1，key=HMAC(secret, "cookie-session")，签名覆盖 `payload.时间戳`）。所以：
  - 控制台能登录的账号（`admin` / 访客）在网页代理一样能登，**一次登录两边通用**；
  - 改密码只在控制台「账号」页改，网页代理不存密码；
  - 退出（`/logout`）清掉的是同一个 Cookie；
  - `WEB_ADMIN_SECRET` 必须和控制台 `.env` 里的一致，否则验签失败退化成每次问 `/api/session`。

```bash
/etc/init.d/web-proxy start|stop|restart|status
tail -f /var/log/web-proxy.log
```

**两条入口，各管一段**：

| 域名 | DNS | 走法 | 适用 |
|---|---|---|---|
| `web.dukeym.xyz` | A + 灰云 | 家宽 8443 直连，acme.sh（DNS-01，Let's Encrypt）签的证书 | 看视频，延迟低 |
| `tunnel.dukeym.xyz` | CNAME → 隧道 + 橙云 | cloudflared 隧道转 `127.0.0.1:8082` | 免端口映射、免证书，海外/异地随手用 |

证书续期由 acme.sh 自己装到 `/root/apps/web-proxy/certs/`，续期后回调 `/etc/init.d/web-proxy restart`。

**三个必须记住的补丁/坑**：

1. express 5 不接受 `app.get("*")`，catch-all 必须用 `app.use((req,res)=>…)`。
2. bare 的方法名是 `shouldRoute()` / `routeRequest()` / `routeUpgrade()`，不是 `route`。
3. bare 默认 `setHost:false` 会去掉 `Host` 头，B 站/Cloudflare 前置站点直接 400；`node_modules/@tomphttp/bare-server-node/dist/requestUtil.js`
   里 3 处 `setHost: false` 要改成 `true`（原文件存 `.orig`）。**重新 npm install 后必须重打。**

**家里的 fake-ip 会让 bare 全站 500**：手机若开着 Clash 类 TUN，域名都解析成 `198.18.x.x`，
bare 的私有 IP 防护会报 `RangeError: Forbidden IP`。`server.mjs` 里给 `createBareServer` 传了自定义
`filterRemote` / `lookup`，只放行 `198.18.0.0/15`（路由器会把假地址还原成真实目标），真内网段仍拦；
`UV_ALLOW_FAKE_IP=0` 可关掉这个放行。

**Service Worker 只在安全上下文可用**：`http://局域网IP:8082` 注册不上 SW，自测要么用
`ssh -N -L 18082:127.0.0.1:8082 -p 8023 root@192.168.1.77` 后开 `http://localhost:18082`，
要么直接走 https 域名。

**开着 VPN 也不影响这套东西**：DDNS 脚本现在会先看有没有 `tun*/utun*/wg*` 这类网卡，
有就跳过更新（`DDNS_IGNORE_TUN=true` 可强制），因为那时探测到的是代理出口 IP
（踩过：`home.`/`web.` 两条 A 记录被写成 GCP 的 `35.76.x.x`）；真实家宽 IP 没变，关掉代理后
下一轮自然会核对上。直连 8443 和隧道都是入站，跟自己开不开代理无关。

**点快捷方式后新标签页卡在 about:blank / 页面里一堆 500（2026-12-20 排查结论）**

1. **Ultraviolet 必须用 2.0.0**。3.2.x 换成了 bare-mux + SharedWorker：SW 要向“已打开的页面”
   要 MessagePort，拿不到就一直等，新标签页永远停在 about:blank；机房场景只留一个代理标签页，
   必然踩到。2.0.0 的 bare 地址写在 `uv.config.js` 的 `bare:` 里，逻辑全在 SW 内部，稳。
   产物直接放在 `/root/apps/web-proxy/uv2-static/`（`npm i @titaniumnetwork-dev/ultraviolet@2.0.0`
   后把 `dist/` 拷过去），`UV_DIR` 指向它。
2. **`/bare/` 不能靠登录 Cookie 鉴权**。UV 的 bare 客户端在 SW 里写死了 `credentials:"omit"`，
   Cookie 带不上，会 401 回一段 HTML，SW 里 `JSON.parse` 失败 → 页面显示 `Code: SyntaxError`。
   现在 bare 挂在 `/bare/<UV_BARE_TOKEN>/`，令牌在 `.env`；`uv.config.js` 由服务端动态生成
   （只在登录后可取），外面的人不知道路径。
3. **bare 默认每 IP 只留 10 条 keep-alive 连接**，超了回 500 并封 60 秒。正常一个 B 站首页
   几十个请求就打爆，表现是“页面能开但图片/JS 一片 500、控制台 ChunkLoadError”。
   `createBareServer` 的 `connectionLimiter.maxConnectionsPerIP` 已放宽到 512。
4. 班牌命令 `/web` 输出使用说明（两个入口、登录方式、退出、常见故障），
   入口地址读 `config.WEB_PROXY_URL` / `WEB_PROXY_TUNNEL_URL`，换域名只改 `.env`。
5. 入口页注册 SW 用的是 `/sw.js?v=2`：URL 变了浏览器才会替换旧注册。
   如果用户浏览器里还留着旧 SW 的坏状态，硬刷新（Ctrl+Shift+R）或 DevTools → Application →
   Service Workers → Unregister 一次即可。

### 开机自启与夜间开关（2026-12-20 补齐）

- **开机自启**：`/data/adb/service.d/99-chroot-services.sh`（仓库副本 `deploy/99-chroot-services.sh`）。
  Magisk 开机后以 root 执行，等 `enter-chroot.sh` 和 rootfs 就绪（最多 10 分钟），然后依次拉起
  `cron`、`ntfy`、`qitian-board`、`cloudflared`、`ddns`、`web-proxy`、`zhixiaoshenghuo-aichat`，
  跑一次 token 同步，最后把逐项状态写进 `/data/local/tmp/chroot-boot.log`。幂等，可手动执行。
  之前只有 `98-sshd-delayed.sh`（只管 sshd），所以每次重启服务都得手动起——这就是上次重启后全挂的原因。
- **夜间开关**：chroot crontab 里 `0 23 * * * stop` / `0 6 * * * start`（只针对聊天机器人）。
  这套定时依赖 cron 守护进程，**cron 不运行等于定时全废**（2026-12-20 实测重启后 cron 没起来）。
  现在开机脚本会先起 cron，看门狗也会兜底。
- **看门狗**：`/root/keepalive.sh`（仓库副本 `deploy/keepalive.sh`），cron 每 5 分钟一次，
  `status` 退出码非 0 就重新拉起；`23:00-05:59` 不碰聊天机器人（那是定时特意停的）；
  日志 `/root/logs/keepalive.log`，只在真动手时写一行，超 2000 行自动裁剪。
- 开机脚本支持 `FAKE_HOUR=23` 强制走夜间分支，便于不等到半夜也能验证。
- 注意：23:00 停的是整个 `zhixiaoshenghuo-aichat` 进程，控制台 8081 也在这进程里，
  所以夜里网页代理的登录接口（转发 `/api/login`）会跟着不可用；要分开就得把控制台拆成独立服务。

### 网页代理的两个入口与控制台入口（2026-12-20）

- 入口：`https://web.dukeym.xyz:8443`（家宽直连，最快）、`https://tunnel.dukeym.xyz`（Cloudflare 隧道，443，任何网络都能开）。
- 两个页面的右上角都有「直连 / 隧道」小胶囊，当前所在的那条高亮，另一条可直接点过去；
  登录页和入口页都有。`.env` 里 `DIRECT_URL` / `TUNNEL_URL` / `COOKIE_DOMAIN` 可改。
- **登录状态跨入口共用**：代理写入的 Cookie 带 `Domain=.dukeym.xyz`，所以在隧道登录完，
  切到 8443 直连不用再登一次（实测 200）。副作用是控制台 `zxsh.dukeym.xyz` 也能读到这枚
  Cookie，等于一次登录三站通用。
- 控制台侧边栏新增两个外链入口：「网页代理」「网页代理·隧道」，新标签页打开，省得记网址。
- 注意：`sw.js` 的 Service Worker 是按 origin 注册的，切换入口后代理页需要重新激活一次
  （入口页会自动 register，等状态条变成「代理已就绪」再点快捷入口）。
