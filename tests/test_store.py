"""存储层测试：原始页面路径、记录合并的幂等性。"""

from __future__ import annotations

import json

import pytest

from tmfkb.errors import TmfkbError
from tmfkb.store import RawStore, RecordStore, doc_id_from_url


# ── RawStore ────────────────────────────────────────────────


def test_path_for_detail_uses_date_directories(tmp_path):
    store = RawStore(tmp_path)
    path = store.path_for(
        "safe", "https://www.safe.gov.cn/safe/2026/0929/27935.html"
    )
    assert path == tmp_path / "safe" / "2026" / "0929" / "27935.html"


def test_path_for_unknown_shape_falls_back_to_hash(tmp_path):
    store = RawStore(tmp_path)
    path = store.path_for("safe", "https://www.safe.gov.cn/safe/zcfg/index.html")
    assert path.relative_to(tmp_path).parts[:3] == ("safe", "0000", "0000")
    assert len(path.stem) == 16


def test_path_for_list_is_separate(tmp_path):
    store = RawStore(tmp_path)
    path = store.path_for_list(
        "safe", "https://www.safe.gov.cn/safe/zcfg/index_3.html"
    )
    assert path == tmp_path / "safe" / "lists" / "index_3.html"


def test_path_for_fgk_content_page_uses_issue_date(tmp_path):
    """总局的 URL 只有栏目 id，年月得靠成文日期补。"""
    store = RawStore(tmp_path)
    path = store.path_for(
        "fgk",
        "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5252024/content.html",
        issue_date="2026-08-27",
        suffix=".json",
    )
    assert path == tmp_path / "fgk" / "2026" / "0827" / "c5252024.json"


def test_path_for_suffix_defaults_to_html(tmp_path):
    store = RawStore(tmp_path)
    path = store.path_for("safe", "https://www.safe.gov.cn/safe/2026/0929/27935.html")
    assert path.suffix == ".html"


def test_list_cache_paths_differ_by_query(tmp_path):
    """总局/上海的分页靠 query 参数，缓存文件名必须区分，否则每页互相覆盖。"""
    store = RawStore(tmp_path)
    first = store.path_for_list("fgk", "https://x.com/search/s?pageNum=1")
    second = store.path_for_list("fgk", "https://x.com/search/s?pageNum=2")
    assert first != second


def test_save_and_load_roundtrip(tmp_path):
    store = RawStore(tmp_path)
    url = "https://www.safe.gov.cn/safe/2026/0929/27935.html"
    store.save("safe", url, "<html>内容</html>")
    assert store.load("safe", url) == "<html>内容</html>"


def test_load_missing_returns_none(tmp_path):
    store = RawStore(tmp_path)
    assert store.load("safe", "https://x.com/a/2026/0101/1.html") is None


def test_save_is_atomic_no_tmp_left(tmp_path):
    store = RawStore(tmp_path)
    url = "https://www.safe.gov.cn/safe/2026/0929/27935.html"
    path = store.save("safe", url, "<html>x</html>")
    assert path.is_file()
    assert not list(path.parent.glob("*.tmp"))


def test_doc_id_from_generic_page_name():
    """总局详情页全叫 content.html，必须往前退一段取栏目 id。"""
    url = "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5252024/content.html"
    assert doc_id_from_url(url) == "c5252024"


def test_doc_id_from_url():
    assert doc_id_from_url("https://www.safe.gov.cn/safe/2026/0929/27935.html") == "27935"
    # 数字 id 直接用
    assert doc_id_from_url("https://x.com/a/481996.html") == "481996"
    # 太短的 stem 用哈希兜底，避免不同目录下的同名文件撞车
    assert len(doc_id_from_url("https://x.com/a/b.html")) == 16


# ── RecordStore ─────────────────────────────────────────────


def record(key: str, **overrides) -> dict:
    base = {
        "doc_key": key,
        "doc_id": key.split("/")[-1],
        "title": "标题",
        "body_chars": 10,
        "fetched_at": "2026-11-21T12:00:00+08:00",
    }
    base.update(overrides)
    return base


def test_upsert_adds_records(tmp_path):
    store = RecordStore(tmp_path / "safe.jsonl")
    added, updated = store.upsert([record("safe/1"), record("safe/2")])
    assert (added, updated) == (2, 0)
    assert store.count() == 2


def test_upsert_is_idempotent(tmp_path):
    """同样的输入跑两次，新增和更新都应该是 0。"""
    store = RecordStore(tmp_path / "safe.jsonl")
    data = [record("safe/1"), record("safe/2")]
    store.upsert(data)
    added, updated = store.upsert(data)
    assert (added, updated) == (0, 0)
    assert store.count() == 2


def test_upsert_ignores_fetched_at_changes(tmp_path):
    """只有抓取时间变了，不算内容更新。"""
    store = RecordStore(tmp_path / "safe.jsonl")
    store.upsert([record("safe/1")])
    added, updated = store.upsert(
        [record("safe/1", fetched_at="2026-11-22T09:00:00+08:00")]
    )
    assert (added, updated) == (0, 0)


def test_upsert_detects_real_change(tmp_path):
    store = RecordStore(tmp_path / "safe.jsonl")
    store.upsert([record("safe/1")])
    added, updated = store.upsert([record("safe/1", body_chars=99)])
    assert (added, updated) == (0, 1)
    assert store.load()["safe/1"]["body_chars"] == 99


def test_records_are_sorted_for_stable_diff(tmp_path):
    store = RecordStore(tmp_path / "safe.jsonl")
    store.upsert([record("safe/3"), record("safe/1"), record("safe/2")])
    keys = [json.loads(line)["doc_key"] for line in store.path.read_text(encoding="utf-8").splitlines()]
    assert keys == ["safe/1", "safe/2", "safe/3"]


def test_corrupt_jsonl_reports_line_number(tmp_path):
    path = tmp_path / "safe.jsonl"
    path.write_text('{"doc_key": "safe/1"}\n这不是 JSON\n', encoding="utf-8")
    store = RecordStore(path)
    with pytest.raises(TmfkbError, match="第 2 行"):
        store.load()


def test_missing_doc_key_reports(tmp_path):
    path = tmp_path / "safe.jsonl"
    path.write_text('{"title": "没有 key"}\n', encoding="utf-8")
    with pytest.raises(TmfkbError, match="doc_key"):
        RecordStore(path).load()


def test_record_with_unicode_line_separators_survives_roundtrip(tmp_path):
    """U+2029/U+2028 在 JSON 字符串里合法，但会被 str.splitlines() 当换行。

    公文正文里这两种字符很常见（Word 的「段落分隔符」粘贴出来就是 U+2029），
    一旦用 splitlines() 读，一条记录会被劈成两行，整批渲染直接失败。
    真实数据里已经踩到：fgk 有 3 条正文含 U+2029。
    """
    store = RecordStore(tmp_path / "fgk.jsonl")
    body = "第一段\u2029第二段\u2028第三段\u0085第四段"
    store.upsert([{"doc_key": "fgk/c1", "doc_id": "c1", "body": body}])

    loaded = store.load()

    assert loaded["fgk/c1"]["body"] == body
    # 文件里必须仍然只有两行：一条记录 + 末尾换行
    assert len(store.path.read_text(encoding="utf-8").split("\n")) == 2
