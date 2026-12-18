# 自建 ntfy（解决国内打不开 ntfy.sh）

## 为什么自建

`ntfy.sh` 在国外，国内手机端经常连不上或很慢：App 里一直转圈、消息延迟几分钟、甚至完全收不到。自建后手机连的是自己的域名，走 Cloudflare Tunnel，国内直连稳定得多；同时保留 ntfy 的 App 推送能力，不用改任何业务代码——`message_bridge.py` 里所有地址都基于 `config.NTFY_BASE_URL`。

## 现网结构

```text
手机 ntfy App / 浏览器
        │  https://ntfy.dukeym.sryze.cc
        ▼
Cloudflare（DNS + Tunnel）
        │  http2，本机 127.0.0.1:2586
        ▼
ntfy 2.38.4（aarch64 静态二进制，init.d 常驻）
        │
        ▼
bot.py（message_bridge 用 WSS 订阅 + HTTP 发布，失败回退 /json 长连接）
```

## 服务器文件

| 路径 | 说明 |
| --- | --- |
| `/opt/ntfy/bin/ntfy` | 静态二进制（2.38.4，linux arm64） |
| `/etc/ntfy/server.yml` | 服务端配置 |
| `/var/cache/ntfy/cache.db` | 消息缓存（24 小时） |
| `/var/log/ntfy.log` | 运行日志 |
| `/etc/init.d/ntfy` | 启停脚本，`update-rc.d ntfy defaults` 开机自启 |

`/etc/ntfy/server.yml`：

```yaml
base-url: "https://ntfy.dukeym.sryze.cc"
listen-http: "127.0.0.1:2586"     # 只听回环，公网入口只有 Cloudflare
behind-proxy: true
cache-file: "/var/cache/ntfy/cache.db"
cache-duration: "24h"
upstream-base-url: "https://ntfy.sh"   # 仅 iOS 后台推送需要走官方 APNs 中继
```

## 常用命令

```bash
service ntfy status          # 运行状态
service ntfy restart         # 重启
tail -f /var/log/ntfy.log    # 日志
curl -s http://127.0.0.1:2586/v1/health
curl -s https://ntfy.dukeym.sryze.cc/v1/health
```

## Cloudflare 侧

`/etc/cloudflared/config.yml` 的 ingress 里已加一条（在 `http_status:404` 之前）：

```yaml
  - hostname: ntfy.dukeym.sryze.cc
    service: http://127.0.0.1:2586
```

DNS 用 `cloudflared tunnel route dns zhixiaoshenghuo-aichat ntfy.dukeym.sryze.cc` 生成的 CNAME 指向隧道，无需公网 IP 端口映射。

## 手机端怎么用

1. App（ntfy，Android/iOS 都有）→ 设置里把 **Server URL（Default server）** 改成 `https://ntfy.dukeym.sryze.cc`；
2. 订阅的主题名和以前完全一样（`/mset` 时返回的那个），不用重新绑定；
3. 不想装 App：浏览器或微信里直接打开 `https://ntfy.dukeym.sryze.cc/主题名`，一样能收发（页面上有发送框）。

注意：iOS 的自建服务器后台推送依赖 `upstream-base-url` 指到官方中继（已配），但这条中继仍走 `ntfy.sh`；如果 iOS 端推送不稳，改用网页版或 Android 端最省事。

## 换机器 / 重装步骤

```bash
# 1. 装二进制（arm64；x86_64 换成 ntfy_2.38.4_linux_amd64.tar.gz）
curl -sL -o /tmp/ntfy.tgz https://github.com/binwiederhier/ntfy/releases/download/v2.38.4/ntfy_2.38.4_linux_arm64.tar.gz
tar xzf /tmp/ntfy.tgz -C /tmp && install -m 755 /tmp/ntfy_2.38.4_linux_arm64/ntfy /opt/ntfy/bin/ntfy

# 2. 写 /etc/ntfy/server.yml（内容见上）

# 3. 起服务（init.d 脚本内容见仓库外部署记录，或直接用）
nohup /opt/ntfy/bin/ntfy serve --config /etc/ntfy/server.yml >> /var/log/ntfy.log 2>&1 &

# 4. 隧道加 ingress + DNS，重启 cloudflared
service cloudflared restart

# 5. 项目 .env 改 NTFY_BASE_URL，重启 bot
service zhixiaoshenghuo-aichat restart
```

## 排查

- 手机打不开：先 `curl https://ntfy.dukeym.sryze.cc/v1/health`，看 Cloudflare 通不通；再 `service ntfy status`。
- 能发不能收：看 `grep ntfy /var/log/zhixiaoshenghuo-aichat.log`，正常应有 `ntfy WebSocket 已连接：主题`；出现 `断开…稍后重连` 会自动回退到 `/json` 长连接。
- 消息重复：`message_bridge` 按消息 id 去重，重复出现说明缓存被清过，属正常兜底。
- 公网 530 / 502（ntfy 进程健康、域名却打不开）：先数隧道实例。`/proc` 受限时用
  ```sh
  for p in /proc/[0-9]*; do a0=$(tr '\0' '\n' < $p/cmdline 2>/dev/null | head -1); [ "$a0" = /usr/bin/cloudflared ] && echo $p; done
  ```
  多于 1 个就是多实例抢同一条 tunnel（典型：老 `/usr/local/sbin/cloudflared-supervisor` 的 `while :` 守护 + 新 init.d 并存）。处理：杀掉多余实例 → `service cloudflared restart` → 只留一个。老守护脚本已改名 `cloudflared-supervisor.disabled`，不会再拉起。
- 服务器重启后域名全挂：查开机自启链接 `ls /etc/rc2.d | grep cloudflared`，没有就 `update-rc.d cloudflared defaults`（注意 systemctl 是 stub，会报 unit 不存在，忽略）。
- 服务器自身 `curl` 测公网域名偶发 000/502 不代表服务挂了：这台机器出网被路由器透明代理接管（trace 显示的出口 IP 是海外 IPv6 且每次不同），抖动来自代理。判断服务好坏以外部网络访问为准。
