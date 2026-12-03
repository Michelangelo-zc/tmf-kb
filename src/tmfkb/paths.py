"""目录约定：项目根在哪、数据放哪、要建哪些子目录。

这里只解决一个问题：不管从哪个目录执行 `tmfkb`，都能找到同一套路径。
规则（按优先级）：

1. 环境变量 TMFKB_ROOT   —— 显式指定，最高优先级
2. 从当前工作目录往上找，第一个含 pyproject.toml 的目录
3. 都找不到 → 报错，让人明确知道在哪跑

找到根之后，配置目录默认是 <root>/config，数据目录由 config/app.yaml 的
paths.data_dir 决定（可被 TMFKB_DATA_DIR 覆盖），相对路径一律以 root 为基准。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .errors import TmfkbError

# 判断“这是项目根”的标志文件
ROOT_MARKER = "pyproject.toml"


def find_project_root(start: Path | None = None) -> Path:
    """定位项目根目录。"""
    env_root = os.environ.get("TMFKB_ROOT")
    if env_root:
        root = Path(env_root).expanduser().resolve()
        if not (root / ROOT_MARKER).is_file():
            raise TmfkbError(
                f"TMFKB_ROOT={root} 下没有 {ROOT_MARKER}，"
                "请指向项目根目录（包含 pyproject.toml 的那一层）"
            )
        return root

    current = (start or Path.cwd()).expanduser().resolve()
    for candidate in (current, *current.parents):
        if (candidate / ROOT_MARKER).is_file():
            return candidate

    raise TmfkbError(
        f"从 {current} 往上没找到 {ROOT_MARKER}。"
        "请在项目根目录下执行，或设置环境变量 TMFKB_ROOT 指向项目根。"
    )


def resolve_config_dir(root: Path, cli_value: str | None = None) -> Path:
    """配置目录：命令行 > 环境变量 > <root>/config。"""
    if cli_value:
        return Path(cli_value).expanduser().resolve()
    env_value = os.environ.get("TMFKB_CONFIG_DIR")
    if env_value:
        return Path(env_value).expanduser().resolve()
    return root / "config"


def resolve_project_path(root: Path, value: str) -> Path:
    """把配置里的相对路径按项目根展开；绝对路径原样返回。"""
    path = Path(value).expanduser()
    return path if path.is_absolute() else (root / path)


@dataclass(frozen=True)
class Paths:
    """项目用到的全部路径。一次性算清，后面各模块只读这个对象。"""

    root: Path
    config_dir: Path
    data_dir: Path
    raw_dir: Path
    kb_dir: Path
    kb_index_dir: Path
    records_dir: Path
    reviews_dir: Path
    state_dir: Path
    log_dir: Path
    #: 附件原件（二进制，不进 git）。解析后的 md 在 kb_dir/附件/ 下。
    attachments_dir: Path
    db_path: Path

    @classmethod
    def build(
        cls,
        *,
        root: Path,
        config_dir: Path,
        data_dir: Path,
        db_path: Path,
        kb_dir: Path,
    ) -> "Paths":
        # raw 存原始页面，kb 存交付的 Markdown（这个目录要提交到 git），
        # logs 存运行日志。子目录名在这里写死，不让配置去配 ——
        # 目录结构是约定，不是选项。
        return cls(
            root=root,
            config_dir=config_dir,
            data_dir=data_dir,
            raw_dir=data_dir / "raw",
            kb_dir=kb_dir,
            kb_index_dir=kb_dir / "索引",
            records_dir=data_dir / "records",
            reviews_dir=data_dir / "reviews",
            state_dir=data_dir / "state",
            log_dir=data_dir / "logs",
            attachments_dir=data_dir / "attachments",
            db_path=db_path,
        )

    def required_dirs(self) -> dict[str, Path]:
        """需要存在的目录，key 用于报错时指明是哪一类。"""
        return {
            "data": self.data_dir,
            "raw": self.raw_dir,
            "kb": self.kb_dir,
            "kb_index": self.kb_index_dir,
            "records": self.records_dir,
            "reviews": self.reviews_dir,
            "state": self.state_dir,
            "logs": self.log_dir,
            "attachments": self.attachments_dir,
            "db_parent": self.db_path.parent,
        }

    def ensure(self) -> list[Path]:
        """创建缺失的目录，返回本次实际新建的路径列表（幂等）。"""
        created: list[Path] = []
        for path in self.required_dirs().values():
            if not path.exists():
                path.mkdir(parents=True, exist_ok=True)
                created.append(path)
        return created
