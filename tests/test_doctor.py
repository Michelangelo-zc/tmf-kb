"""doctor 自检的测试：退出码与关键输出。

网络部分不打桩到具体站点 —— 自检要验证的就是“真实环境”，
所以这里只测不发网络的模式，以及配置错误时的降级行为。
"""

from __future__ import annotations

import io
import textwrap

from tmfkb.doctor import run_doctor


def test_doctor_ok_exit_code(make_project, monkeypatch):
    root = make_project()
    monkeypatch.chdir(root)

    out = io.StringIO()
    code = run_doctor(network=False, out=out)
    text = out.getvalue()

    assert code == 0
    assert "[OK" in text
    assert "结论：" in text
    # 新项目还没有交付物：doctor 会提示 knowledge-base 为空，但不算失败
    assert "[WARN] knowledge-base" in text
    assert "可以用" in text
    # 两个源都从配置里读出来了
    assert "fgk" in text and "safe" in text


def test_doctor_ready_when_kb_has_content(make_project, monkeypatch):
    """交付目录里已有 md 时，所有检查通过，结论是「环境就绪」。"""
    root = make_project()
    kb_dir = root / "knowledge-base"
    kb_dir.mkdir()
    (kb_dir / "README.md").write_text("# 知识库\n", encoding="utf-8")
    monkeypatch.chdir(root)

    out = io.StringIO()
    code = run_doctor(network=False, out=out)
    text = out.getvalue()

    assert code == 0
    assert "[OK  ] knowledge-base" in text
    assert "1 个 md" in text
    assert "环境就绪" in text


def test_doctor_bad_config_returns_2(make_project, monkeypatch):
    root = make_project(sources="sources:\n  - key: [\n")
    monkeypatch.chdir(root)

    out = io.StringIO()
    code = run_doctor(network=False, out=out)
    text = out.getvalue()

    assert code == 2
    assert "[FAIL]" in text
    assert "不是合法 YAML" in text


def test_doctor_network_skipped_by_default(make_project, monkeypatch):
    root = make_project()
    monkeypatch.chdir(root)

    out = io.StringIO()
    run_doctor(network=False, out=out)
    assert "[SKIP]" in out.getvalue()
    assert "--network" in out.getvalue()


def test_doctor_reports_disabled_sources(make_project, monkeypatch):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            base_url: https://www.safe.gov.cn
            list_url: https://www.safe.gov.cn/a.html
          - key: fgk
            name: B
            adapter: fgk_json
            enabled: false
            base_url: https://fgk.chinatax.gov.cn
            api_url: https://fgk.chinatax.gov.cn/search5/search/s
            params:
              siteCode: bm29000002
              indexCode: "1"
              orderBy: "5"
              column: 政策法规
        """
    )
    root = make_project(sources=sources)
    monkeypatch.chdir(root)

    out = io.StringIO()
    code = run_doctor(network=False, out=out)
    text = out.getvalue()

    assert code == 0
    assert "启用 1 个" in text
    assert "停用" in text


def test_doctor_skips_records_when_nothing_crawled(make_project, monkeypatch):
    root = make_project()
    monkeypatch.chdir(root)

    out = io.StringIO()
    code = run_doctor(network=False, out=out)

    assert code == 0
    assert "还没有抓取记录" in out.getvalue()


def test_doctor_fails_on_corrupt_record_file(make_project, monkeypatch):
    """记录文件有坏行时 doctor 必须报警：render/index 一定会在这一步崩。"""
    root = make_project()
    monkeypatch.chdir(root)
    records = root / "data" / "records"
    records.mkdir(parents=True, exist_ok=True)
    (records / "fgk.jsonl").write_text(
        '{"doc_key": "fgk/c1"}\n{"doc_key": "fgk/c2", "body": "半截\n',
        encoding="utf-8",
    )

    out = io.StringIO()
    code = run_doctor(network=False, out=out)
    text = out.getvalue()

    assert code == 1
    assert "[FAIL]" in text
    assert "记录文件读不出来" in text
