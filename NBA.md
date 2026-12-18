# NBA 功能说明

## 功能位置

NBA 功能的主要代码在 `nba.py`，通过 `ai_service.py` 注册为独立的 `/nba` 命令。

这个功能不经过 AI 判断比分，比赛数据来自 ESPN 公开记分牌接口（RapidAPI 作为备用），避免模型输出 Markdown、tool_call 或编造比分。

## 使用的接口

主用 ESPN 公开记分牌接口，不需要 key、没有调用额度：

```text
https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD
https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD-YYYYMMDD
```

单日查询用第一种，`/nba` 和 `/nba team` 要回溯 30 天，用第二种一次取回整段，比逐天请求快得多。

备用数据源仍是 RapidAPI（`/nba-scoreboard-by-date?date=YYYYMMDD`），只在 ESPN 不可达时使用；它的免费套餐每月 100 次，用尽会返回 429 和 `You have exceeded the MONTHLY quota`。

日期一律按美国时间。ESPN 返回的时间戳是 UTC，程序按美东（UTC-5）折算成比赛日。

## 命令

### 查询最近一次有战绩的比赛

```text
/nba
```

程序一次请求取回最近 30 天的全部比赛，挑出已结束的，返回其中最新一天的最终比分。

输出示例：

```text
NBA 美国时间 2026-11-25（最近一次有最终比分）：
76人  111 : 104  热火    已结束
黄蜂  105 : 107  公牛    已结束
```

### 查询指定日期

```text
/nba date 1126
/nba date 20261126
```

第一种格式使用当前年份，第二种格式指定完整年份。查询结果包含当天所有比赛，包括未开始、进行中和已结束的比赛。

### 查询指定球队

```text
/nba team Lakers
/nba team 湖人
```

程序会在当天及之前 30 天的比赛中寻找匹配的球队。支持球队英文名、中文名、缩写和部分名称。

### 查看帮助

```text
/nba help
```

## 数据处理逻辑

RapidAPI 返回每场比赛的球队、比分和状态。程序会：

1. 判断比赛是否已结束。
2. 将英文球队名转换为中文名。
3. 将 `Final` 转换为“已结束”。
4. 将 `Scheduled` 转换为“未开始”。
5. 将 `In Progress` 转换为“进行中”。
6. 使用纯文本格式输出，适合电子班牌显示。

输出格式为：

```text
客队  客队比分 : 主队比分  主队    状态
```

## 配置

主用 ESPN 不需要任何配置。想保留备用数据源时再填：

```text
RAPIDAPI_NBA_KEY=你的 RapidAPI key
```

不填也能正常查询，只是 ESPN 挂掉时没有兜底。

配置读取位置是 `config.py`：

```python
RAPIDAPI_NBA_KEY = os.getenv("RAPIDAPI_NBA_KEY", "")
```

`.env` 是 Git 忽略文件，不能提交到 GitHub。`.env.example` 只保留空配置项，供以后参考。

## 后续修改注意事项

- 不要让 AI 参与比分解析或生成。
- 日期参数必须使用美国日期，而不是北京时间日期。
- 主用 ESPN 免费且无额度限制；备用接口 RapidAPI 每月只有 100 次，别当主力用。
- 2026-12 曾因 RapidAPI 月度额度用尽导致 `/nba` 全部失败（429），这就是把主数据源换成 ESPN 的原因。
- 新增球队时，需要在 `NBAService.TEAM_NAMES` 中补充中文名。
- 输出必须继续保持普通纯文本，不要使用 Markdown 表格或代码块。
