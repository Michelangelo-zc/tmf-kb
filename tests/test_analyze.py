"""离线分析：条文切分、引用解析、状态推导的整条链路。"""

from __future__ import annotations

import io
import json

import pytest

from tmfkb.analyze import analyze_all
from tmfkb.config import load_app_config
from tmfkb.store import RecordStore

DOC_A_TITLE = "中华人民共和国测试税法"
DOC_B_TITLE = "测试税法实施条例"

PAD = "<p>" + "为规范测试管理工作，现将有关事项明确如下，请遵照执行。" * 20 + "</p>"

DOC_A_HTML = f"""<html><body>
<div class="detail_content">
  <p>第一条 为了规范测试，制定本法。</p>
  <p>第二条 本法所称纳税人，是指依法缴纳税款的单位。</p>
  {PAD}
</div>
</body></html>"""

DOC_B_HTML = f"""<html><body>
<div class="detail_content">
  <p>第一条 根据《中华人民共和国测试税法》制定本条例。</p>
  <p>第二条 《中华人民共和国测试税法》第二条所称纳税人，包括个体工商户。</p>
  {PAD}
</div>
</body></html>"""


def _record(key: str, title: str, raw_path: str, issue_date: str) -> dict:
    return {
        "doc_key": f"safe/{key}",
        "doc_id": key,
        "source": "safe",
        "url": f"https://www.safe.gov.cn/safe/2026/0101/{key}.html",
        "title": title,
        "list_title": title,
        "doc_no": f"汇发〔2020〕{key}号",
        "doc_no_norm": f"汇发〔2020〕{key}号",
        "issue_date": issue_date,
        "orgs": ["国家外汇管理局"],
        "attachments": [],
        "raw_path": raw_path,
        "content_sha256": f"sha-{key}",
        "fetched_at": "2026-12-02T10:00:00+08:00",
        "warnings": [],
    }


@pytest.fixture
def analyzed(make_project) -> tuple:
    root = make_project()
    config = load_app_config(root=root)

    raw_dir = config.paths.raw_dir / "safe" / "2026" / "0101"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "a.html").write_text(DOC_A_HTML, encoding="utf-8")
    (raw_dir / "b.html").write_text(DOC_B_HTML, encoding="utf-8")

    records = [
        _record("a", DOC_A_TITLE, str(raw_dir / "a.html"), "2020-01-01"),
        _record("b", DOC_B_TITLE, str(raw_dir / "b.html"), "2020-06-01"),
    ]
    # 绝对路径会让记录不可移植；分析层支持相对项目根的路径
    for record in records:
        record["raw_path"] = str(
            (config.paths.root / record["raw_path"]).relative_to(config.paths.root)
        )
    RecordStore(config.paths.records_dir / "safe.jsonl").upsert(records)

    stats = analyze_all(config, sources=["safe"], out=io.StringIO())
    stored = RecordStore(config.paths.records_dir / "safe.jsonl").load()
    return config, stats, stored


def test_analyze_builds_articles_and_fields(analyzed):
    _, stats, stored = analyzed
    a = stored["safe/a"]
    assert stats.analyzed == 2
    assert a["article_count"] == 2
    assert a["level"] == "法律"  # 题名以「法」结尾，规则推定
    assert a["status"] in ("现行有效", "尚未生效")
    assert a["status_basis"]
    assert isinstance(a["tax_types"], list)
    assert a["body_chars"] > 0


def test_analyze_resolves_clause_ref_across_documents(analyzed):
    _, _, stored = analyzed
    b = stored["safe/b"]
    refs = [ref for ref in b["clause_refs"] if ref.get("resolved")]
    assert refs, "实施条例应当能引用到测试税法"
    target = refs[0]
    assert target["to_key"] == "safe/a"
    assert target["to_article"] == 2
    assert target["from_article"] == 2
    assert target["kind"] == "释义"


def test_analyze_creates_document_relations(analyzed):
    _, _, stored = analyzed
    b = stored["safe/b"]
    types = {relation["type"] for relation in b["relations"]}
    # 「根据《测试税法》制定本条例」→ implements；同一部法不再重复建 references 边
    assert "implements" in types


def test_analyze_flags_review_only_when_needed(analyzed):
    _, stats, stored = analyzed
    assert stats.average_score > 0.8
    assert stored["safe/a"]["quality"]["score"] >= 0.7
