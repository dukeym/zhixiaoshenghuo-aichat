#!/bin/bash
# 服务看门狗（2026-12-20）：cron 每 5 分钟跑一次，谁掉了拉谁
# 夜间 23:00-05:59 不碰聊天机器人——那是 crontab 特意停的，06:00 会自己开
# 日志：/root/logs/keepalive.log（只在真的动手时写一行）

LOG=/root/logs/keepalive.log
mkdir -p /root/logs
H=$(date +%H); H=${H#0}; [ -z "$H" ] && H=0
STAMP=$(date '+%F %T')

say() { echo "[$STAMP] $*" >> "$LOG"; }

for s in ntfy qitian-board cloudflared ddns web-proxy; do
  if ! /etc/init.d/$s status >/dev/null 2>&1; then
    say "$s 没在跑，重新拉起"
    /etc/init.d/$s start >> "$LOG" 2>&1
    sleep 1
  fi
done

if [ "$H" -ge 6 ] && [ "$H" -lt 23 ]; then
  if ! /etc/init.d/zhixiaoshenghuo-aichat status >/dev/null 2>&1; then
    say "zhixiaoshenghuo-aichat 没在跑，重新拉起"
    /etc/init.d/zhixiaoshenghuo-aichat start >> "$LOG" 2>&1
  fi
fi

# cron 自己也要活着，否则 23:00/06:00 的定时和这个看门狗全失效
pgrep -x cron >/dev/null 2>&1 || {
  say "cron 没在跑，重新拉起"
  /etc/init.d/cron start >> "$LOG" 2>&1
}

# 日志封顶 2000 行
if [ -f "$LOG" ] && [ "$(wc -l < "$LOG")" -gt 2000 ]; then
  tail -n 500 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
