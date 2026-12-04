"""网络层：会话、限速、重试、体积上限、编码识别。

第 1 步只有探活，第 2 步长成了完整的抓取客户端。四个职责：

  build_session  统一 UA / 语言头
  HostThrottle   同域名请求间隔，保证不超过 0.5 QPS
  decode_body    中文站编码混乱（utf-8 / gb2312 / gb18030 混用），按优先级试
  Fetcher.get    一次抓取的全部细节：重试、体积上限、跳转、指纹

刻意不做的事：不绕过 WAF、不假装浏览器、不并发轰站。并发留给以后，
前提是每个域名各自限速。
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urljoin, urlparse

import requests

from .config import HttpConfig
from .errors import TmfkbError

# 探测时最多读这么多字节用于判断内容类型，绝不把整页读进内存。
_PROBE_PEEK_BYTES = 4096

# 分块读取的块大小
_CHUNK = 64 * 1024

_WAF_MARKERS = (
    "您的访问请求可能对网站造成安全威胁",
    "安全威胁",
    "访问请求可能",
    "Access Denied",
    "Request Rejected",
)

# 站内常见的 charset 别名，统一到 Python 认得的名字
_ENCODING_ALIASES = {
    "gb2312": "gb18030",  # gb2312 是 gb18030 子集，用超集解码不会报错
    "gbk": "gb18030",
    "gb_2312-80": "gb18030",
    "utf8": "utf-8",
}

_META_CHARSET = re.compile(rb"""charset\s*=\s*["']?\s*([\w-]+)""", re.I)

# 税务总局的附件下载有一步 Cookie 校验：先返回一段 JS，设置 C3VK 再跳回原地址。
# 这不是验证码，也不是登录，只是站点自己的防直连机制；浏览器会自动完成。
# 我们按同样的方式带着它给的 Cookie 再请求一次，不伪造浏览器指纹、不绕验证码。
_CHALLENGE_URL = re.compile(r'window\.open\("([^"]+)"')
_CHALLENGE_COOKIE = re.compile(r'cookie="([^"]+)"')
_CHALLENGE_HOSTS = (".chinatax.gov.cn",)


class FetchError(TmfkbError):
    """抓取失败且不该继续（404、页面过大、重试耗尽）。

    `status` 只在「服务器明确给了 HTTP 状态码」时才有值。适配器靠它区分
    「末页 404」和「首页 404」：前者是翻到底了，后者是配置写错了。
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class _Retryable(Exception):
    """临时性失败，值得再试一次。"""


@dataclass(frozen=True)
class ProbeResult:
    """一次探活的结果。失败也是一种结果，不抛异常。"""

    url: str
    ok: bool
    status: int | None
    elapsed_ms: int
    final_url: str | None = None
    error: str | None = None
    looks_like_waf: bool = False

    @property
    def host(self) -> str:
        return urlparse(self.final_url or self.url).hostname or ""


@dataclass(frozen=True)
class Fetched:
    """一次成功抓取的全部产出。"""

    url: str
    final_url: str
    status: int
    content_type: str
    raw: bytes
    text: str
    elapsed_ms: int
    attempts: int
    sha256: str

    @property
    def bytes(self) -> int:
        return len(self.raw)


@dataclass(frozen=True)
class FetchedBytes:
    """二进制下载结果（附件用）。不解码成文本——PDF/Word 解码只会得到乱码。"""

    url: str
    final_url: str
    status: int
    content_type: str
    raw: bytes
    elapsed_ms: int
    attempts: int
    sha256: str

    @property
    def size(self) -> int:
        return len(self.raw)


def build_session(http: HttpConfig) -> requests.Session:
    """造一个带统一头部的 Session。"""
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": http.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    )
    # 配置里写了 proxy 就用它；没写则保持 requests 默认行为——
    # 读 HTTPS_PROXY / HTTP_PROXY 环境变量，公司网络通常靠这个。
    if http.proxy:
        session.proxies.update({"http": http.proxy, "https": http.proxy})
    return session


class HostThrottle:
    """同域名最小请求间隔。

    时间源和 sleep 都可注入，测试里就能用假时钟验证「第二次请求等了多久」，
    而不必真的睡 2 秒。
    """

    def __init__(
        self,
        min_interval: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: dict[str, float] = {}

    def wait(self, url: str) -> float:
        """必要时阻塞，返回实际等待的秒数。"""
        host = (urlparse(url).hostname or "").lower()
        now = self._clock()
        last = self._last.get(host)
        slept = 0.0
        if last is not None:
            remaining = self._interval - (now - last)
            if remaining > 0:
                self._sleep(remaining)
                slept = remaining
        self._last[host] = self._clock()
        return slept


def decode_body(raw: bytes, content_type: str = "") -> str:
    """把响应体解码成文本。

    顺序：Content-Type 里的 charset → 页面内 <meta charset> → utf-8 → gb18030。
    中文政府站点三种编码都见过，硬写 utf-8 会得到一屏乱码。
    """
    for encoding in _candidate_encodings(raw, content_type):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _candidate_encodings(raw: bytes, content_type: str) -> list[str]:
    found: list[str] = []

    lowered = (content_type or "").lower()
    if "charset=" in lowered:
        found.append(lowered.split("charset=", 1)[1].split(";")[0].strip())

    match = _META_CHARSET.search(raw[:_PROBE_PEEK_BYTES])
    if match:
        found.append(match.group(1).decode("ascii", errors="ignore"))

    found.extend(["utf-8", "gb18030"])

    result: list[str] = []
    for name in found:
        name = name.strip().strip("\"'").lower()
        name = _ENCODING_ALIASES.get(name, name)
        if name and name not in result:
            result.append(name)
    return result


class Fetcher:
    """按配置抓页面：限速、重试、体积上限，一次都不越界。"""

    def __init__(
        self,
        http: HttpConfig,
        *,
        session: requests.Session | None = None,
        throttle: HostThrottle | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http = http
        self.session = session or build_session(http)
        self.throttle = throttle or HostThrottle(
            http.min_interval_seconds, clock=clock, sleep=sleep
        )
        self._sleep = sleep

    def get(self, url: str, *, referer: str | None = None) -> Fetched:
        return self._with_retry("GET", url, referer=referer, data=None)

    def post(
        self, url: str, *, data: dict[str, str] | None = None, referer: str | None = None
    ) -> Fetched:
        """POST 表单。上海税局的 WAS 接口就是这么取列表的。"""
        return self._with_retry("POST", url, referer=referer, data=data)

    def get_binary(
        self,
        url: str,
        *,
        referer: str | None = None,
        max_bytes: int = 50 * 1024 * 1024,
    ) -> FetchedBytes:
        """下载二进制（附件）。体积上限单独给，页面那套 8 MiB 不够 PDF 用。"""
        last_error: Exception | None = None
        attempts = 0
        for attempt in range(self.http.max_retries + 1):
            attempts = attempt + 1
            if attempt > 0:
                self._sleep(self.http.backoff_base**attempt)
            self.throttle.wait(url)
            try:
                return self._once_binary(
                    url, referer=referer, max_bytes=max_bytes, attempts=attempts
                )
            except _Retryable as exc:
                last_error = exc
        raise FetchError(f"重试 {self.http.max_retries} 次仍失败：{url} — {last_error}")

    def _once_binary(
        self,
        url: str,
        *,
        referer: str | None,
        max_bytes: int,
        attempts: int,
    ) -> FetchedBytes:
        started = time.monotonic()
        headers = {"Referer": referer} if referer else {}
        timeout = (self.http.timeout_connect, self.http.timeout_read)
        try:
            context = self.session.get(
                url,
                timeout=timeout,
                stream=True,
                allow_redirects=True,
                headers=headers,
            )
            with context as response:
                status = response.status_code
                content_type = response.headers.get("Content-Type", "")
                final_url = response.url
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise FetchError(
                        f"附件体积 {int(declared)} 字节超过上限 {max_bytes}：{url}"
                    )
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_content(_CHUNK):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise FetchError(
                            f"附件体积超过上限 {max_bytes} 字节：{url}"
                        )
                    chunks.append(chunk)
                raw = b"".join(chunks)
        except requests.Timeout as exc:
            raise _Retryable(f"超时：{exc}") from exc
        except requests.RequestException as exc:
            raise _Retryable(f"{type(exc).__name__}: {exc}") from exc

        raw = self._solve_cookie_challenge(
            raw, url=final_url, referer=referer, max_bytes=max_bytes
        )
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if status == 429:
            raise _Retryable("HTTP 429，被限速了")
        if status >= 500:
            raise _Retryable(f"HTTP {status}")
        if status >= 400:
            raise FetchError(f"HTTP {status}：{url}", status=status)

        return FetchedBytes(
            url=url,
            final_url=final_url,
            status=status,
            content_type=content_type,
            raw=raw,
            elapsed_ms=elapsed_ms,
            attempts=attempts,
            sha256=hashlib.sha256(raw).hexdigest(),
        )

    def _with_retry(
        self,
        method: str,
        url: str,
        *,
        referer: str | None,
        data: dict[str, str] | None,
    ) -> Fetched:
        last_error: Exception | None = None
        attempts = 0
        for attempt in range(self.http.max_retries + 1):
            attempts = attempt + 1
            if attempt > 0:
                # 指数退避：2、4、8 秒……
                self._sleep(self.http.backoff_base**attempt)
            self.throttle.wait(url)
            try:
                return self._once(
                    method, url, referer=referer, data=data, attempts=attempts
                )
            except _Retryable as exc:
                last_error = exc
        raise FetchError(f"重试 {self.http.max_retries} 次仍失败：{url} — {last_error}")

    def _once(
        self,
        method: str,
        url: str,
        *,
        referer: str | None,
        data: dict[str, str] | None,
        attempts: int,
    ) -> Fetched:
        started = time.monotonic()
        headers = {"Referer": referer} if referer else {}
        timeout = (self.http.timeout_connect, self.http.timeout_read)
        try:
            if method == "POST":
                context = self.session.post(
                    url,
                    data=data or {},
                    timeout=timeout,
                    stream=True,
                    allow_redirects=True,
                    headers=headers,
                )
            else:
                context = self.session.get(
                    url,
                    timeout=timeout,
                    stream=True,
                    allow_redirects=True,
                    headers=headers,
                )
            with context as response:
                status = response.status_code
                content_type = response.headers.get("Content-Type", "")
                final_url = response.url
                raw = self._read_capped(response, url)
        except requests.Timeout as exc:
            raise _Retryable(f"超时：{exc}") from exc
        except requests.RequestException as exc:
            raise _Retryable(f"{type(exc).__name__}: {exc}") from exc

        raw = self._solve_cookie_challenge(
            raw, url=final_url, referer=referer, max_bytes=self.http.max_page_bytes
        )
        elapsed_ms = int((time.monotonic() - started) * 1000)

        if status == 429:
            raise _Retryable("HTTP 429，被限速了")
        if status >= 500:
            raise _Retryable(f"HTTP {status}")
        if status >= 400:
            # 4xx 重试也没用，直接判失败，省得白等
            raise FetchError(f"HTTP {status}：{url}", status=status)

        text = decode_body(raw, content_type)
        return Fetched(
            url=url,
            final_url=final_url,
            status=status,
            content_type=content_type,
            raw=raw,
            text=text,
            elapsed_ms=elapsed_ms,
            attempts=attempts,
            sha256=hashlib.sha256(raw).hexdigest(),
        )

    def _solve_cookie_challenge(
        self, raw: bytes, *, url: str, referer: str | None, max_bytes: int
    ) -> bytes:
        """识别并完成「设置 Cookie 后跳转」的附件下载校验，单次、有限。"""
        host = (urlparse(url).hostname or "").lower()
        if not any(host.endswith(suffix) for suffix in _CHALLENGE_HOSTS):
            return raw
        if b"window.open" not in raw or b"cookie=" not in raw:
            return raw
        try:
            text = raw.decode("utf-8", errors="ignore")
            target = _CHALLENGE_URL.search(text)
            cookie = _CHALLENGE_COOKIE.search(text)
            if not target or not cookie:
                return raw
            pair = cookie.group(1).split(";")[0]
            name, _, value = pair.partition("=")
            if not name or not value:
                return raw
            self.session.cookies.set(name.strip(), value.strip(), domain=host)
            target_url = urljoin(url, target.group(1))
            self.throttle.wait(target_url)
            with self.session.get(
                target_url,
                timeout=(self.http.timeout_connect, self.http.timeout_read),
                stream=True,
                allow_redirects=True,
                headers={"Referer": referer or url},
            ) as response:
                if response.status_code >= 400:
                    return raw
                return self._read_capped(response, target_url, limit=max_bytes)
        except Exception:  # noqa: BLE001 —— 校验失败就保留原响应，交给上层记警告
            return raw

    def _read_capped(
        self, response: requests.Response, url: str, *, limit: int | None = None
    ) -> bytes:
        """分块读，超过上限立刻停。避免一个坏页面把内存吃光。"""
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(_CHUNK):
            if not chunk:
                continue
            total += len(chunk)
            cap = limit if limit is not None else self.http.max_page_bytes
            if total > cap:
                raise FetchError(f"页面超过体积上限 {cap} 字节：{url}")
            chunks.append(chunk)
        return b"".join(chunks)


def probe(url: str, session: requests.Session, http: HttpConfig) -> ProbeResult:
    """对 url 发一次 GET，只读开头几 KB 就断开。供 doctor 使用。"""
    started = time.monotonic()
    try:
        with session.get(
            url,
            timeout=(http.timeout_connect, http.timeout_read),
            stream=True,
            allow_redirects=True,
        ) as response:
            status = response.status_code
            final_url = response.url
            try:
                peek = response.raw.read(_PROBE_PEEK_BYTES) or b""
            except Exception:  # noqa: BLE001 —— 读超时不影响“能连上”这个结论
                peek = b""
    except requests.RequestException as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return ProbeResult(
            url=url,
            ok=False,
            status=None,
            elapsed_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {exc}",
        )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return ProbeResult(
        url=url,
        ok=True,
        status=status,
        elapsed_ms=elapsed_ms,
        final_url=final_url,
        looks_like_waf=_looks_like_waf(peek),
    )


def _looks_like_waf(payload: bytes) -> bool:
    if not payload:
        return False
    text = payload.decode("utf-8", errors="ignore")
    if not text:
        text = payload.decode("latin-1", errors="ignore")
    return any(marker in text for marker in _WAF_MARKERS)
