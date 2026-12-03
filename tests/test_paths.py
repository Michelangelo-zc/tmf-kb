"""目录定位的测试：项目根怎么找、子目录怎么建。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tmfkb.errors import TmfkbError
from tmfkb.paths import Paths, find_project_root


def test_find_root_walks_up(monkeypatch, tmp_path):
    root = tmp_path / "proj"
    nested = root / "a" / "b"
    nested.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")

    monkeypatch.chdir(nested)
    assert find_project_root() == root.resolve()


def test_find_root_from_explicit_start(tmp_path):
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")

    assert find_project_root(root / "sub") == root.resolve()


def test_find_root_uses_env(monkeypatch, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    monkeypatch.setenv("TMFKB_ROOT", str(root))

    assert find_project_root() == root.resolve()


def test_find_root_rejects_bad_env(monkeypatch, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("TMFKB_ROOT", str(empty))

    with pytest.raises(TmfkbError, match="TMFKB_ROOT"):
        find_project_root()


def test_find_root_fails_without_marker(monkeypatch, tmp_path):
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    monkeypatch.chdir(lonely)
    monkeypatch.delenv("TMFKB_ROOT", raising=False)

    # 极端情况兜底：万一 tmp_path 的某个上级目录真有 pyproject.toml，就跳过
    for parent in (lonely, *lonely.parents):
        if (parent / "pyproject.toml").is_file():
            pytest.skip(f"{parent} 的上级含有 pyproject.toml，无法构造“找不到”场景")

    with pytest.raises(TmfkbError, match="没找到"):
        find_project_root()


def test_ensure_creates_all_dirs(tmp_path):
    root = tmp_path / "proj"
    paths = Paths.build(
        root=root,
        config_dir=root / "config",
        data_dir=root / "data",
        db_path=root / "data" / "state" / "kb.sqlite3",
        kb_dir=root / "knowledge-base",
    )

    created = paths.ensure()
    assert {p.name for p in created} == {
        "data",
        "raw",
        "knowledge-base",
        "索引",
        "records",
        "reviews",
        "state",
        "logs",
        "attachments",
    }
    assert paths.raw_dir.is_dir()
    assert paths.kb_dir.is_dir()
    assert paths.kb_index_dir.is_dir()
    assert paths.db_path.parent.is_dir()

    # 幂等：第二次不再新建任何东西
    assert paths.ensure() == []


def test_required_dirs_keys(tmp_path):
    """required_dirs() 的 key 是报错定位用的，改名/增删要显式反映在这里。"""
    root = tmp_path / "proj"
    paths = Paths.build(
        root=root,
        config_dir=root / "config",
        data_dir=root / "data",
        db_path=root / "data" / "state" / "kb.sqlite3",
        kb_dir=root / "knowledge-base",
    )

    dirs = paths.required_dirs()
    assert set(dirs) == {
        "data",
        "raw",
        "kb",
        "kb_index",
        "records",
        "reviews",
        "state",
        "logs",
        "attachments",
        "db_parent",
    }
    assert dirs["kb"] == paths.kb_dir
    assert dirs["kb_index"] == paths.kb_index_dir
    assert dirs["db_parent"] == paths.db_path.parent
    # v1 的 md_dir 已删除，别再留一个平行的交付目录
    assert not hasattr(paths, "md_dir")
