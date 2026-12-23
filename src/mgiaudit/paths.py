"""安装无关的目录定位。

包内模块一律通过这里获取目录，禁止散落 ``Path(__file__).parent`` 推算：

* editable 安装（uv 默认）：包位于 ``<仓库根>/src/mgiaudit``，
  仓库根即用户配置（config.yaml / rules.py）与生成物（data/ output/ .keys/）所在；
* 常规安装（pip/uv pip install）：仓库根不存在，依赖仓库文件的功能
  （selftest、test 子命令、bundled config）会得到不存在的路径并显式报错。
"""

from __future__ import annotations

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent


def find_repo_root() -> Path:
    """向上寻找包含 pyproject.toml 的目录（最多 5 层）；找不到回退包目录的父级。"""
    candidates = [PACKAGE_DIR, *PACKAGE_DIR.parents]
    for candidate in candidates[:6]:
        if (candidate / "pyproject.toml").exists():
            return candidate
    return PACKAGE_DIR.parent


REPO_ROOT = find_repo_root()
