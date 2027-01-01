"""Cloudflare DDNS：公网 IP 变了就更新 A 记录。

电信宽带的公网 IP 会隔段时间变化，这个脚本每次运行检测一次出口 IP，
和 Cloudflare 上的 A 记录比对，不一致才调用 API 修改，IP 没变不碰接口。

配置写在 .env（或直接给环境变量）：

    CLOUDFLARE_API_TOKEN=...        # 权限只要 Zone.DNS:Edit
    CLOUDFLARE_ZONE=example.com     # 你的根域名，也可以改用 CLOUDFLARE_ZONE_ID
    DDNS_RECORD=home.example.com    # 要更新的 A 记录名
    DDNS_PROXIED=true               # 是否开启橙云代理，默认 true
    DDNS_TTL=120                    # 橙云开启时 TTL 由 Cloudflare 接管，这里只是兜底

用法：

    python ddns.py --print-ip       # 只看当前公网 IP
    python ddns.py --dry-run        # 走完流程但不写 Cloudflare
    python ddns.py                  # 检查并更新，IP 未变直接退出
    python ddns.py --force          # 忽略本地缓存，强制核对一次

定时运行（每 5 分钟，crontab -e 加一行）：

    */5 * * * * cd /home/dukeym/ai-chat-bot && .venv/bin/python ddns.py >> ddns-cron.log 2>&1

或者用 systemd timer（/etc/systemd/system/cloudflare-ddns.service）：

    [Unit]
    Description=Cloudflare DDNS
    After=network-online.target

    [Service]
    Type=oneshot
    WorkingDirectory=/home/dukeym/ai-chat-bot
    ExecStart=/home/dukeym/ai-chat-bot/.venv/bin/python ddns.py

对应 .timer：

    [Unit]
    Description=Run Cloudflare DDNS every 5 minutes

    [Timer]
    OnBootSec=1min
    OnUnitActiveSec=5min

    [Install]
    WantedBy=timers.target

注意：检测 IP 默认直连、不走 http_proxy，否则拿到的是代理出口 IP。
如果这台机器确实必须走代理才能上网，设置 DDNS_TRUST_ENV=true。
"""

import argparse
import ipaddress
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

from app_logging import get_logger


API_BASE = "https://api.cloudflare.com/client/v4"
IP_ENDPOINTS = (
    "https://myip4.ipip.net",
    "https://myip.ipip.net",
    "https://api.ipify.org",
    "https://ipv4.icanhazip.com",
    "https://ifconfig.me/ip",
    "https://ipinfo.io/ip",
)
STATE_PATH = Path(__file__).with_name(".ddns_state.json")

logger = get_logger("ddns")


def make_session() -> requests.Session:
    session = requests.Session()
    # 默认直连：走代理时检测到的是代理出口 IP，会把解析指错地方。
    if os.getenv("DDNS_TRUST_ENV", "").strip().lower() != "true":
        session.trust_env = False
    session.headers["User-Agent"] = "aichat-ddns/1.0"
    return session


def public_ip(session: requests.Session) -> str:
    errors = []
    for url in IP_ENDPOINTS:
        try:
            response = session.get(url, timeout=8)
            response.raise_for_status()
            text = response.text.strip()
            # ipip 返回“当前 IP：1.2.3.4 来自于：…”，ipify/icanhazip 返回纯 IP
            match = re.search(r"(?<!\d)(\d{1,3}(?:\.\d{1,3}){3})(?!\d)", text)
            value = match.group(1) if match else text.splitlines()[0].strip()
            return str(ipaddress.IPv4Address(value))
        except Exception as exc:  # 单个源失败就换下一个
            errors.append(f"{url} → {exc}")
    raise RuntimeError("获取公网 IP 失败：" + "；".join(errors))


# 命令里连续点几次不用每次都去问公共接口，缓存 30 秒。
_ip_cache = {"ip": "", "at": 0.0}


def current_public_ip(ttl: int = 30) -> str:
    """给命令/面板用的便捷入口：直连探测当前出口公网 IP（带缓存）。"""

    now = time.time()

    if _ip_cache["ip"] and now - _ip_cache["at"] < ttl:
        return _ip_cache["ip"]

    ip = public_ip(make_session())
    _ip_cache["ip"] = ip
    _ip_cache["at"] = now

    return ip


def ddns_record_names() -> list:
    """DDNS 维护的记录名列表，支持逗号分隔多条（home.a.com,web.a.com）。"""

    raw = os.getenv("DDNS_RECORD", "")
    return [part.strip() for part in raw.split(",") if part.strip()]


# 这些前缀的网卡属于 TUN/VPN（Clash、WireGuard…），而 tunl0/ip6tnl0 是内核默认的隧道占位设备，不算。
TUN_PREFIXES = ("tun", "utun", "wg", "clash", "tailscale", "zt")
TUN_IGNORED = {"tunl0", "ip6tnl0", "sit0"}
NET_SYSFS = Path("/sys/class/net")


def tunnel_interfaces() -> list:
    """正在工作的 TUN/VPN 网卡名。

    TUN 一开，所有出站流量都被劫持，探测到的"公网 IP"是代理出口 IP，写进 DNS
    会把解析指到别的机房（真实踩过：两条 A 记录被写成 GCP 的 35.76.x.x）。
    所以探测到这类网卡时宁可不更新——家宽真实 IP 并没有变。
    """

    names = []
    try:
        names = [entry.name for entry in NET_SYSFS.iterdir()]
    except OSError:
        try:
            rows = Path("/proc/net/route").read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            return []
        names = [row.split()[0] for row in rows if row.split()]

    found = []
    for name in names:
        if name in TUN_IGNORED or not name.startswith(TUN_PREFIXES):
            continue
        try:
            state = (NET_SYSFS / name / "operstate").read_text(encoding="utf-8").strip()
        except OSError:
            state = ""
        if state and state not in ("up", "unknown"):
            continue
        found.append(name)
    return sorted(found)


def ddns_record_name() -> str:
    """DDNS 维护的第一条记录名（面板 /ipconfig 用它拼直连地址），没配就返回空串。"""

    names = ddns_record_names()
    return names[0] if names else ""


class Cloudflare:
    def __init__(self, token: str, session: requests.Session):
        self.session = session
        self.session.headers["Authorization"] = f"Bearer {token}"

    def call(self, method: str, path: str, **kwargs):
        response = self.session.request(
            method, API_BASE + path, timeout=20, **kwargs
        )
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError(f"Cloudflare 返回了非 JSON 内容：HTTP {response.status_code}")
        if not payload.get("success"):
            # Cloudflare 的统一返回字段是 success；这里早期误写成 ok，
            # 导致每次正常响应都被当成失败（报错内容为空的 []）。
            raise RuntimeError(
                f"Cloudflare API 报错：{payload.get('errors')}"
                f" (HTTP {response.status_code})"
            )
        return payload["result"]

    def zone_id(self, zone_name: str) -> str:
        fixed = os.getenv("CLOUDFLARE_ZONE_ID", "").strip()
        if fixed:
            return fixed
        rows = self.call("GET", "/zones", params={"name": zone_name, "per_page": 1})
        if not rows:
            raise RuntimeError(f"找不到域名 {zone_name}，检查 token 权限或域名拼写")
        return rows[0]["id"]

    def find_record(self, zone_id: str, name: str):
        rows = self.call(
            "GET",
            f"/zones/{zone_id}/dns_records",
            params={"type": "A", "name": name},
        )
        return rows[0] if rows else None

    def create_record(self, zone_id: str, name: str, ip: str, proxied: bool, ttl: int):
        return self.call(
            "POST",
            f"/zones/{zone_id}/dns_records",
            json={"type": "A", "name": name, "content": ip, "ttl": ttl, "proxied": proxied},
        )

    def update_record(self, zone_id: str, record_id: str, name: str, ip: str, proxied: bool, ttl: int):
        return self.call(
            "PATCH",
            f"/zones/{zone_id}/dns_records/{record_id}",
            json={"type": "A", "name": name, "content": ip, "ttl": ttl, "proxied": proxied},
        )


def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(name: str, ip: str):
    state = load_state()
    state[name] = ip
    try:
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入本地状态失败（不影响解析）：%s", exc)


def sync_record(client, zone_id, record_name, ip, proxied, ttl, dry_run=False) -> bool:
    """把一条 A 记录同步到 ip。返回 True 表示确实改动了（或 dry-run 下会改动）。"""

    record = client.find_record(zone_id, record_name)

    if record is None:
        if dry_run:
            logger.info("[dry-run] 记录不存在，将新建 %s → %s", record_name, ip)
            return True
        client.create_record(zone_id, record_name, ip, proxied, ttl)
        logger.info("已新建 A 记录 %s → %s", record_name, ip)
        return True

    if record["content"] == ip:
        logger.info("%s 已经是 %s，不需要改", record_name, ip)
        return False

    if dry_run:
        logger.info("[dry-run] 将把 %s 从 %s 改为 %s", record_name, record["content"], ip)
        return True

    old = record["content"]
    client.update_record(zone_id, record["id"], record_name, ip, proxied, ttl)
    logger.info("已更新 %s：%s → %s", record_name, old, ip)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Cloudflare DDNS 更新器")
    parser.add_argument("--dry-run", action="store_true", help="只打印结果，不修改解析")
    parser.add_argument("--print-ip", action="store_true", help="只输出当前公网 IP")
    parser.add_argument("--force", action="store_true", help="忽略本地缓存，强制核对")
    args = parser.parse_args()

    load_dotenv()
    session = make_session()

    try:
        ip = public_ip(session)
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1

    logger.info("当前公网 IP：%s", ip)

    tunnels = tunnel_interfaces()
    if tunnels and os.getenv("DDNS_IGNORE_TUN", "").strip().lower() != "true":
        logger.warning(
            "检测到 TUN/VPN 网卡（%s），探测到的 %s 可能是代理出口 IP，跳过本次更新"
            "（家宽真实 IP 没变，不用改解析；确实要走代理更新就设 DDNS_IGNORE_TUN=true）",
            "、".join(tunnels),
            ip,
        )
        if args.print_ip:
            print(ip)
        return 0

    if args.print_ip:
        print(ip)
        return 0

    token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    record_names = ddns_record_names()
    zone_name = os.getenv("CLOUDFLARE_ZONE", "").strip()

    if not token:
        logger.error("缺少 CLOUDFLARE_API_TOKEN，请在 .env 里补上（权限 Zone.DNS:Edit）")
        return 2
    if not record_names:
        logger.error("缺少 DDNS_RECORD，例如 DDNS_RECORD=home.example.com")
        return 2
    if not zone_name and not os.getenv("CLOUDFLARE_ZONE_ID", "").strip():
        logger.error("缺少 CLOUDFLARE_ZONE 或 CLOUDFLARE_ZONE_ID")
        return 2

    state = load_state()
    pending = [name for name in record_names if args.force or state.get(name) != ip]
    if not pending:
        logger.info("IP 没有变化，跳过更新")
        return 0

    proxied = os.getenv("DDNS_PROXIED", "true").strip().lower() == "true"
    ttl = int(os.getenv("DDNS_TTL", "120"))

    client = Cloudflare(token, session)
    try:
        zone_id = client.zone_id(zone_name)
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1

    code = 0
    for record_name in pending:
        try:
            changed = sync_record(client, zone_id, record_name, ip, proxied, ttl, args.dry_run)
        except RuntimeError as exc:
            logger.error("%s：%s", record_name, exc)
            code = 1
            continue
        if changed and not args.dry_run:
            save_state(record_name, ip)

    return code


if __name__ == "__main__":
    sys.exit(main())
