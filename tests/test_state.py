"""增量状态测试：水位线、失败计数、变更事件。"""

from __future__ import annotations

import json

from tmfkb.state import MISSING_THRESHOLD, SourceState, StateStore


def test_new_state_is_empty(tmp_path):
    store = StateStore(tmp_path, "safe")
    state = store.load()
    assert state.source_key == "safe"
    assert state.watermark is None
    assert state.docs == {}


def test_save_and_reload(tmp_path):
    store = StateStore(tmp_path, "safe")
    state = store.load()
    state.watermark = "2026-09-01"
    state.mark_seen("safe/1", issue_date="2026-09-01")
    store.save(state)

    reloaded = StateStore(tmp_path, "safe").load()
    assert reloaded.watermark == "2026-09-01"
    assert reloaded.docs["safe/1"]["missing"] == 0


def test_missing_count_accumulates(tmp_path):
    state = SourceState(source_key="safe")
    assert state.mark_missing("safe/1") == 1
    assert state.mark_missing("safe/1") == 2
    assert state.missing_count("safe/1") == 2


def test_seen_resets_missing():
    state = SourceState(source_key="safe")
    state.mark_missing("safe/1")
    state.mark_seen("safe/1")
    assert state.missing_count("safe/1") == 0


def test_gone_flag():
    state = SourceState(source_key="safe")
    assert not state.is_gone("safe/1")
    state.mark_gone("safe/1")
    assert state.is_gone("safe/1")


def test_missing_threshold_is_three():
    """一次 404 就标失效会误伤——政府站点偶发失败很常见。"""
    assert MISSING_THRESHOLD == 3


def test_events_append(tmp_path):
    store = StateStore(tmp_path, "safe")
    store.record_event({"type": "updated", "doc_key": "safe/1"})
    store.record_event({"type": "gone", "doc_key": "safe/2"})

    events = store.load_events()
    assert [event["type"] for event in events] == ["updated", "gone"]
    assert all("at" in event and event["source"] == "safe" for event in events)


def test_events_survive_reload(tmp_path):
    StateStore(tmp_path, "safe").record_event({"type": "updated", "doc_key": "safe/1"})
    events = StateStore(tmp_path, "safe").load_events(limit=1)
    assert len(events) == 1


def test_corrupt_state_file_reports(tmp_path):
    import pytest

    from tmfkb.errors import TmfkbError

    path = tmp_path / "safe.json"
    path.write_text("{不是 json", encoding="utf-8")
    with pytest.raises(TmfkbError, match="状态文件损坏"):
        StateStore(tmp_path, "safe").load()
