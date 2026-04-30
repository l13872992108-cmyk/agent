"""
projects/ 目录自动生成脚本。

根据 skills_lib/metadata.toml 定义，自动在 projects/ 下创建项目目录，
软链 .claude/CLAUDE.md 和 .claude/skills/* 到 skills_lib/ 源文件。

Usage:
    uv run src/generate_projects.py                    # 生成全部
    uv run src/generate_projects.py --project agent-skill-demo  # 只生成指定项目
    uv run src/generate_projects.py --clean            # 先删除 projects/ 再重建
    uv run src/generate_projects.py --dry-run           # 只打印操作，不实际创建

Requires: Python 3.12+
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

import tomllib


def get_skills_lib_root() -> Path:
    """返回 skills_lib/ 的绝对路径（脚本所在目录的父目录/skills_lib）。"""
    return Path(__file__).parent.parent.resolve() / "skills_lib"


def get_projects_root() -> Path:
    """返回 projects/ 的绝对路径（脚本所在目录的父目录/projects）。"""
    return Path(__file__).parent.parent.resolve() / "projects"


def ensure_symlink(src: Path, dst: Path, dry_run: bool = False) -> None:
    """创建软链，若已存在且正确则跳过，若存在但不正确则替换。"""
    dst.parent.mkdir(parents=True, exist_ok=True)

    if dst.is_symlink() and dst.resolve() == src.resolve():
        return  # 已存在且正确，跳过

    if not dry_run:
        dst.unlink(missing_ok=True)
        os.symlink(src, dst)

    action = "REPLACE" if dst.exists() else "LINK"
    print(f"  [{action}] {dst} -> {src}")


def generate_project(
    project_name: str,
    project_config: dict,
    skills_lib: Path,
    projects_root: Path,
    project_root: Path,
    dry_run: bool = False,
) -> None:
    """生成单个项目目录及其软链。"""
    project_dir = projects_root / project_name
    claude_dir = project_dir / ".claude"
    skills_dir = claude_dir / "skills"

    if dry_run:
        print(f"\n[DRY RUN] 项目: {project_name} ({project_config.get('name', '')})")
    else:
        claude_dir.mkdir(parents=True, exist_ok=True)
        skills_dir.mkdir(parents=True, exist_ok=True)
        print(f"\n📁 项目: {project_name} ({project_config.get('name', '')})")

    # 处理 CLAUDE.md
    claude_source = project_config.get("claude")
    if claude_source:
        claude_src_path = skills_lib / claude_source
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
                print(f"  [MERGE] {merged_file}")
            else:
                merged_file.write_text(merged_content)
                print(f"  [MERGE] {merged_file}")
            ensure_symlink(merged_file, claude_dst, dry_run)
        else:
            ensure_symlink(claude_src_path, claude_dst, dry_run)

    # 处理 skills
    # external/<name> 路径指向项目根目录的 external/，其余路径指向 skills_lib/
    for skill_path in project_config.get("skills", []):
        if skill_path.startswith("external/"):
            skill_src = project_root / skill_path
        else:
            skill_src = skills_lib / skill_path
        skill_name = Path(skill_path).name
        skill_dst = skills_dir / skill_name
        ensure_symlink(skill_src, skill_dst, dry_run)


def regenerate_all(clean: bool = False, dry_run: bool = False, project: str | None = None, interactive: bool = True) -> None:
    """重新生成 projects/ 目录。供 CLI 和 API lifespan 共用。

    Args:
        clean: 先删除 projects/ 再重建
        dry_run: 只打印操作，不实际创建
        project: 只生成指定项目
        interactive: 是否在 clean 时要求用户确认（API 应传 False）
    """
    skills_lib = get_skills_lib_root()
    metadata_file = skills_lib / "metadata.toml"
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
        shutil.rmtree(projects_root)
        print(f"已删除 projects/: {projects_root}")

    if dry_run:
        print(f"[DRY RUN] 将在以下路径生成项目: {projects_root}")
    else:
        projects_root.mkdir(parents=True, exist_ok=True)
        print(f"项目生成目录: {projects_root}")

    project_root = get_projects_root().parent

    for project_name, project_config in target_projects.items():
        generate_project(
            project_name, project_config, skills_lib, projects_root, project_root, dry_run=dry_run
        )

    print("\n✅ 完成")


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
        regenerate_all(clean=args.clean, dry_run=args.dry_run, project=args.project, interactive=True)
    except RuntimeError as exc:
        print(f"错误: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
