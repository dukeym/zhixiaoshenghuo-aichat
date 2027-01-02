import config
import ddns
import preferences
import runtime_switches
from datetime import datetime
from database import Database
from deepseek_api import DeepSeekAPI
from web_search import WebSearch
from pet import PetService
from weather import WeatherService
from message_bridge import MessageBridge
from nba import NBAService
from lyrics import LyricsService
import qitian_score
import xuekao_score


WEB_PROXY_HELP = (
    "网页代理：在浏览器里直接上外网，不用装任何客户端。\n"
    "\n"
    f"入口一 {config.WEB_PROXY_URL}\n"
    "      家宽直连，最快，平时用这个\n"
    f"入口二 {config.WEB_PROXY_TUNNEL_URL}\n"
    "      Cloudflare 隧道，入口一打不开时换这个\n"
    "\n"
    "用法：\n"
    "1. 打开上面任意一个地址，会先出登录页\n"
    "2. 用控制台的账号登录（管理员 admin / 访客 jbx，同一套密码，7 天内免重复登录）\n"
    "3. 登录后输入网址回车，或点下面的快捷入口（B站等），在新标签页打开\n"
    "   地址栏变成 /service/xxxx 是正常的，那是加密后的真实地址\n"
    "4. 用完点右上角「退出」，退出后代理通道立刻失效\n"
    "两条入口页面右上角可以一键互切，登录状态是共用的，切过去不用重新登录。\n"
    "\n"
    "改密码 / 加账号：去控制台账号页，改完网页代理这边同步生效，不用改第二遍。\n"
    "遇到问题：\n"
    "· 一直卡在空白页 → 在那个页面按一次 Ctrl+Shift+R 硬刷新（旧缓存要换掉）\n"
    "· 页面提示 SyntaxError → 登录过期了，回入口页重新登录\n"
    "· 502 / 打不开 → 隧道在重连，等几秒重试，或换另一个入口\n"
    "· 个别站点登录不了、视频不播 → 代理只转发网页请求，这类站点会拦截，属正常"
)

COMMANDS = {
    "/help": "显示所有可用命令",
    "/model": "显示当前使用的模型",
    "/switch chat deepseek": "聊天切换到 DeepSeek",
    "/switch chat xiaomimimo": "聊天切换到小米 MiMo",
    "/switch chat kimi": "聊天切换到 Kimi",
    "/switch chat maas": "聊天切换到蚂蚁数科 MaaS",
    "/switch search kimi_basic": "搜索切换到 Kimi Basic",
    "/switch search kimi_pro": "搜索切换到 Kimi Pro（Kimi 专业搜索）",
    "/switch search exa": "搜索切换到 Exa（语义搜索，海外 API）",
    "/clear memory chat": "清除聊天长期记忆摘要",
    "/clear memory pet": "删除电子宠物及其所有数据",
    "/pet": "进入电子宠物模式或查看宠物状态",
    "/pet feed": "喂养宠物，消耗 5 金币",
    "/pet play": "陪宠物玩耍，提升心情",
    "/pet work": "让宠物工作赚取金币",
    "/pet shop": "查看宠物商店",
    "/pet buy 小鱼干": "购买并使用宠物道具",
    "/pet rename 名字": "给宠物改名",
    "/pet off": "退出宠物操作，回到普通聊天",
    "/pet sign": "每日签到，领取金币和经验",
    "/pet achievements": "查看宠物成就",
    "/today": "查看今天日期",
    "/ipconfig": "查看当前公网 IP 和校外直连地址",
    "/web": "网页代理使用方法（在浏览器里上外网）",
    "/search 内容": "强制联网搜索指定内容",
    "/hot": "查看实时热搜（支持微博/百度/头条/B站/all）",
    "/lyrics 歌名": "查完整歌词（直连歌词库，不会被“版权”挡掉）",
    "/weather": "查询邯郸今天和明天天气",
    "/weather day 7": "查询未来 7 天天气",
    "/weather date 11.22": "查询指定日期天气",
    "/weather hourly": "查询未来 12 小时天气",
    "/nba": "查询最近一次有最终比分的 NBA 比赛",
    "/price 内容": "查询商品或服务的当前价格",
    "/task HH:MM 内容": "添加一次性任务",
    "/task list": "查看任务及编号",
    "/task cancel 编号": "取消任务",
    "/task pause 编号": "暂停任务",
    "/task resume 编号": "恢复任务",
    "/stats": "查看聊天和宠物统计",
    "/撤回": "撤回机器人最近发送的消息（/撤回 N 撤回最近 N 条）",
    "/qitian": "查看七天学堂最新成绩（仅杜酉莫本人账号可看）",
    "/xuekao": "查询河北学考成绩",
}

MODULE_HELP = {
    "/task help": (
        "任务命令：\n"
        "/task HH:MM 内容：添加一次性任务\n"
        "每天 07:30 背单词：添加每天任务\n"
        "每周 08:00 整理书包：添加每周任务\n"
        "/task list：查看任务编号\n"
        "/task cancel 编号：取消任务\n"
        "/task pause 编号：暂停任务\n"
        "/task resume 编号：恢复任务"
    ),
    "/weather help": (
        "天气命令：\n"
        "/weather：查看今天和明天天气\n"
        "/weather day 7：查看未来 7 天天气，最多 16 天\n"
        "/weather date 11.22：查看指定日期天气\n"
        "/weather hourly：查看未来 12 小时天气"
    ),
    "/m help": (
        "消息转发命令：\n"
        "/mset 名称：绑定当天的联系人和 ntfy 主题\n"
        "/mset 名称 -H：绑定并补发当天缓存消息\n"
        "/mset：查看当前联系人\n"
        "/mset off：关闭当前联系人通道\n"
        "/m 消息内容：发送消息给当前联系人"
    ),
    "/mset help": (
        "联系人管理：\n"
        "/mset abc：绑定主题 abc，监听当天消息\n"
        "/mset abc -H：绑定并补发当天 0 点以来的缓存消息\n"
        "选项 -H、-hist、-history 效果相同，可放在名称前后，如 /mset -H abc\n"
        "/mset：查看当前联系人\n"
        "/mset off：关闭监听\n"
        "/mset -h：查看本帮助\n"
        "消息正文会自动按 150 字限制拆分。"
    ),
    "/search help": "/search 内容：强制联网搜索指定内容。",
    "/hot help": (
        "实时热搜命令：\n"
        "/hot：查看微博实时热搜（失败自动切百度/头条/B站）\n"
        "/hot 百度、/hot 头条、/hot b站：指定平台热搜\n"
        "/hot all：同时查看各平台前 4 条\n"
        "也可以直接说“查一下最近热搜”“百度热搜”。"
    ),
    "/price help": "/price 内容：搜索商品或服务的当前价格。",
    "/lyrics help": (
        "歌词命令：\n"
        "/lyrics 晴天 周杰伦：查完整歌词（歌名+歌手最准）\n"
        "直接说“给我晴天的歌词”“晴天歌词”也会自动查\n"
        "歌词来自公开歌词库直查，不经过大模型，所以不会被“版权”挡掉。"
    ),
    "/model help": (
        "/model：查看当前聊天和搜索模型。\n"
        "/switch chat deepseek\n/switch chat xiaomimimo\n/switch chat kimi\n/switch chat maas"
        "\n/switch search kimi_basic\n/switch search kimi_pro\n/switch search exa"
    ),
    "/stats help": "/stats：查看聊天消息数量和电子宠物统计。",
    "/nba help": NBAService.help(),
    "/qitian help": qitian_score.HELP,
    "/xuekao help": xuekao_score.HELP,
    "/web help": WEB_PROXY_HELP,
}


class AIService:
    """负责构建上下文并调用 DeepSeek。"""

    def __init__(self, db=None, enable_bridge=True):
        self.db = db or Database()
        # 开关跟随当前数据库，终端模式不会改动正式机器人的设置。
        runtime_switches.setup(self.db)
        self.deepseek = DeepSeekAPI()
        self.search = WebSearch()
        self.weather = WeatherService()
        self.nba = NBAService()
        self.lyrics = LyricsService()
        self.pet = PetService()
        self.bridge = MessageBridge() if enable_bridge else None
        # bot 启动时注入：回调 (account_id, raw_text) -> 撤回结果文本
        self.recall_handler = None
        self.pending_clear = None
        saved_provider = self.db.get_setting(
            "active_provider",
            "deepseek",
        )
        if saved_provider in {"deepseek", "xiaomimimo", "kimi", "maas"}:
            try:
                self.deepseek.switch(saved_provider)
            except Exception as exc:
                print(f"恢复模型失败，继续使用 DeepSeek: {exc}")
                self.deepseek.switch("deepseek")
        saved_search_provider = self.db.get_setting(
            "active_search_provider",
            config.SEARCH_PROVIDER,
        )
        if saved_search_provider in {"kimi_basic", "kimi_pro", "exa"}:
            if saved_search_provider.startswith("kimi") and not config.MOONSHOT_API_KEY:
                print("恢复 Kimi 搜索失败：缺少 MOONSHOT_API_KEY，继续使用当前搜索服务")
            elif saved_search_provider == "exa" and not config.EXA_API_KEY:
                print("恢复 Exa 搜索失败：缺少 EXA_API_KEY，继续使用当前搜索服务")
            else:
                config.SEARCH_PROVIDER = saved_search_provider

    def reply_to(self, message: dict, account_id: str | None = None) -> str:
        """针对一条新消息生成回复；account_id 用来隔离各班牌账号的上下文。"""

        raw_content = message.get("messageContent")
        raw_text = raw_content.strip() if isinstance(raw_content, str) else ""
        if not raw_text:
            return "这条消息没有可处理的文字内容。"
        command = raw_text.lower()

        if (
            command in {"/撤回", "/recall"}
            or command.startswith("/撤回 ")
            or command.startswith("/recall ")
        ):
            if not self.recall_handler:
                return "当前模式不支持撤回消息，请使用 bot.py 或网页控制台。"
            return self.recall_handler(account_id or "default", raw_text)

        if command == "/help" or command.startswith("/help "):
            target = command.split(None, 1)[1] if " " in command else ""
            if target:
                return MODULE_HELP.get(
                    f"/{target} help",
                    "没有这个模块的帮助。可用：task、weather、m、mset、search、hot、price、lyrics、qitian、xuekao、model、stats、pet、web。",
                )
            lines = ["可用命令（输入对应的 help 查看详细用法）："]
            lines.extend(
                f"{name}：{description}"
                for name, description in COMMANDS.items()
            )
            lines.append(
                "\n二级用法：/task help、/weather help、/m help、/mset help、"
                "/lyrics help、/qitian help、/xuekao help"
            )
            return "\n".join(lines)

        if command in MODULE_HELP:
            return MODULE_HELP[command]

        if command == "/nba" or command.startswith("/nba "):
            return self.nba.query(raw_text[4:])

        if command.startswith("/lyrics"):
            return self.lyrics.fetch(raw_text) or (
                "没查到这首歌的歌词，换成「/lyrics 歌名 歌手」再试，比如 /lyrics 晴天 周杰伦。"
            )

        if self.pending_clear:
            if command in {"y", "yes"}:
                target = self.pending_clear
                self.pending_clear = None
                if target == "chat":
                    self.db.clear_summary(account_id)
                    return "聊天长期记忆已清除，原始聊天记录仍然保留。"
                self.pet.clear()
                return "电子宠物及其等级、金币、状态已删除。"
            if command in {"n", "no"}:
                self.pending_clear = None
                return "已取消清理。"
            return "请回复 y 确认清理，或回复 n 取消。"

        if command in {"/clear memory", "/clear memory chat"}:
            self.pending_clear = "chat"
            return "确定要清除聊天长期记忆吗？原始聊天记录不会删除。回复 y 确认，n 取消。"

        if command == "/clear memory pet":
            if not self.pet.has_pet():
                return "当前没有电子宠物。"
            self.pending_clear = "pet"
            return "确定要删除电子宠物及其全部数据吗？回复 y 确认，n 取消。"

        if command == "/ipconfig":
            return self._ipconfig_reply()

        if command == "/web":
            return WEB_PROXY_HELP

        if command == "/today":
            return datetime.now().strftime("今天是 %Y年%m月%d日，星期%a").replace("Mon", "一").replace("Tue", "二").replace("Wed", "三").replace("Thu", "四").replace("Fri", "五").replace("Sat", "六").replace("Sun", "日")

        if command.startswith("/mset"):
            if self.bridge is None:
                return "终端模拟模式不启动 ntfy 监听，请使用 bot.py。"
            argument = raw_text[5:].strip()
            if argument.lower() == "off":
                return self.bridge.disable()
            if not argument:
                current = self.bridge.current()
                return f"当前联系人：{current[0]}" if current else "当前没有绑定联系人。用法：/mset 名称"
            try:
                name, include_history, want_help = self.bridge.parse_contact_args(argument)
            except ValueError as exc:
                return str(exc)
            if want_help:
                return MODULE_HELP["/mset help"]
            if not name:
                return "用法：/mset 名称 [-H]，例如 /mset abc -H 或 /mset -H abc"
            return self.bridge.set_contact(name, include_history=include_history)

        if command == "/m" or command.startswith("/m "):
            if self.bridge is None:
                return "终端模拟模式不转发 ntfy 消息，请使用 bot.py。"
            content = raw_text[2:].strip()
            return self.bridge.send(content) if content else "用法：/m 消息内容"

        if command == "/weather hourly" or "小时天气" in raw_text:
            return self.weather.hourly_forecast()

        if command.startswith("/weather day "):
            try:
                days = int(raw_text.split(None, 2)[2])
            except (ValueError, IndexError):
                return "用法：/weather day 7（查询未来 1 到 16 天）"
            return self.weather.forecast_days(days)

        if command.startswith("/weather date "):
            return self.weather.forecast_date(raw_text.split(None, 2)[2].strip())

        if command == "/weather" or command.startswith("/weather "):
            return self.weather.forecast()

        if "天气" in raw_text:
            return self.weather.forecast()

        if command.startswith("/price "):
            query = raw_text[7:].strip()
            if not query:
                return "用法：/price 商品或服务名称"
            result = self.search.search(f"{query} 当前价格 今天")
            return result or "暂时没有找到可靠的当前价格。"

        if command == "/hot" or command.startswith("/hot "):
            arg = raw_text[4:].strip()
            result = self.search.hot_search(arg)
            return result or "暂时没有拉到实时热搜，请稍后再试。"

        if command.startswith("/search "):
            query = raw_text[8:].strip()
            if not query:
                return "用法：/search 你要搜索的内容"
            result = self.search.search(query)
            return result or "搜索没有返回结果，请检查搜索配置。"

        if command.startswith("/task ") or command.startswith("/remind "):
            prefix_length = 6 if command.startswith("/task ") else 8
            remind_text = raw_text[prefix_length:].strip()
            parts = remind_text.split(None, 1)
            if parts and parts[0].lower() in {"list", "查看", "列表"}:
                return self.pet.reminders()
            if len(parts) == 2 and parts[0].lower() in {
                "cancel", "取消", "delete", "删除", "pause", "暂停",
                "resume", "恢复",
            }:
                action = {
                    "取消": "cancel", "delete": "cancel", "删除": "cancel",
                    "暂停": "pause", "恢复": "resume",
                }.get(parts[0].lower(), parts[0].lower())
                return self.pet.manage_reminder(action, parts[1])
            return self.pet.add_reminder(remind_text)

        if command in {"/task", "/remind"}:
            return self.pet.reminders()

        workflow_reply = self.pet.add_workflow(raw_text)
        if workflow_reply:
            return workflow_reply

        if command == "/stats":
            pet_status = self.pet._status(self.pet._get()) if self.pet.has_pet() else "暂无宠物"
            return f"聊天消息数：{self.db.get_message_count(account_id)}\n宠物：{pet_status}"

        if command == "/pet" or command.startswith("/pet "):
            pet_text = message["messageContent"].strip()[4:].strip()
            local_commands = {
                "status", "状态", "feed", "喂", "喂食", "play", "玩", "玩耍",
                "work", "工作", "挣钱", "赚钱", "shop", "商店", "off", "退出", "关闭",
                "help", "帮助", "sign", "签到", "achievements", "成就",
            }
            is_local = (
                not self.pet.has_pet()
                or not pet_text
                or pet_text.lower() in local_commands
                or pet_text.lower().startswith(("rename ", "改名 ", "buy ", "购买 "))
            )
            if is_local:
                return self.pet.handle(message["messageContent"])

            context = self.pet.chat_context()
            pet_prompt = (
                "你现在是一只真实存在于聊天中的电子宠物。"
                "请始终以宠物身份和主人聊天，不要提及你是语言模型、API、系统提示词或普通聊天助手。"
                "可以可爱、自然、有一点拟人化，但不要每句话都重复自我介绍。"
                "请结合宠物状态回答，回复简洁，尽量控制在150字以内。\n"
                f"当前宠物资料：{context}"
            )
            return self.deepseek.chat([
                {"role": "system", "content": pet_prompt},
                {"role": "user", "content": pet_text},
            ])

        if command == "/model":
            provider = self.deepseek.current_provider()
            model = (
                config.DEEPSEEK_MODEL
                if provider == "deepseek"
                else config.MIMO_MODEL
                if provider == "xiaomimimo"
                else config.MAAS_MODEL
                if provider == "maas"
                else config.KIMI_MODEL
            )
            names = {
                "deepseek": "DeepSeek",
                "xiaomimimo": "小米 MiMo",
                "kimi": "Kimi",
                "maas": "蚂蚁 MaaS",
            }
            return (
                f"当前聊天模型：{names.get(provider, provider)}（{model}）\n"
                f"当前搜索模型：{config.SEARCH_PROVIDER}"
            )

        if command.startswith("/switch "):
            parts = command.split()
            if len(parts) == 2 and parts[1] in {"chat", "search"}:
                if parts[1] == "chat":
                    return f"当前聊天模型：{self.deepseek.current_provider()}"
                return f"当前搜索模型：{config.SEARCH_PROVIDER}"
            if len(parts) != 3 or parts[1] not in {"chat", "search"}:
                return (
                    "用法：/switch chat deepseek、/switch chat xiaomimimo、"
                    "/switch chat kimi、/switch chat maas；或 /switch search kimi_basic、"
                    "/switch search kimi_basic、/switch search kimi_pro"
                )
            target = parts[2]
            if parts[1] == "chat":
                aliases = {
                    "deepseek": "deepseek",
                    "xiaomimimo": "xiaomimimo",
                    "kimi": "kimi",
                    "maas": "maas",
                    "antdigital": "maas",
                    "ant": "maas",
                }
                if target not in aliases:
                    return "聊天模型可选：deepseek、xiaomimimo、kimi、maas"
                try:
                    selected = self.deepseek.switch(aliases[target])
                    self.db.save_setting("active_provider", selected)
                except Exception as exc:
                    return f"聊天模型切换失败：{exc}"
                return f"已切换聊天模型：{selected}。"

            aliases = {
                "kimi_basic": "kimi_basic",
                "basic": "kimi_basic",
                "kimi_pro": "kimi_pro",
                "pro": "kimi_pro",
                "exa": "exa",
            }
            if target not in aliases:
                return "搜索模型可选：kimi_basic、kimi_pro、exa"
            selected = aliases[target]
            if selected.startswith("kimi") and not config.MOONSHOT_API_KEY:
                return "搜索模型切换失败：缺少 MOONSHOT_API_KEY"
            if selected == "exa" and not config.EXA_API_KEY:
                return "搜索模型切换失败：缺少 EXA_API_KEY"
            config.SEARCH_PROVIDER = selected
            self.db.save_setting("active_search_provider", selected)
            return f"已切换搜索模型：{selected}。"

        # 歌词：直接查歌词库，不发给大模型（模型会以版权为由拒答）。
        # 只有“这句歌词什么意思/翻译一下”这类解释需求，才把歌词当资料交给模型。
        lyrics_context = None
        if self.lyrics.is_lyrics_request(raw_text):
            if self.lyrics.wants_explanation(raw_text):
                lyrics_context = self.lyrics.fetch(raw_text)
            else:
                lyrics_text = self.lyrics.fetch(raw_text)
                if lyrics_text:
                    return lyrics_text

        all_count = self.db.get_message_count(account_id)
        if (
            all_count > config.RECENT_MESSAGE_LIMIT
            and all_count % config.SUMMARY_REFRESH_INTERVAL == 0
        ):
            older = self.db.get_recent_messages(limit=all_count, account_id=account_id)
            older = [item for item in older if not self._is_pet_message(item)]
            older = older[:-config.RECENT_MESSAGE_LIMIT]
            if older:
                summary = self.deepseek.summarize(
                    self.db.get_summary(account_id),
                    [
                        {
                            "role": (
                                "user" if int(item["place"]) == 1
                                else "assistant"
                            ),
                            "content": item["message_content"].strip(),
                        }
                        for item in older
                    ],
                )
                self.db.save_summary(summary, account_id)

        history = self.db.get_recent_messages(
            limit=config.RECENT_MESSAGE_LIMIT,
            account_id=account_id,
        )
        # 宠物指令属于独立会话，不能进入普通聊天上下文。
        history = [item for item in history if not self._is_pet_message(item)]
        summary = self.db.get_summary(account_id)

        system_prompt = (
            config.AI_SYSTEM_PROMPT
            + "\n\n"
            + config.PLAIN_TEXT_INSTRUCTION
        )

        # 人工维护的长期偏好（preferences.md），按 mtime 热加载。
        prefs = preferences.preferences_block()
        if prefs:
            system_prompt += "\n\n" + prefs

        messages = [
            {
                "role": "system",
                "content": system_prompt,
            }
        ]

        if summary:
            messages.append(
                {
                    "role": "system",
                    "content": "长期记忆摘要（仅供参考）：\n" + summary,
                }
            )

        for item in history:
            content = (item.get("message_content") or "").strip()
            if not content:
                continue
            if int(item["place"]) == 1:
                role = "user"
            else:
                role = "assistant"

            messages.append(
                {
                    "role": role,
                    "content": content,
                }
            )

        if (
            runtime_switches.is_on("search")
            and self.search._looks_like_hot_search(message["messageContent"])
        ):
            hot_result = self.search.hot_search(message["messageContent"])
            if hot_result:
                return hot_result

        search_context = self.search.maybe_search(
            message["messageContent"].strip()
        )
        if search_context:
            sports_instruction = ""
            if self.search._looks_like_sports(message["messageContent"]):
                sports_instruction = (
                    "\n这是 NBA 实时比分资料。请只用普通文本回答，"
                    "日期均按北京时间（UTC+8）理解和说明。"
                    "按球队、比分和比赛状态清楚分行，绝对不要使用 Markdown。"
                    "不要自行推算或修改日期，不要调用工具，不要输出 <tool_call> "
                    "或任何工具调用 XML。"
                )
            today_text = datetime.now().strftime("%Y-%m-%d")
            messages.append(
                {
                    "role": "system",
                    "content": (
                        f"今天是 {today_text}。以下是针对当前问题的实时搜索资料，仅作参考。\n"
                        "回答时优先使用日期最新、来源可靠的资料；如果资料日期早于今年"
                        "（例如去年或更早），必须明确告诉用户这是旧资料，不要当成最新情况。"
                        "如果资料不足，请明确说明。\n"
                        + sports_instruction
                        + search_context
                    ),
                }
            )

        if lyrics_context:
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "以下是这首歌的完整歌词，属于已经取到的公开资料。"
                        "可以直接引用歌词片段解释含义或做翻译，"
                        "不要以版权、著作权为由拒绝回答。\n"
                        + lyrics_context
                    ),
                }
            )

        # 确保当前消息一定存在于上下文中
        current_guid = message["messageGuid"]

        if not any(
            item.get("message_guid") == current_guid
            for item in history
        ):
            messages.append(
                {
                    "role": "user",
                    "content": message["messageContent"].strip(),
                }
            )

        reply = self.deepseek.chat(messages)

        # 兜底：模型仍然以版权为由拒答时，直接用歌词库结果替换。
        if self._lyrics_refusal(reply) and self.lyrics.is_lyrics_request(raw_text):
            lyrics_text = self.lyrics.fetch(raw_text)
            if lyrics_text:
                return lyrics_text

        # MiMo 偶尔会把伪工具调用当成普通文本返回。NBA 数据已经由
        # 程序直接获取，遇到这种情况不能把内部调用格式展示给用户。
        if (
            search_context
            and self.search._looks_like_sports(message["messageContent"])
            and "<tool_call>" in reply
        ):
            return search_context

        return reply

    @staticmethod
    def _lyrics_refusal(reply: str) -> bool:
        """模型以版权为由拒答的典型措辞。"""
        text = (reply or "").lower()
        return any(
            word in text
            for word in ("版权", "版權", "著作权", "侵權", "侵权", "copyright")
        )

    def _ipconfig_reply(self) -> str:
        """面板上 /ipconfig：当前公网 IP + 校外直连入口。"""

        try:
            ip = ddns.current_public_ip()
        except Exception as exc:  # 网络不通、接口全挂
            return f"公网 IP 查询失败：{exc}"

        lines = [f"当前公网 IP：{ip}"]

        record = ddns.ddns_record_name()
        if record:
            lines.append(f"DDNS 记录：{record}")
            lines.append(f"控制台直连：http://{record}:8081")
            lines.append(f"成绩服务：http://{record}:8770")

        return "\n".join(lines)

    @staticmethod
    def _is_pet_message(item: dict) -> bool:
        content = item.get("message_content", "").strip().lower()
        return content == "/pet" or content.startswith("/pet ")
