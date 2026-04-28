"""
Generic Interactive Skill Runner

用 ClaudeSDKClient 实现多轮对话式 skill 运行：
- skill 名称通过参数传入（默认 conversation-style）
- 支持多轮对话、Think 过程、工具调用
- skill 在写完后问用户要不要调整，用户确认才结束
- 支持指定模型参数

Usage:
    uv run src/run_conversation_skill.py                                    # 默认 conversation-style
    uv run src/run_conversation_skill.py --skill skill-name               # 指定 skill
    uv run src/run_conversation_skill.py --skill skill-name --model model  # 指定 skill 和模型
    uv run src/run_conversation_skill.py --project agent-skill-demo           # 从生成的项目目录加载

Requires: Python 3.12+
"""

import argparse
import asyncio
import os
import select
import sys
import termios
import threading
import tty

from dotenv import load_dotenv

from claude_agent_sdk import (
    ClaudeSDKClient,
    ResultMessage,
    SystemMessage,
)

from config import build_agent_options
from display import print_msg, input_with_prefill
from security import init_audit_logging


async def main(skill_name: str, model: str | None = None, project_name: str | None = None, resume: str | None = None):
    try:
        runner_cwd = build_agent_options(project_name=project_name).cwd
    except ValueError as e:
        print(f"错误: {e}")
        print("请先运行: uv run src/generate_projects.py")
        return
    print(f"📂 使用目录: {runner_cwd}")

    mcp_token = os.environ.get("YSINSIGHT_KNOWLEDGE_QA_TOKEN", "")
    if not mcp_token:
        print("警告: 未设置 YSINSIGHT_KNOWLEDGE_QA_TOKEN，知识库查询将无法使用")

    options = build_agent_options(project_name=project_name, model=model, resume=resume)

    print("=" * 50)
    print(f"  Skill Runner — {skill_name}")
    print("=" * 50)
    print("说你想做什么，我会用 skill 帮你完成。")
    print("按 Ctrl+C 退出 | AI 输出中按 ESC 中断并修改消息。\n")

    session_id = None

    def print_session_id():
        if session_id:
            project_arg = f" --project {project_name}" if project_name else ""
            print(f"\n📌 Session ID: {session_id}")
            print(f"恢复会话: uv run src/run_conversation_skill.py{project_arg} --resume {session_id}")

    async with ClaudeSDKClient(options=options) as client:
        if resume:
            print(f"🔄 恢复会话: {resume}\n")
        else:
            print(f"📝 你想做什么？（{skill_name} skill）")
            topic = input("> ").strip()
            if not topic:
                return

            print("\n🤖 AI：\n")

            skill_loaded = False
            await client.query(f"Use the {skill_name} skill to: {topic}")
            async for msg in client.receive_response():
                if isinstance(msg, SystemMessage) and msg.subtype == "init":
                    failed = [
                        s.get("name", "?")
                        for s in (msg.data or {}).get("mcp_servers", [])
                        if s.get("status") != "connected"
                    ]
                    if failed:
                        print(f"⚠️  MCP 连接失败: {failed}，知识库查询将不可用")
                    continue
                loaded = print_msg(msg)
                skill_loaded = skill_loaded or loaded
                if isinstance(msg, ResultMessage) and session_id is None:
                    session_id = msg.session_id

            if skill_loaded:
                print(f"\n✅ {skill_name} skill 已触发！")

        # Subsequent turns
        next_feedback: str | None = None

        while True:
            skill_done_this_round = False

            def mark_done():
                nonlocal skill_done_this_round
                skill_done_this_round = True

            try:
                print()
                if next_feedback is not None:
                    feedback = (await input_with_prefill("📝 你：", next_feedback)).strip()
                    next_feedback = None
                else:
                    feedback = input("📝 你：").strip()
                if not feedback:
                    continue

                print("\n🤖 AI：\n")
                await client.query(feedback)

                # Stream response while watching for ESC interrupt
                interrupted = False
                fd = sys.stdin.fileno()
                old_settings = termios.tcgetattr(fd)
                escape_event = asyncio.Event()
                stop_thread = threading.Event()
                loop = asyncio.get_event_loop()

                def esc_watcher():
                    try:
                        tty.setraw(fd)
                        while not stop_thread.is_set():
                            r, _, _ = select.select([fd], [], [], 0.05)
                            if r:
                                ch = os.read(fd, 1)
                                if ch == b"\x1b":
                                    loop.call_soon_threadsafe(escape_event.set)
                                    break
                    except Exception:
                        pass
                    finally:
                        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

                watcher = threading.Thread(target=esc_watcher, daemon=True)
                watcher.start()

                try:
                    async for msg in client.receive_response():
                        if escape_event.is_set() and not interrupted:
                            interrupted = True
                            print("\n⏸ 中断中...")
                            await client.interrupt()
                        if not interrupted:
                            print_msg(msg, skill_done_callback=mark_done)
                        if isinstance(msg, ResultMessage):
                            if session_id is None:
                                session_id = msg.session_id
                            break
                finally:
                    stop_thread.set()
                    watcher.join(timeout=0.3)

                if interrupted:
                    next_feedback = feedback
                    continue

                if skill_done_this_round:
                    print()
                    confirm = input("✅ 任务已完成，确认退出？(y/n) ").strip().lower()
                    if confirm in ("y", "yes", "是", "确认", ""):
                        print("\n👋 完成！")
                        print_session_id()
                        break

            except KeyboardInterrupt:
                print("\n\n👋 退出")
                print_session_id()
                break


if __name__ == "__main__":
    load_dotenv()
    init_audit_logging()

    parser = argparse.ArgumentParser(description="Interactive skill runner")
    parser.add_argument("--skill", "-s", default="conversation-style",
                        help="Skill name to use (default: conversation-style)")
    parser.add_argument("--model", "-m", default=None,
                        help="Model to use (e.g., 'claude-sonnet-4-6', 'claude-opus-4-6')")
    parser.add_argument("--project", "-p", default="agent-skill-demo",
                        help="从 projects/ 目录加载（默认: agent-skill-demo）")
    parser.add_argument("--resume", "-r", default=None,
                        help="恢复指定 session ID 的会话")
    args = parser.parse_args()

    try:
        asyncio.run(main(args.skill, args.model, args.project, args.resume))
    except KeyboardInterrupt:
        print("\n👋 退出")
