"""配置加载与校验的测试。

原则：每一条“应该在启动时拦住”的规则，都要有一条用例证明它真的拦住了。
以后规则变多，这里就是回归网。
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tmfkb.config import load_app_config
from tmfkb.errors import ConfigError


def test_loads_valid_project(make_project):
    root = make_project()
    cfg = load_app_config(root=root)

    assert cfg.paths.root == root
    assert cfg.paths.config_dir == root / "config"
    assert cfg.paths.data_dir == root / "data"
    assert cfg.paths.raw_dir == root / "data" / "raw"
    assert cfg.paths.db_path == root / "data" / "tmfkb.sqlite3"

    assert cfg.http.user_agent.startswith("tmfkb/")
    assert cfg.http.min_interval_seconds == 2.0
    assert cfg.http.max_retries == 2

    assert [s.key for s in cfg.sources] == ["fgk", "safe"]
    assert len(cfg.enabled_sources()) == 2

    fgk = cfg.source("fgk")
    assert fgk.adapter == "fgk_json"
    assert fgk.params["siteCode"] == "bm29000002"
    # YAML 里 "5" 是字符串，不加引号的 5 会被转成 "5"
    assert fgk.params["orderBy"] == "5"
    assert fgk.probe_url == fgk.base_url  # 未写 probe_url 时默认取 base_url


def test_source_lookup_unknown_key(make_project):
    cfg = load_app_config(root=make_project())
    with pytest.raises(ConfigError, match="没有名为"):
        cfg.source("nope")


def test_duplicate_source_key(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            base_url: https://www.safe.gov.cn
            list_url: https://www.safe.gov.cn/a.html
          - key: safe
            name: B
            adapter: safe_html
            base_url: https://www.safe.gov.cn
            list_url: https://www.safe.gov.cn/b.html
        """
    )
    root = make_project(sources=sources)
    with pytest.raises(ConfigError, match="重复"):
        load_app_config(root=root)


def test_unknown_adapter(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_json
            base_url: https://www.safe.gov.cn
        """
    )
    with pytest.raises(ConfigError, match="白名单"):
        load_app_config(root=make_project(sources=sources))


def test_fgk_requires_search_params(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: fgk
            name: 总局
            adapter: fgk_json
            base_url: https://fgk.chinatax.gov.cn
            api_url: https://fgk.chinatax.gov.cn/search5/search/s
            params:
              siteCode: bm29000002
              column: 政策法规
              orderBy: "5"
        """
    )
    with pytest.raises(ConfigError, match="indexCode"):
        load_app_config(root=make_project(sources=sources))


def test_sh_was_requires_list_url(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: sh
            name: 上海
            adapter: sh_was
            base_url: https://shanghai.chinatax.gov.cn
        """
    )
    with pytest.raises(ConfigError, match="list_url"):
        load_app_config(root=make_project(sources=sources))


def test_http_url_rejected(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            base_url: http://www.safe.gov.cn
            list_url: http://www.safe.gov.cn/a.html
        """
    )
    with pytest.raises(ConfigError, match="https"):
        load_app_config(root=make_project(sources=sources))


def test_list_url_host_mismatch(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            base_url: https://www.safe.gov.cn
            list_url: https://example.com/safe/index.html
        """
    )
    with pytest.raises(ConfigError, match="主机名"):
        load_app_config(root=make_project(sources=sources))


def test_unknown_source_field_caught(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            base_url: https://www.safe.gov.cn
            list_urll: https://www.safe.gov.cn/a.html
        """
    )
    with pytest.raises(ConfigError, match="未知字段"):
        load_app_config(root=make_project(sources=sources))


def test_missing_required_field(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - name: A
            adapter: safe_html
            base_url: https://www.safe.gov.cn
        """
    )
    with pytest.raises(ConfigError, match=r"sources\[0\]\.key: 缺少必填项"):
        load_app_config(root=make_project(sources=sources))


def test_rate_limit_floor_enforced(make_project):
    app = textwrap.dedent(
        """\
        paths:
          data_dir: data

        http:
          user_agent: "tmfkb/0.1 (pytest)"
          timeout_connect: 5
          timeout_read: 15
          min_interval_seconds: 0.2
          max_retries: 2
          backoff_base: 2.0
          max_page_bytes: 1048576
        """
    )
    with pytest.raises(ConfigError, match="不得小于"):
        load_app_config(root=make_project(app=app))


def test_bad_yaml_syntax(make_project):
    with pytest.raises(ConfigError, match="不是合法 YAML"):
        load_app_config(root=make_project(sources="sources:\n  - key: [\n"))


def test_missing_config_file(make_project):
    with pytest.raises(ConfigError, match="缺少配置文件"):
        load_app_config(root=make_project(sources=None))


def test_data_dir_env_override(make_project, monkeypatch, tmp_path):
    root = make_project()
    override = tmp_path / "elsewhere"
    monkeypatch.setenv("TMFKB_DATA_DIR", str(override))

    cfg = load_app_config(root=root)
    assert cfg.paths.data_dir == override.resolve()
    # 库跟着数据目录走，避免“数据搬了、库还在老地方”
    assert cfg.paths.db_path == override.resolve() / "tmfkb.sqlite3"


def test_all_sources_disabled_rejected(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            enabled: false
            base_url: https://www.safe.gov.cn
            list_url: https://www.safe.gov.cn/a.html
        """
    )
    with pytest.raises(ConfigError, match="enabled: false"):
        load_app_config(root=make_project(sources=sources))


def test_error_message_has_file_and_path(make_project):
    """报错必须带“文件 + 字段路径”，否则使用者定位不到。"""
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            base_url: https://www.safe.gov.cn
            list_url: https://www.safe.gov.cn/a.html
            params:
              nested:
                deep: 1
        """
    )
    with pytest.raises(ConfigError) as excinfo:
        load_app_config(root=make_project(sources=sources))
    message = str(excinfo.value)
    assert "sources.yaml" in message
    assert "sources[0]" in message
    assert "params.nested" in message


def test_fgk_requires_api_url(make_project):
    """只给了站点根、没给接口地址，抓取器根本不知道去调哪里。"""
    sources = textwrap.dedent(
        """\
        sources:
          - key: fgk
            name: 总局
            adapter: fgk_json
            base_url: https://fgk.chinatax.gov.cn
            params:
              siteCode: bm29000002
              column: 政策法规
              orderBy: "5"
              indexCode: "1"
        """
    )
    with pytest.raises(ConfigError, match="api_url"):
        load_app_config(root=make_project(sources=sources))


def test_sh_was_requires_channelid(make_project):
    """上海的数据接口靠 channelid 定位，写错频道只会拿回一个 HTML 页面。"""
    sources = textwrap.dedent(
        """\
        sources:
          - key: sh
            name: 上海
            adapter: sh_was
            base_url: https://shanghai.chinatax.gov.cn
            list_url: https://shanghai.chinatax.gov.cn/zcfw/zcfgk/zzs/
            api_url: https://shanghai.chinatax.gov.cn/was5/web/search
        """
    )
    with pytest.raises(ConfigError, match="channelid"):
        load_app_config(root=make_project(sources=sources))


def test_api_url_host_mismatch(make_project):
    sources = textwrap.dedent(
        """\
        sources:
          - key: safe
            name: A
            adapter: safe_html
            base_url: https://www.safe.gov.cn
            list_url: https://www.safe.gov.cn/safe/zcfg/index.html
            api_url: https://evil.example.com/collect
        """
    )
    with pytest.raises(ConfigError, match="主机名"):
        load_app_config(root=make_project(sources=sources))


def test_proxy_must_be_url(make_project):
    app = textwrap.dedent(
        """\
        paths:
          data_dir: data
        http:
          user_agent: "tmfkb/0.1 (pytest)"
          timeout_connect: 5
          timeout_read: 15
          min_interval_seconds: 2.0
          max_retries: 2
          backoff_base: 2.0
          max_page_bytes: 1048576
          proxy: "proxy.tmf.corp:8080"
        """
    )
    with pytest.raises(ConfigError, match="proxy"):
        load_app_config(root=make_project(app=app))


def test_proxy_accepted_and_propagated(make_project):
    app = textwrap.dedent(
        """\
        paths:
          data_dir: data
        http:
          user_agent: "tmfkb/0.1 (pytest)"
          timeout_connect: 5
          timeout_read: 15
          min_interval_seconds: 2.0
          max_retries: 2
          backoff_base: 2.0
          max_page_bytes: 1048576
          proxy: "http://proxy.tmf.corp:8080"
        """
    )
    cfg = load_app_config(root=make_project(app=app))
    assert cfg.http.proxy == "http://proxy.tmf.corp:8080"
