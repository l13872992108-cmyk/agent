"""
projects/ 目录自动生成脚本。

根据 project_meta/metadata.toml 定义，自动在 projects/ 下创建项目目录，
软链 .claude/CLAUDE.md 和 .claude/skills/* 到 skills/ 源文件。

Requires: Python 3.12+
"""

import os
import shutil
import tomllib
from abc import ABC, abstractmethod
from pathlib import Path

from _logging import get_logger
from config import get_project_root

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Confirmator protocol
# ---------------------------------------------------------------------------


class Confirmator(ABC):
    """Abstract confirmation interface for destructive operations."""

    @abstractmethod
    def confirm(self, message: str) -> bool:
        """Return True if the user confirms the destructive action."""
        ...


class LambdaConfirmator(Confirmator):
    """No-op confirmator for API use — always returns True."""

    def __init__(self, always_yes: bool = True):
        self._always_yes = always_yes

    def confirm(self, message: str) -> bool:
        _ = message  # unused in non-interactive mode
        return self._always_yes


def get_project_meta_root() -> Path:
    """返回 project_sources/ 的绝对路径。"""
    return get_project_root() / "project_sources"


def get_projects_root() -> Path:
    """返回 projects/ 的绝对路径。"""
    return get_project_root() / "projects"


def ensure_symlink(src: Path, dst: Path, dry_run: bool = False) -> bool:
    """创建软链，若已存在且正确则跳过，若存在但不正确则替换。返回是否执行了操作。"""
    dst.parent.mkdir(parents=True, exist_ok=True)

    if dst.is_symlink() and dst.resolve() == src.resolve():
        return False  # 已存在且正确，跳过

    action = "REPLACE" if dst.exists() else "LINK"
    logger.info("[symlink] %s %s -> %s", action, dst, src)

    if not dry_run:
        dst.unlink(missing_ok=True)
        os.symlink(src, dst)
    return True


def generate_project(
    project_name: str,
    project_config: dict,
    project_meta: Path,
    projects_root: Path,
    dry_run: bool = False,
) -> None:
    """生成单个项目目录及其软链。"""
    project_dir = projects_root / project_name
    claude_dir = project_dir / ".claude"
    skills_dir = claude_dir / "skills"

    if dry_run:
        logger.info(
            "[dry-run] 项目: %s (%s)", project_name, project_config.get("name", "")
        )
    else:
        claude_dir.mkdir(parents=True, exist_ok=True)
        skills_dir.mkdir(parents=True, exist_ok=True)
        logger.info(
            "[project] 项目: %s (%s)", project_name, project_config.get("name", "")
        )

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
                logger.info("[merge] %s", merged_file)
            else:
                merged_file.write_text(merged_content)
                logger.info("[merge] %s", merged_file)
            ensure_symlink(merged_file, claude_dst, dry_run)
        else:
            ensure_symlink(claude_src_path, claude_dst, dry_run)

    # 处理 skills
    for skill_path in project_config.get("skills", []):
        # skills/ 前缀 → 相对于 project_meta/skills/（移动后）
        if skill_path.startswith("skills/"):
            skill_src = project_meta / skill_path
        else:
            skill_src = project_meta / skill_path
        skill_name = Path(skill_path).name
        skill_dst = skills_dir / skill_name
        ensure_symlink(skill_src, skill_dst, dry_run)


def regenerate_all(
    clean: bool = False,
    dry_run: bool = False,
    project: str | None = None,
    confirmator: Confirmator | None = None,
) -> None:
    """重新生成 projects/ 目录。

    Args:
        clean: 先删除 projects/ 再重建
        dry_run: 只打印操作，不实际创建
        project: 只生成指定项目
        confirmator: Confirmation handler. Must be provided; use LambdaConfirmator(True) for non-interactive use.
    """
    if confirmator is None:
        raise ValueError("confirmator is required; use LambdaConfirmator(True)")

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
        if not confirmator.confirm(f"将删除 {get_projects_root()}，确认？"):
            logger.info("[gen-cancelled] user declined the clean confirmation")
            return
        shutil.rmtree(projects_root)
        logger.info("[gen-cleaned] removed projects_root=%s", projects_root)

    if dry_run:
        logger.info("[dry-run] 将在以下路径生成项目: %s", projects_root)
    else:
        projects_root.mkdir(parents=True, exist_ok=True)
        logger.info("[gen-target] projects_root=%s", projects_root)

    for project_name, project_config in target_projects.items():
        generate_project(
            project_name, project_config, project_meta, projects_root, dry_run=dry_run
        )

    logger.info("[gen-done] generated %d project(s)", len(target_projects))
