"""质量分与分析流程测试。

质量分公式：0.4×完整度 + 0.3×正则命中 + 0.2×列表一致性 + 0.1×正文长度。
低于 0.7 进复核队列 —— 这里验证「低于阈值的确实被挑出来」。
"""

from __future__ import annotations

import io
import json

import pytest

from tmfkb.analyze import QUALITY_THRESHOLD, analyze_all, evaluate_quality
from tmfkb.extract.fields import ExtractedFields


def fields(**overrides) -> ExtractedFields:
    base = ExtractedFields(
        keywords=["资金"],
        summary="摘要",
        doc_type="公告",
        effective_date="2026-12-01",
        basis=[],
        changes=[],
        citations=["增值税法"],
    )
    for key, value in overrides.items():
        setattr(base, key, value)
    return base


def record(**overrides) -> dict:
    base = {
        "doc_key": "safe/1",
        "title": "关于增值税有关事项的公告",
        "list_title": "关于增值税有关事项的公告",
        "doc_no": "财税〔2026〕25号",
        "doc_no_norm": "财税(2026)25号",
        "issue_date": "2026-08-27",
        "orgs": ["财政部"],
    }
    base.update(overrides)
    return base


# ── 质量分 ──────────────────────────────────────────────────


def test_perfect_record_scores_high():
    quality = evaluate_quality(record(), fields(), 3000)
    assert quality.score > 0.9
    assert quality.reasons == ()


def test_missing_fields_reduce_score_and_explain():
    quality = evaluate_quality(record(doc_no_norm=None, orgs=[]), fields(basis=[]), 100)
    assert quality.completeness < 1.0
    assert "缺少文号" in quality.reasons
    assert "缺少发文单位" in quality.reasons


def test_short_body_flagged():
    quality = evaluate_quality(record(), fields(), 50)
    assert any("正文过短" in reason for reason in quality.reasons)


def test_title_mismatch_flagged():
    quality = evaluate_quality(
        record(list_title="完全不同的标题"), fields(), 3000
    )
    assert "列表标题与详情标题不一致" in quality.reasons


def test_title_contains_is_partial_credit():
    quality = evaluate_quality(
        record(list_title="关于增值税有关事项的公告（修订）"), fields(), 3000
    )
    assert quality.list_consistency == pytest.approx(0.7)


def test_score_is_weighted_sum():
    quality = evaluate_quality(record(), fields(), 3000)
    expected = (
        0.4 * quality.completeness
        + 0.3 * quality.regex_hit
        + 0.2 * quality.list_consistency
        + 0.1 * quality.length_score
    )
    assert quality.score == pytest.approx(expected)


def test_to_dict_shape():
    payload = evaluate_quality(record(), fields(), 3000).to_dict()
    assert set(payload) == {"score", "parts", "reasons"}
    assert set(payload["parts"]) == {
        "completeness",
        "regex_hit",
        "list_consistency",
        "length_score",
    }


# ── 端到端 ──────────────────────────────────────────────────


def test_analyze_enriches_records(crawled_project):
    config = crawled_project
    stats = analyze_all(config, sources=["safe"], out=io.StringIO())

    assert stats.analyzed == 2
    assert stats.failed == 0
    assert 0 < stats.average_score <= 1

    from tmfkb.store import RecordStore

    records = RecordStore(config.paths.records_dir / "safe.jsonl").load()
    enriched = records["safe/27781"]
    assert enriched["doc_type"] == "通知"  # 标题结尾是「通知」
    assert enriched["keywords"]
    assert enriched["summary"]
    assert enriched["quality"]["score"] > 0
    assert "relations" in enriched


def test_analyze_writes_review_queue_for_low_quality(crawled_project):
    """字段残缺的文档必须被挑出来，且队列里的分数都低于阈值。"""
    from tmfkb.store import RecordStore

    config = crawled_project
    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    records = store.load()

    # 人为制造一条残缺记录：没有文号、没有日期、正文极短
    broken = dict(records["safe/27935"])
    broken.update({"doc_no": None, "doc_no_norm": None, "issue_date": None, "orgs": []})
    records["safe/27935"] = broken
    store.upsert(list(records.values()))

    analyze_all(config, sources=["safe"], out=io.StringIO())

    queue = config.paths.reviews_dir / "queue.jsonl"
    assert queue.is_file()
    rows = [json.loads(line) for line in queue.read_text(encoding="utf-8").splitlines()]

    keys = {row["doc_key"] for row in rows}
    assert "safe/27935" in keys
    row = next(item for item in rows if item["doc_key"] == "safe/27935")
    assert row["score"] < QUALITY_THRESHOLD
    assert "缺少文号" in row["reasons"]


def test_analyze_is_idempotent(crawled_project):
    config = crawled_project
    analyze_all(config, sources=["safe"], out=io.StringIO())

    from tmfkb.store import RecordStore

    store = RecordStore(config.paths.records_dir / "safe.jsonl")
    before = store.path.read_text(encoding="utf-8")

    analyze_all(config, sources=["safe"], out=io.StringIO())
    after = store.path.read_text(encoding="utf-8")

    # analyzed_at 会变，其余字段应稳定
    assert len(before.splitlines()) == len(after.splitlines())


def test_analyze_without_records_explains(make_project):
    from tmfkb.config import load_app_config
    from tmfkb.errors import TmfkbError

    config = load_app_config(root=make_project())
    with pytest.raises(TmfkbError, match="crawl"):
        analyze_all(config, out=io.StringIO())


# ── 复核队列 ────────────────────────────────────────────────


def test_collect_reviews_spans_all_sources(make_project):
    """只分析一个源时，别的源的复核行不能被冲掉。

    真实踩过的坑：先 analyze 全部（fgk 447 行在队列里），再
    `analyze --source safe`，队列就只剩 safe 的 37 行 —— 447 条待办无声消失。
    """
    import json as _json

    from tmfkb.analyze import collect_reviews
    from tmfkb.config import load_app_config

    root = make_project()
    config = load_app_config(root=root)
    rows = {
        "safe": {"doc_key": "safe/1", "source": "safe", "title": "A", "review": True,
                 "quality": {"score": 0.5, "reasons": ["缺少文号"]}},
        "sh_was": {"doc_key": "sh_was/t1", "source": "sh_was", "title": "B", "review": True,
                   "quality": {"score": 0.6, "reasons": ["正文过短"]}},
        "fgk": {"doc_key": "fgk/c1", "source": "fgk", "title": "C", "review": False,
                "quality": {"score": 1.0, "reasons": []}},
    }
    config.paths.records_dir.mkdir(parents=True, exist_ok=True)
    for key, row in rows.items():
        (config.paths.records_dir / f"{key}.jsonl").write_text(
            _json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    collected = collect_reviews(config)

    assert {row["doc_key"] for row in collected} == {"safe/1", "sh_was/t1"}  # review=False 不进队列
    assert all(row["reasons"] for row in collected)
