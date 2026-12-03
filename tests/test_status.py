"""效力状态推导：官方优先，推定必须留依据和时间。"""

from __future__ import annotations

from tmfkb.status import (
    BASIS_ASSUMED,
    BASIS_OFFICIAL,
    BASIS_REPEALED,
    BASIS_TITLE,
    STATUS_NOT_YET,
    STATUS_PARTIAL,
    STATUS_REPEALED,
    STATUS_VALID,
    IncomingRef,
    derive,
    normalize_official,
)

TODAY = "2026-12-02"


def test_normalize_official_variants():
    assert normalize_official("全文有效") == STATUS_VALID
    assert normalize_official("全文废止") == STATUS_REPEALED
    assert normalize_official("全文废止失效") == STATUS_REPEALED
    assert normalize_official("部分失效") == STATUS_PARTIAL
    assert normalize_official("尚未生效") == STATUS_NOT_YET
    assert normalize_official("已修改") == "已修改"
    assert normalize_official("") is None
    assert normalize_official("见公告") is None


def test_official_status_wins():
    out = derive(official="全文废止", effective_date="2000-01-01", incoming=[], today=TODAY)
    assert out["status"] == STATUS_REPEALED
    assert out["status_basis"] == BASIS_OFFICIAL
    assert out["status_as_of"] == TODAY


def test_repeal_relation_marks_expired_with_date():
    incoming = [
        IncomingRef(
            from_key="fgk/x",
            from_title="关于废止某办法的决定",
            kind="repeals",
            date="2026-01-01",
            evidence="全文废止。",
        )
    ]
    out = derive(official=None, effective_date="2010-01-01", incoming=incoming, today=TODAY)
    assert out["status"] == STATUS_REPEALED
    assert out["status_basis"] == BASIS_REPEALED
    assert out["expire_date"] == "2026-01-01"
    assert out["repealed_by"] == "fgk/x"
    assert out["changes"][0]["event"] == "废止"


def test_future_effective_date_is_not_yet():
    out = derive(official=None, effective_date="2027-01-01", incoming=[], today=TODAY)
    assert out["status"] == STATUS_NOT_YET


def test_no_evidence_defaults_to_valid_but_records_basis():
    out = derive(official=None, effective_date="2010-01-01", incoming=[], today=TODAY)
    assert out["status"] == STATUS_VALID
    assert out["status_basis"] == BASIS_ASSUMED
    assert out["status_as_of"] == TODAY


def test_title_marker_marks_repealed():
    out = derive(
        official=None,
        effective_date="1996-06-28",
        incoming=[],
        today=TODAY,
        title="（已废止）外商投资企业外汇登记管理暂行办法",
    )
    assert out["status"] == STATUS_REPEALED
    assert out["status_basis"] == BASIS_TITLE


def test_title_mentioning_repeal_is_not_a_marker():
    """「关于废止《X》的决定」是在废止别人，不能把本文标成已废止。"""
    out = derive(
        official=None,
        effective_date="2020-01-01",
        incoming=[],
        today=TODAY,
        title="国家税务总局关于废止《某办法》的决定",
    )
    assert out["status"] != STATUS_REPEALED


def test_amend_relation_appears_in_changes_but_not_expire():
    incoming = [
        IncomingRef(
            from_key="fgk/y",
            from_title="关于修改某办法的决定",
            kind="amends",
            date="2025-05-01",
            evidence="将第五条修改为……",
        )
    ]
    out = derive(official=None, effective_date="2010-01-01", incoming=incoming, today=TODAY)
    assert out["status"] == STATUS_VALID
    assert out["amended_by"] == ["fgk/y"]
    assert out["changes"][0]["event"] == "修改"
    assert out["expire_date"] is None


def test_partial_repeal_relation_marks_partial():
    incoming = [
        IncomingRef(
            from_key="fgk/x",
            from_title="关于公布废止目录的公告",
            kind="repeals_partial",
            date="2026-01-01",
            evidence="《关于公布废止目录的公告》附件第 3 行：第三条",
        )
    ]
    out = derive(official=None, effective_date="2010-01-01", incoming=incoming, today=TODAY)
    assert out["status"] == STATUS_PARTIAL
    assert out["status_basis"] == BASIS_REPEALED
    assert out["partial_repealed_by"] == ["fgk/x"]
    assert out["changes"][0]["event"] == "部分废止"
    # 部分废止不是全文失效，不能写失效日期
    assert out["expire_date"] is None


def test_official_status_beats_catalog_partial():
    incoming = [
        IncomingRef(
            from_key="fgk/x",
            from_title="关于公布废止目录的公告",
            kind="repeals_partial",
            date="2026-01-01",
            evidence="第三条",
        )
    ]
    out = derive(official="全文有效", effective_date="2010-01-01", incoming=incoming, today=TODAY)
    assert out["status"] == STATUS_VALID
    assert out["status_basis"] == BASIS_OFFICIAL
