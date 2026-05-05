"""
projects/ 目录自动生成脚本。

根据 project_meta/metadata.toml 定义，自动在 projects/ 下创建项目目录，
软链 .claude/CLAUDE.md 和 .claude/skills/* 到 skills/ 源文件。

Usage:
    uv run src/generate_projects.py                    # 生成全部
    uv run src/generate_projects.py --project agent-skill-demo  # 只生成指定项目
    uv run src/generate_projects.py --clean            # 先删除 projects/ 再重建
    uv run src/generate_projects.py --dry-run           # 只打印操作，不实际创建

Requires: Python 3.12+
"""

import argparse
import logging
import os
import shutil
import sys
from abc import ABC, abstractmethod
from pathlib import Path

import tomllib

from config import get_project_root

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Confirmator protocol (CLI/API seam extraction)
# ---------------------------------------------------------------------------

class Confirmator(ABC):
    """Abstract confirmation interface for destructive operations."""

    @abstractmethod
    def confirm(self, message: str) -> bool:
        """Return True if the user confirms the destructive action."""
        ...


class IoConfirmator(Confirmator):
    """Interactive confirmator for CLI use — reads from stdin."""

    def confirm(self, message: str) -> bool:
        reply = input(f"{message} (Y/n) ").strip().lower()
        return reply in ("y", "yes", "")


class LambdaConfirmator(Confirmator):
    """No-op confirmator for API use — always returns True."""

    def __init__(self, always_yes: bool = True):
        self._always_yes = always_yes

    def confirm(self, message: str) -> bool:
        return self._always_yes


def get_project_meta_root() -> Path:
    """返回 project_meta/ 的绝对路径。"""
    return get_project_root() / "project_meta"


def get_projects_root() -> Path:
    """返回 projects/ 的绝对路径。"""
    return get_project_root() / "projects"


def ensure_symlink(src: Path, dst: Path, dry_run: bool = False) -> bool:
    """创建软链，若已存在且正确则跳过，若存在但不正确则替换。返回是否执行了操作。"""
    dst.parent.mkdir(parents=True, exist_ok=True)

    if dst.is_symlink() and dst.resolve() == src.resolve():
        return False  # 已存在且正确，跳过

    action = "REPLACE" if dst.exists() else "LINK"
    logger.info("[SYMLINK] %s %s -> %s", action, dst, src)

    if not dry_run:
        dst.unlink(missing_ok=True)
        os.symlink(src, dst)
    return True


def generate_project(
    project_name: str,
    project_config: dict,
    project_meta: Path,
    projects_root: Path,
    project_root: Path,
    dry_run: bool = False,
) -> None:
    """生成单个项目目录及其软链。"""
    project_dir = projects_root / project_name
    claude_dir = project_dir / ".claude"
    skills_dir = claude_dir / "skills"

    if dry_run:
        logger.info("[DRY RUN] 项目: %s (%s)", project_name, project_config.get("name", ""))
    else:
        claude_dir.mkdir(parents=True, exist_ok=True)
        skills_dir.mkdir(parents=True, exist_ok=True)
        logger.info("[PROJECT] 项目: %s (%s)", project_name, project_config.get("name", ""))

    # 处理 CLAUDE.md
    claude_source = project_config.get("claude")
    if claude_source:
        claude_src_path = project_meta / claude_source
        claude_dst = claude_dir / "CLAUDE.md"

        extra_prompt = project_config.get("extra_prompt", "").strip()
        if extra_prompt:
            # 合并 extra_prompt 到 CLAUDE 内容文件（实体文件，不软链）
            merged_content = claude_src_path.read_text()
            if merged_content.strip():
                merged_content += "\n\n"
            merged_content += f"{extra_prompt}\n"
            merged_file = project_dir / ".claude-merged.md"
            if dry_run:
                logger.info("[MERGE] %s", merged_file)
            else:
                merged_file.write_text(merged_content)
                logger.info("[MERGE] %s", merged_file)
            ensure_symlink(merged_file, claude_dst, dry_run)
        else:
            ensure_symlink(claude_src_path, claude_dst, dry_run)

    # 处理 skills
    for skill_path in project_config.get("skills", []):
        if skill_path.startswith("skills/"):
            skill_src = project_root / skill_path
        else:
            skill_src = project_meta / skill_path
        skill_name = Path(skill_path).name
        skill_dst = skills_dir / skill_name
        ensure_symlink(skill_src, skill_dst, dry_run)


def regenerate_all(clean: bool = False, dry_run: bool = False, project: str | None = None, confirmator: Confirmator | None = None) -> None:
    """重新生成 projects/ 目录。供 CLI 和 API lifespan 共用。

    Args:
        clean: 先删除 projects/ 再重建
        dry_run: 只打印操作，不实际创建
        project: 只生成指定项目
        confirmator: Confirmation handler. IoConfirmator for CLI, LambdaConfirmator for API.
                     If None, uses IoConfirmator (interactive CLI behavior).
    """
    project_meta = get_project_meta_root()
    metadata_file = project_meta / "metadata.toml"
    projects_root = get_projects_root()

    if not metadata_file.exists():
        raise RuntimeError(f"找不到 metadata.toml: {metadata_file}")

    metadata = tomllib.loads(metadata_file.read_text(encoding="utf-8"))
    projects = metadata.get("project", {})

    if project:
        if project not in projects:
            raise RuntimeError(
                f"未知项目 '{project}'，可用项目: {', '.join(projects.keys())}"
            )
        target_projects = {project: projects[project]}
    else:
        target_projects = projects

    if clean and projects_root.exists() and not dry_run:
        if confirmator is None:
            confirmator = IoConfirmator()
        if not confirmator.confirm(f"将删除 {get_projects_root()}，确认？"):
            logger.info("已取消")
            return
        shutil.rmtree(projects_root)
        logger.info("已删除 projects/: %s", projects_root)

    if dry_run:
        logger.info("[DRY RUN] 将在以下路径生成项目: %s", projects_root)
    else:
        projects_root.mkdir(parents=True, exist_ok=True)
        logger.info("项目生成目录: %s", projects_root)

    project_root = get_projects_root().parent

    for project_name, project_config in target_projects.items():
        generate_project(
            project_name, project_config, project_meta, projects_root, project_root, dry_run=dry_run
        )

    logger.info("完成")


def main() -> None:
    parser = argparse.ArgumentParser(description="根据 metadata.toml 生成 projects/ 目录")
    parser.add_argument(
        "--project",
        help="只生成指定项目（默认生成全部）",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="先删除 projects/ 再重建",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印操作，不实际创建",
    )
    args = parser.parse_args()

    if args.clean and not args.dry_run:
        confirm = input(f"将删除 {get_projects_root()}，确认？(Y/n) ").strip().lower()
        if confirm not in ("y", "yes", ""):
            print("已取消")
            return

    try:
        regenerate_all(clean=args.clean, dry_run=args.dry_run, project=args.project)
    except RuntimeError as exc:
        print(f"错误: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
