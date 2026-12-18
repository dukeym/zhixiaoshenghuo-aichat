import time

from http.cookies import SimpleCookie
from urllib.parse import urlparse

import requests

import config
from app_logging import get_logger, safe_text


logger = get_logger("chat_api")


class ChatAPI:
    """聊天平台 API 客户端。

    每个班牌账号一个实例：账号参数（authorization / cookie / guardianId 等）
    来自 `chat_accounts` 表；不传 `account` 时用 `.env` 里的老配置，兼容
    终端测试脚本。

    Cookie 自动更新：登录接口 `V4LoginByDingUserId` 只需要请求头里的
    authorization（不变）+ 固定的 dingUserId / corpId，就能换回新的
    authorization 和 Set-Cookie（acw_tc）。所以接口返回 103、401/403 或
    非 JSON 登录页时，自动调它刷新 Cookie 后重试；另外定时主动刷新一次，
    刷新结果通过回调写回数据库，重启后仍然有效。
    """

    HISTORY_PATH = (
        "/main/api/v1/guardian/"
        "guardianGetMessageVxDetails"
    )

    SEND_MESSAGE_PATH = (
        "/main/leave/msg/"
        "guardian-sent-message"
    )
    HOME_URL = "https://shujuxiaoyuan.com/parent/"
    LOGIN_BY_DING_PATH = "/main/ding/V4LoginByDingUserId"
    COOKIE_NAME = "acw_tc"

    def __init__(self, account: dict | None = None, on_credentials_change=None):
        account = dict(account or {})
        self.account_id = account.get("id") or "default"
        self.account_name = account.get("name") or self.account_id
        self.base_url = config.CHAT_BASE_URL
        self.unit_guid = account.get("unit_guid", config.UNIT_GUID)
        self.guardian_id = account.get("guardian_id", config.GUARDIAN_ID)
        self.student_id = account.get("student_id", config.STUDENT_ID)
        self.student_guid = account.get("student_guid", config.STUDENT_GUID)
        self.login_guid = account.get("login_guid", config.LOGIN_GUID)
        self.ding_corp_id = account.get("ding_corp_id", config.DING_CORP_ID)
        self.on_credentials_change = on_credentials_change
        self.last_auto_refresh = False
        self.last_cookie_refresh = 0.0

        self.session = requests.Session()

        # User-Agent 尽量模拟你抓包时使用的客户端环境。
        self.session.headers.update({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": "https://shujuxiaoyuan.com",
            "X-Requested-With": "com.alibaba.android.rimet",
        })

        authorization = account.get("authorization", config.CHAT_AUTHORIZATION)
        if authorization:
            self.session.headers["authorization"] = authorization

        self._apply_cookie(account.get("cookie", config.CHAT_COOKIE))

        # 记录已持久化的凭据，Cookie 有变化时才回写数据库。
        self._last_cookie = self.current_cookie()
        self._last_authorization = self.session.headers.get("authorization", "")

    # ---------- Cookie / 凭据 ----------

    def _apply_cookie(self, raw: str):
        """把 .env 或数据库里的 Cookie 灌进 Session。

        历史配置有两种写法：完整的 `acw_tc=xxx`，或者只写了 acw_tc 的值
        （`.env` 里的 CHAT_COOKIE 就是裸值），两种都要认得。

        必须带上和服务器一致的 domain（zhixiaoshenghuo.com）和 path=/：
        不带 domain 的 Cookie 不会覆盖服务端 Set-Cookie 下发的新 acw_tc，
        旧的过期 Cookie 会一直留在 CookieJar 里。
        """
        raw = (raw or "").strip()
        if not raw:
            return
        host = urlparse(self.base_url).hostname or "zhixiaoshenghuo.com"
        self.session.cookies.clear()
        if "=" in raw:
            parsed = SimpleCookie()
            parsed.load(raw)
            for name, morsel in parsed.items():
                self.session.cookies.set(name, morsel.value, domain=host, path="/")
        else:
            self.session.cookies.set(self.COOKIE_NAME, raw, domain=host, path="/")

    def current_cookie(self) -> str:
        return "; ".join(
            f"{cookie.name}={cookie.value}" for cookie in self.session.cookies
        )

    def _sync_credentials(self):
        """Session 里的 Cookie / authorization 变化后回调保存。"""
        cookie = self.current_cookie()
        authorization = self.session.headers.get("authorization", "")
        if cookie == self._last_cookie and authorization == self._last_authorization:
            return
        cookie_changed = cookie != self._last_cookie
        self._last_cookie = cookie
        self._last_authorization = authorization
        if not self.on_credentials_change:
            return
        try:
            self.on_credentials_change(
                cookie=cookie if cookie_changed else "",
                authorization=authorization,
            )
        except Exception as exc:  # 持久化失败不能影响正常聊天
            logger.exception("[%s] 保存账号凭据失败：%s", self.account_name, exc)

    # ---------- 登录状态刷新 ----------

    def refresh_login(self) -> bool:
        """用现有 authorization 调登录接口，换回新的 Cookie(acw_tc)。

        登录接口：POST /main/ding/V4LoginByDingUserId
        请求体只需要固定的 dingUserId + corpId，请求头带 authorization。
        响应头 Set-Cookie 会下发新的 acw_tc，请求结果里的 token 则可能
        是续期后的 authorization，一并更新并持久化。
        """
        self.last_cookie_refresh = time.time()
        ok = False
        # 先清掉旧 Cookie 再调登录接口：抓包里的登录请求本身不带 Cookie，
        # 带旧 acw_tc 时服务端认为没过期可能就不下发新的；清掉后服务端必定
        # Set-Cookie 下发一个新的 acw_tc，再由 Session 收集并回写数据库。
        self.session.cookies.clear()
        if self.ding_corp_id and self.guardian_id:
            try:
                response = self.session.post(
                    self.base_url + self.LOGIN_BY_DING_PATH,
                    params={"unitGuid": self.unit_guid},
                    json={
                        "messageContent": {
                            "dingUserId": self.guardian_id,
                            "corpId": self.ding_corp_id,
                        }
                    },
                    headers={"Referer": self.HOME_URL},
                    timeout=15,
                )
                response.raise_for_status()
                result = response.json()
                if result.get("messageCode") == 200:
                    token = (result.get("messageContent") or {}).get("token")
                    if token:
                        self.session.headers["authorization"] = token
                    ok = True
                    logger.info(
                        "[%s] 登录接口刷新成功，Cookie=%s",
                        self.account_name,
                        ",".join(sorted(c.name for c in self.session.cookies)),
                    )
                else:
                    logger.warning(
                        "[%s] 登录接口刷新返回 messageCode=%s",
                        self.account_name,
                        result.get("messageCode"),
                    )
            except Exception as exc:
                logger.warning("[%s] 登录接口刷新失败：%s", self.account_name, exc)
        else:
            logger.warning(
                "[%s] 缺少 dingUserId/corpId，无法调登录接口刷新 Cookie",
                self.account_name,
            )

        if not ok:
            # 兜底：打开一次主页，服务器同样会 Set-Cookie 下发新的 acw_tc。
            try:
                response = self.session.get(
                    self.HOME_URL,
                    headers={"Referer": self.HOME_URL},
                    timeout=15,
                    allow_redirects=True,
                )
                response.raise_for_status()
                ok = True
                logger.info(
                    "[%s] 主页刷新完成，HTTP=%s，Cookie=%s",
                    self.account_name,
                    response.status_code,
                    ",".join(sorted(c.name for c in self.session.cookies)),
                )
            except Exception as exc:
                logger.warning("[%s] 主页刷新也失败了：%s", self.account_name, exc)

        self._sync_credentials()
        return ok

    def refresh_homepage(self) -> bool:
        """老方法名，保留兼容；实际走登录接口刷新。"""
        return self.refresh_login()

    def refresh_cookie_if_needed(self, force: bool = False) -> bool:
        """定时主动刷新 Cookie，避免长时间没请求时 acw_tc 过期。"""
        interval = float(getattr(config, "COOKIE_REFRESH_INTERVAL", 1500))
        if not force and time.time() - self.last_cookie_refresh < interval:
            return False
        return self.refresh_login()

    # ---------- 业务接口 ----------

    def get_history(
        self,
        page_num: int = 1,
        page_size: int = 20,
    ) -> list[dict]:
        """获取聊天历史记录。"""

        self.last_auto_refresh = False
        url = self.base_url + self.HISTORY_PATH

        payload = {
            "messageContent": {
                "pageNum": page_num,
                "pageSize": page_size,
                "searchInfo": {
                    "guardianId": self.guardian_id,
                    "studentId": self.student_id,
                    "studentGuid": self.student_guid,
                    "unitGuid": self.unit_guid,
                    "loginGuid": self.login_guid,
                    "leavingMessageType": 0,
                },
            }
        }

        result = self._history_request(url, payload)

        if result.get("messageCode") != 200:
            raise RuntimeError(
                "聊天平台返回错误: "
                + str(result)
            )

        content = result.get(
            "messageContent",
            {},
        )

        return content.get("data", [])

    def _history_request(self, url: str, payload: dict) -> dict:
        return self._request_with_retry(url, payload, "历史")

    def send_message(
        self,
        content: str,
    ) -> dict:
        """向聊天平台发送一条消息。"""

        content = safe_text(content)

        url = self.base_url + self.SEND_MESSAGE_PATH

        payload = {
            "messageContent": {
                "guardianId": self.guardian_id,
                "studentId": self.student_id,
                "studentGuid": self.student_guid,
                "unitGuid": self.unit_guid,
                "loginGuid": self.login_guid,
                "leavingMessageType": 0,
                "messageContent": content,
            }
        }

        return self._send_request(url, payload)

    def _send_request(self, url: str, payload: dict) -> dict:
        return self._request_with_retry(url, payload, "发送")

    @staticmethod
    def _needs_cookie_refresh(exc: Exception) -> bool:
        if isinstance(exc, requests.HTTPError):
            status = getattr(exc.response, "status_code", 0)
            return status in {401, 403}
        # 返回的不是 JSON（例如 Cookie 过期被跳到登录页 HTML）也刷新重试
        return isinstance(exc, ValueError)

    def _request_with_retry(self, url: str, payload: dict, name: str) -> dict:
        """对网络错误和 5xx 进行有限重试；登录失效时刷新 Cookie 后重试。"""
        attempts = max(1, config.REQUEST_RETRIES)
        refreshed = False

        for attempt in range(1, attempts + 1):
            try:
                response = self.session.post(
                    url,
                    params={"unitGuid": self.unit_guid},
                    json=payload,
                    timeout=15,
                )
                response.raise_for_status()
                result = response.json()

                if result.get("messageCode") == 103 and not refreshed:
                    refreshed = True
                    self.last_auto_refresh = True
                    logger.warning(
                        "[%s] %s接口返回 103，调登录接口刷新 Cookie 后重试",
                        self.account_name,
                        name,
                    )
                    self.refresh_login()
                    continue

                if result.get("messageCode") == 103:
                    raise RuntimeError(f"{name}接口连续返回 103")
                # 正常响应也会下发新的 acw_tc，及时写回数据库。
                self._sync_credentials()
                return result
            except (requests.RequestException, ValueError) as exc:
                if self._needs_cookie_refresh(exc) and not refreshed:
                    refreshed = True
                    self.last_auto_refresh = True
                    logger.warning(
                        "[%s] %s接口登录状态失效（%s），调登录接口刷新 Cookie 后重试",
                        self.account_name,
                        name,
                        exc,
                    )
                    self.refresh_login()
                    continue
                if attempt >= attempts:
                    raise
                delay = config.REQUEST_RETRY_BACKOFF * (2 ** (attempt - 1))
                logger.warning(
                    "[%s] %s请求失败（第 %s/%s 次）：%s；%.1f 秒后重试",
                    self.account_name,
                    name, attempt, attempts, exc, delay,
                )
                time.sleep(delay)

        raise RuntimeError(f"{name}请求失败")