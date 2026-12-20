#!/system/bin/sh
# 开机自启：把 chroot 里的服务全部拉起来（2026-12-20 建立，幂等，可重复执行）
# 位置：/data/adb/service.d/ —— Magisk 开机后以 root 执行
# 日志：/data/local/tmp/chroot-boot.log
#
# 注意：23:00-05:59 是夜间关机窗口（chroot crontab 里 23:00 stop / 06:00 start），
# 这段时间开机不启动聊天机器人，避免把用户特意关掉的服务又拉起来。

LOG=/data/local/tmp/chroot-boot.log
CH=/data/data/com.termux/files/home/enter-chroot.sh
SERVICES="ntfy qitian-board cloudflared ddns web-proxy"

log() { echo "[$(date '+%m-%d %H:%M:%S')] $*" >> "$LOG"; }

log "==== 开机启动开始 ===="

i=0
while [ ! -x "$CH" ]; do
  i=$((i+1))
  if [ $i -ge 300 ]; then log "!! 等不到 $CH，放弃"; exit 1; fi
  sleep 2
done
log "enter-chroot.sh 就绪（等待 $((i*2))s）"

i=0
while ! sh "$CH" -c true >/dev/null 2>&1; do
  i=$((i+1))
  if [ $i -ge 60 ]; then log "!! chroot 进不去，放弃"; exit 1; fi
  sleep 5
done
log "chroot 可用（等待 $((i*5))s）"

# 定时任务守护：夜间 23:00 停、06:00 起全靠 cron，cron 不自启等于定时全废
sh "$CH" -c "/etc/init.d/cron status >/dev/null 2>&1 || /etc/init.d/cron start" >/dev/null 2>&1
log "cron: $(sh "$CH" -c '/etc/init.d/cron status' 2>&1 | tail -1)"

H=$(date +%H); H=${H#0}; [ -z "$H" ] && H=0
# 测试用：FAKE_HOUR=23 可强制走夜间分支
[ -n "$FAKE_HOUR" ] && H=$FAKE_HOUR
if [ "$H" -ge 23 ] || [ "$H" -lt 6 ]; then
  NIGHT=1
  log "夜间窗口（${H} 点），聊天机器人不启动，等 06:00 的 cron"
else
  NIGHT=0
fi

for s in $SERVICES; do
  log "$s: $(sh "$CH" -c "/etc/init.d/$s start" 2>&1 | tail -1)"
done

if [ "$NIGHT" = "1" ]; then
  log "zhixiaoshenghuo-aichat: 夜间跳过"
else
  log "zhixiaoshenghuo-aichat: $(sh "$CH" -c '/etc/init.d/zhixiaoshenghuo-aichat start' 2>&1 | tail -1)"
fi

# 七天学堂 token 同步（App 数据库 -> qitian-board/data）
sh /data/data/com.termux/files/home/qt-token-sync.sh >> "$LOG" 2>&1

log "---- 最终状态 ----"
for s in ntfy qitian-board cloudflared zhixiaoshenghuo-aichat ddns web-proxy cron; do
  printf '%s: %s\n' "$s" "$(sh "$CH" -c "/etc/init.d/$s status" 2>&1 | tail -1)" >> "$LOG"
done
log "==== 开机启动结束 ===="
