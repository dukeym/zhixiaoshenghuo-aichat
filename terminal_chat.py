import uuid
from datetime import datetime

from ai_service import AIService
from database import Database
from app_logging import safe_text


def main():
    # 终端测试使用独立数据库，避免污染正式班牌聊天记录。
    service = AIService(
        db=Database("terminal_chat.db"),
        enable_bridge=False,
    )

    print("终端模拟聊天已启动")
    print("输入 /switch chat kimi 切换聊天模型")
    print("输入 /switch search kimi_basic 或 /switch search kimi_pro 切换搜索模型")
    print("输入 /model 查看当前模型")
    print("输入 /quit 退出")
    print()

    while True:
        try:
            content = input("你：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n终端模拟聊天已退出")
            break

        if not content:
            continue

        if content == "/quit":
            print("终端模拟聊天已退出")
            break

        message = {
            "messageGuid": "terminal-" + str(uuid.uuid4()),
            "messageContent": content,
            "insertTime": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "place": 1,
        }

        try:
            service.db.save_message(message)
            reply = service.reply_to(message)
            replies = reply if isinstance(reply, list) else [reply]
            for item in replies:
                print("AI：" + safe_text(item))
            print()
        except Exception as exc:
            print(f"AI 请求失败：{safe_text(str(exc))}\n")


if __name__ == "__main__":
    main()
