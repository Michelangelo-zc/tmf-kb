"""网络层测试：编码识别、限速、重试。

全部用假 session / 假时钟，不发真实请求 —— 单元测试不该依赖外网，
也不该为了验证「等 2 秒」真的睡 2 秒。
"""

from __future__ import annotations

import pytest
import requests

from tmfkb.config import HttpConfig
from tmfkb.net import FetchError, Fetcher, HostThrottle, decode_body


def make_http(**overrides) -> HttpConfig:
    base = dict(
        user_agent="tmfkb/0.1 (test)",
        timeout_connect=1.0,
        timeout_read=1.0,
        min_interval_seconds=0.0,
        max_retries=1,
        backoff_base=2.0,
        max_page_bytes=1024 * 1024,
        proxy=None,
    )
    base.update(overrides)
    return HttpConfig(**base)


class FakeClock:
    """假时钟：sleep 直接推进时间，不真的等待。"""

    def __init__(self) -> None:
        self.now_value = 0.0

    def now(self) -> float:
        return self.now_value

    def sleep(self, seconds: float) -> None:
        self.now_value += seconds


class FakeResponse:
    def __init__(
        self,
        status: int = 200,
        body: bytes = b"<html>ok</html>",
        headers: dict | None = None,
        url: str = "https://example.com/a",
    ) -> None:
        self.status_code = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self.url = url
        self._body = body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def iter_content(self, size: int):
        for start in range(0, len(self._body), size):
            yield self._body[start : start + size]


class FakeSession:
    """按顺序返回预设结果；遇到异常对象就抛出。"""

    def __init__(self, results: list) -> None:
        self.results = list(results)
        self.calls: list[str] = []
        self.posted: list[dict] = []

    def _next(self, url: str):
        self.calls.append(url)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def get(self, url: str, **kwargs):
        return self._next(url)

    def post(self, url: str, data=None, **kwargs):
        self.posted.append(data or {})
        return self._next(url)


# ── 编码识别 ────────────────────────────────────────────────


def test_decode_utf8_from_content_type():
    raw = "<p>增值税</p>".encode("utf-8")
    assert "增值税" in decode_body(raw, "text/html; charset=utf-8")


def test_decode_gb18030_from_meta():
    """中文政府站点常见 gb2312，声明在 <meta> 里而不是响应头。"""
    raw = '<meta charset="gb2312"><p>增值税</p>'.encode("gb18030")
    assert "增值税" in decode_body(raw, "text/html")


def test_decode_falls_back_to_utf8():
    raw = "<p>增值税</p>".encode("utf-8")
    assert "增值税" in decode_body(raw, "")


def test_decode_never_raises_on_garbage():
    raw = bytes(range(256))
    assert decode_body(raw, "text/html") is not None


# ── 限速 ────────────────────────────────────────────────────


def test_throttle_first_request_does_not_wait():
    clock = FakeClock()
    throttle = HostThrottle(2.0, clock=clock.now, sleep=clock.sleep)
    assert throttle.wait("https://a.com/1") == 0.0


def test_throttle_waits_between_same_host_requests():
    clock = FakeClock()
    throttle = HostThrottle(2.0, clock=clock.now, sleep=clock.sleep)
    throttle.wait("https://a.com/1")
    assert throttle.wait("https://a.com/2") == pytest.approx(2.0)


def test_throttle_does_not_wait_across_hosts():
    clock = FakeClock()
    throttle = HostThrottle(2.0, clock=clock.now, sleep=clock.sleep)
    throttle.wait("https://a.com/1")
    assert throttle.wait("https://b.com/1") == 0.0


# ── 重试与失败 ──────────────────────────────────────────────


def test_retries_after_timeout():
    session = FakeSession([requests.Timeout("慢"), FakeResponse()])
    fetcher = Fetcher(
        make_http(max_retries=1),
        session=session,
        throttle=HostThrottle(0.0),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    fetched = fetcher.get("https://example.com/a")
    assert fetched.attempts == 2
    assert fetched.status == 200
    assert len(session.calls) == 2


def test_404_fails_immediately_without_retry():
    session = FakeSession([FakeResponse(status=404)])
    fetcher = Fetcher(
        make_http(max_retries=3),
        session=session,
        throttle=HostThrottle(0.0),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    with pytest.raises(FetchError, match="404") as exc_info:
        fetcher.get("https://example.com/a")
    assert exc_info.value.status == 404  # 适配器靠它区分「末页」和「写错地址」
    assert len(session.calls) == 1


def test_raises_after_retries_exhausted():
    session = FakeSession([requests.Timeout("1"), requests.Timeout("2")])
    fetcher = Fetcher(
        make_http(max_retries=1),
        session=session,
        throttle=HostThrottle(0.0),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    with pytest.raises(FetchError, match="重试"):
        fetcher.get("https://example.com/a")


def test_oversized_page_is_rejected():
    session = FakeSession([FakeResponse(body=b"x" * 5000)])
    fetcher = Fetcher(
        make_http(max_page_bytes=1000),
        session=session,
        throttle=HostThrottle(0.0),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    with pytest.raises(FetchError, match="体积上限"):
        fetcher.get("https://example.com/a")


def test_post_sends_form_data_and_decodes():
    session = FakeSession([FakeResponse(body="<RECS></RECS>".encode("utf-8"))])
    fetcher = Fetcher(
        make_http(),
        session=session,
        throttle=HostThrottle(0.0),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    fetched = fetcher.post("https://example.com/search", data={"page": "2"})

    assert fetched.status == 200
    assert session.posted[-1] == {"page": "2"}
    assert "<RECS>" in fetched.text
    assert session.calls == ["https://example.com/search"]


def test_fetched_carries_fingerprint():
    session = FakeSession([FakeResponse(body=b"<html>abc</html>")])
    fetcher = Fetcher(
        make_http(),
        session=session,
        throttle=HostThrottle(0.0),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    fetched = fetcher.get("https://example.com/a")
    assert len(fetched.sha256) == 64
    assert fetched.bytes == len(b"<html>abc</html>")
    assert fetched.text == "<html>abc</html>"


class _Cookies:
    def __init__(self) -> None:
        self.items: list[tuple[str, str, str | None]] = []

    def set(self, name: str, value: str, domain: str | None = None) -> None:
        self.items.append((name, value, domain))


class _ChallengeSession(FakeSession):
    def __init__(self, results: list) -> None:
        super().__init__(results)
        self.cookies = _Cookies()


def test_cookie_challenge_is_solved_once():
    challenge = (
        '<script>window.open("/files/a.docx", "_self");'
        'window.document.cookie="C3VK=123456; path=/; max-age=300;"</script>'
    ).encode("utf-8")
    session = _ChallengeSession([FakeResponse(body=b"PK\x03\x04real-file")])
    fetcher = Fetcher(
        make_http(),
        session=session,
        throttle=HostThrottle(0.0),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    solved = fetcher._solve_cookie_challenge(
        challenge,
        url="https://fgk.chinatax.gov.cn/a/files/a.docx",
        referer="https://fgk.chinatax.gov.cn/a/content.html",
        max_bytes=1024,
    )
    assert solved == b"PK\x03\x04real-file"
    assert session.cookies.items[0][:2] == ("C3VK", "123456")


def test_cookie_challenge_ignores_other_hosts():
    challenge = b'<script>window.open("/x","_self");window.document.cookie="a=1"</script>'
    session = _ChallengeSession([])
    fetcher = Fetcher(make_http(), session=session, throttle=HostThrottle(0.0))
    assert (
        fetcher._solve_cookie_challenge(
            challenge, url="https://example.com/a", referer=None, max_bytes=1024
        )
        == challenge
    )
