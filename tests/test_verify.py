"""一致性核对：记录 / Markdown / 账本 / 索引四方对齐。"""

from __future__ import annotations

import io

from tmfkb.analyze import analyze_all
from tmfkb.catalog import build_catalog
from tmfkb.index import index_all
from tmfkb.render.markdown import render_all
from tmfkb.verify import run_verify


def build_pipeline(config) -> None:
    analyze_all(config, sources=["safe"], out=io.StringIO())
    render_all(config, sources=["safe"], out=io.StringIO())
    build_catalog(config, out=io.StringIO())
    index_all(config, out=io.StringIO())


def test_verify_passes_on_fresh_build(crawled_project):
    config = crawled_project
    build_pipeline(config)
    out = io.StringIO()
    code = run_verify(config, out=out)
    assert code == 0, out.getvalue()
    assert "四方一致" in out.getvalue()


def test_verify_reports_missing_markdown(crawled_project):
    config = crawled_project
    build_pipeline(config)

    records = _first_source_records(config)
    victim = next(iter(records.values()))
    (config.paths.kb_dir / victim["md_path"]).unlink()

    out = io.StringIO()
    code = run_verify(config, out=out)
    assert code == 1
    assert "Markdown 不存在" in out.getvalue()


def test_verify_reports_field_mismatch(crawled_project):
    config = crawled_project
    build_pipeline(config)

    records = _first_source_records(config)
    victim = next(iter(records.values()))
    path = config.paths.kb_dir / victim["md_path"]
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("status: ", "status: 篡改-", 1), encoding="utf-8")

    out = io.StringIO()
    code = run_verify(config, out=out)
    assert code == 1
    assert "status 不一致" in out.getvalue()


def test_verify_reports_unknown_source(crawled_project):
    config = crawled_project
    build_pipeline(config)
    assert run_verify(config, source="nope", out=io.StringIO()) == 2


def _first_source_records(config):
    from tmfkb.store import RecordStore

    path = config.paths.records_dir / "safe.jsonl"
    return RecordStore(path).load()
