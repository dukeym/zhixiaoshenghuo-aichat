# NBA 功能说明

## 功能位置

NBA 功能的主要代码在 `nba.py`，通过 `ai_service.py` 注册为独立的 `/nba` 命令。

这个功能不经过 AI 判断比分，比赛数据全部来自公开接口，避免模型输出 Markdown、tool_call 或编造比分。

## 数据源（三源依次回退）

| 顺序 | 数据源 | 说明 |
| --- | --- | --- |
| 1 | ESPN `site.web.api` | 无需 key，单日接口能返回当天**全部场次**（含未开始、进行中），国内可直连 |
| 2 | TheSportsDB | 免费 key（默认 `123`）国内可直连，但免费档现在每次只返回 1 场，只作兜底 |
| 3 | RapidAPI | 免费套餐每月 100 次，用尽返回 429，只作最后兜底 |

**关键坑**：ESPN 有两个同功能主机，`site.api.espn.com` 从国内访问会被 Akamai 拦成 `403 Access Denied`（`cdn.nba.com` 同样被拦），但 `site.web.api.espn.com` 完全正常。代码里按 `ESPN_URLS` 顺序先试 web 主机。

ESPN 端点：

```text
https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD
```

只支持单日 `dates=YYYYMMDD`；区间写法 `YYYYMMDD-YYYYMMDD` 会返回 400，所以"往前找最近一天"是按天逐日查询，命中即停（一般 1–2 次请求）。

TheSportsDB 端点（NBA 联赛 ID = `4387`）：

```text
https://www.thesportsdb.com/api/v1/json/123/eventspastleague.php?id=4387
https://www.thesportsdb.com/api/v1/json/123/eventsday.php?d=YYYY-MM-DD&s=Basketball
```

RapidAPI 端点：

```text
https://nba-api-free-data.p.rapidapi.com/nba-scoreboard-by-date?date=YYYYMMDD
```

每天的结果在内存里缓存 600 秒（`_day_events`），避免轮询时反复打接口。

日期一律按美国时间。各源返回的时间戳按美东（UTC-5）折算成比赛日：TheSportsDB 的 `strTimestamp` 不带时区，按 UTC 处理。

## 命令

### 查询最近一次有战绩的比赛

```text
/nba
```

从美国当天往前逐日查，遇到有已结束比赛的那天就返回**那天全部场次**（不是只返回一场），最多回溯 8 天。

输出示例：

```text
NBA 美国时间 2026-12-17（最近一次有最终比分）：
老鹰  122 : 115  掘金    已结束
```

### 查询今天的赛程

```text
/nba today
```

返回当天（美国时间）全部比赛，未开始的会自动换算成北京时间，例如：

```text
NBA 美国时间 2026-12-18（今天）：
黄蜂  - : -  雷霆    北京时间 12月19日 08:00
凯尔特人  - : -  爵士    北京时间 12月19日 08:30
```

### 查询指定日期

```text
/nba date 1217
/nba date 20261217
```

第一种格式使用当前年份，第二种格式指定完整年份。

ESPN 单日接口能返回当天全部场次，通常都是全的。只有 ESPN 不可达时才会退回 TheSportsDB（免费档只有 1 场），这时会再从最近比赛列表里找同一天的比赛。

### 查询指定球队

```text
/nba team Lakers
/nba team 湖人
/nba team lal
```

支持英文名、缩写、中文名和部分名称匹配。从美国当天往前逐日查，找到这支球队最近一次打完的比赛就返回（最多回溯 14 天）。

### 查看帮助

```text
/nba help
```

## 数据处理逻辑

`_normalize_tsdb()` 把 TheSportsDB 记录转成和 ESPN 一样的事件结构（`status` / `competitions` / `competitors`，客队在前、主队在后），这样格式化只写一份：

1. 判断比赛是否已结束（ESPN 看 `status.type.completed`；TheSportsDB 看有无比分或 `strStatus` 为 `FT` / `Match Finished` / `Finished`）。
2. 英文球队名转中文（`TEAM_NAMES`），缩写表是 `TEAM_ABBR`。
3. 状态英文转中文：`Final`→已结束，`Scheduled`→未开始，`In Progress`→进行中。
4. 输出纯文本，适合电子班牌显示。

输出格式为：

```text
客队  客队比分 : 主队比分  主队    状态
```

## 配置

```text
THESPORTSDB_KEY=123     # 默认就是 123，有自己 key 时替换
RAPIDAPI_NBA_KEY=       # 可留空，只作第三兜底
```

`config.py` 读取：

```python
THESPORTSDB_KEY = os.getenv("THESPORTSDB_KEY", "123")
RAPIDAPI_NBA_KEY = os.getenv("RAPIDAPI_NBA_KEY", "")
```

`.env` 是 Git 忽略文件，不提交到 GitHub。`.env.example` 只保留配置示例。

## 故障记录（2026-12）

1. RapidAPI 免费额度每月 100 次用尽 → `/nba` 全线 429，弃为主源。
2. 换到 ESPN `site.api.espn.com` 后国内网络（含服务器、WSL）被 Akamai 拦成 403，`cdn.nba.com` 同样 403；但 `site.web.api.espn.com` 正常可用。
3. `api.balldontlie.io` 返回 401（已改为必须带 key）。
4. 腾讯 `matchweb.sports.qq.com/kbs/list` 返回空数据；聚合数据需 `JUHE_NBA_KEY`，未配置。
5. 中间临时改用 TheSportsDB 免费 key `123`（旧 key `3` 已永久停用），但它免费档现在每次只回 1 场，会让 `/nba` 只显示一场，已降为兜底。

## 后续修改注意事项

- 不要让 AI 参与比分解析或生成。
- 日期参数必须是美国日期，不是北京时间日期。
- ESPN 只能用单日 `dates`，不要传区间，会 400。
- 不要用 `site.api.espn.com`，用 `site.web.api.espn.com`。
- TheSportsDB 免费档现在每次只回 1 场，别拿它当主源。
- 新增球队时在 `TEAM_NAMES` 补中文名，缩写补 `TEAM_ABBR`。
- 输出继续保持纯文本，不要用 Markdown 表格或代码块。
- 改数据源后跑 `.venv/bin/python -m unittest test_nba`（16 用例，`FakeNBA` 覆写 `_us_today` / `_day_events` / `_tsdb_recent`，不联网）。
