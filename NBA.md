# NBA 功能说明

## 功能位置

NBA 功能的主要代码在 `nba.py`，通过 `ai_service.py` 注册为独立的 `/nba` 命令。

这个功能不经过 AI 判断比分，比赛数据全部来自公开接口，避免模型输出 Markdown、tool_call 或编造比分。

## 数据源（三源依次回退）

| 顺序 | 数据源 | 说明 |
| --- | --- | --- |
| 1 | TheSportsDB | 免费公开测试 key（默认 `123`），国内可直连，实测 0.5–2.3 秒返回；`eventspastleague` 取最近 15 场，`eventsday` 取单日 |
| 2 | ESPN 公开记分牌 | 无需 key，但 2026-12 起从国内网络访问会被 Akamai 拦成 `403 Access Denied` |
| 3 | RapidAPI | 免费套餐每月 100 次，用尽返回 429，只作最后兜底 |

TheSportsDB 端点（NBA 联赛 ID = `4387`）：

```text
https://www.thesportsdb.com/api/v1/json/123/eventspastleague.php?id=4387
https://www.thesportsdb.com/api/v1/json/123/eventsday.php?d=YYYY-MM-DD&s=Basketball
```

`eventspastleague` 是主来源：`/nba` 和 `/nba team` 都靠它，一次请求拿到最近 15 场，按 `strLeague` 过滤掉非 NBA 记录，结果在内存里缓存 600 秒。

ESPN 端点（备用）：

```text
https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD
https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD-YYYYMMDD
```

RapidAPI 端点：

```text
https://nba-api-free-data.p.rapidapi.com/nba-scoreboard-by-date?date=YYYYMMDD
```

日期一律按美国时间。各源返回的时间戳按美东（UTC-5）折算成比赛日：TheSportsDB 的 `strTimestamp` 不带时区，按 UTC 处理。

## 命令

### 查询最近一次有战绩的比赛

```text
/nba
```

输出示例：

```text
NBA 美国时间 2026-12-17（最近一次有最终比分）：
老鹰  122 : 115  掘金    已结束
```

### 查询指定日期

```text
/nba date 1217
/nba date 20261217
```

第一种格式使用当前年份，第二种格式指定完整年份。

免费源对"任意历史日期"覆盖有限：TheSportsDB 的按天接口只返回部分篮球联赛，常常没有 NBA；ESPN 又被拦。所以查不到时会再从最近 15 场里找同一天的比赛，仍然没有就明确提示"免费数据源只提供最近的比赛列表"，不会假装没有比赛。

### 查询指定球队

```text
/nba team Lakers
/nba team 湖人
/nba team lal
```

支持英文名、缩写、中文名和部分名称匹配。最近 15 场里没有这支球队时，会再逐天往回找最多 7 天。

### 查看帮助

```text
/nba help
```

## 数据处理逻辑

`_normalize_tsdb()` 把 TheSportsDB 记录转成和 ESPN 一样的事件结构（`status` / `competitions` / `competitors`，客队在前、主队在后），这样格式化只写一份：

1. 判断比赛是否已结束（有比分，或 `strStatus` 为 `FT` / `Match Finished` / `Finished`）。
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
2. 改用 ESPN 后国内网络（含服务器、WSL）被 Akamai 拦成 403，`cdn.nba.com` 同样 403。
3. `api.balldontlie.io` 返回 401（已改为必须带 key）。
4. 腾讯 `matchweb.sports.qq.com/kbs/list` 返回空数据；聚合数据需 `JUHE_NBA_KEY`，未配置。
5. 最终选 TheSportsDB 免费 key `123`（旧 key `3` 已永久停用）。

## 后续修改注意事项

- 不要让 AI 参与比分解析或生成。
- 日期参数必须是美国日期，不是北京时间日期。
- TheSportsDB 免费档的 `eventsseason` 只回 15 场，别拿来做区间查询；区间统一用 `eventspastleague`。
- 新增球队时在 `TEAM_NAMES` 补中文名，缩写补 `TEAM_ABBR`。
- 输出继续保持纯文本，不要用 Markdown 表格或代码块。
- 改数据源后跑 `.venv/bin/python -m unittest test_nba`（14 用例，`FakeNBA` 覆写 `_tsdb_recent` / `_espn_range` / `_events` / `_rapidapi_day`，不联网）。
