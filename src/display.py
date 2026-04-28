"""
Terminal display utilities for the Agent Skill Platform.

Handles message rendering and user input with prefill support.
"""

from prompt_toolkit import PromptSession

from claude_agent_sdk import (
    AssistantMessage,
    UserMessage,
    ResultMessage,
    ToolUseBlock,
    ToolResultBlock,
    TextBlock,
    ThinkingBlock,
)

from constants import SKILL_DONE_MARKER

_prompt_session = PromptSession()


async def input_with_prefill(prompt_text: str, prefill: str = "") -> str:
    """Async prompt with prefilled text (works around macOS libedit readline limitation)."""
    return await _prompt_session.prompt_async(prompt_text, default=prefill)


def print_msg(msg, skill_done_callback=None) -> bool:
    """Render a message to the terminal. Returns True if a Skill tool was invoked.

    Strips [SKILL_DONE] markers from output — they are internal signals only.
    Calls skill_done_callback when [SKILL_DONE] is detected.
    """
    skill_loaded = False

    if isinstance(msg, AssistantMessage):
        for block in msg.content:
            if isinstance(block, ToolUseBlock):
                if block.name == "Skill":
                    skill_loaded = True
                print(f"\n{'─' * 40}")
                print(f"  🔧 {block.name}")
                print(f"{'─' * 40}\n")
            elif isinstance(block, ThinkingBlock):
                print(f"\n{'─' * 40}")
                print(f"  💭 Think")
                print(f"{'─' * 40}")
                print(f"  {block.thinking[:500]}{'...' if len(block.thinking) > 500 else ''}")
                print(f"{'─' * 40}\n")
            elif isinstance(block, ToolResultBlock):
                content = block.content
                if isinstance(content, str):
                    snippet = content[:200].replace("\n", " ")
                    print(f"  [工具结果] {snippet}...\n")
            elif isinstance(block, TextBlock):
                text = block.text.replace(SKILL_DONE_MARKER, "").rstrip()
                if text:
                    print(text)
                if skill_done_callback and SKILL_DONE_MARKER in block.text:
                    skill_done_callback()

    elif isinstance(msg, UserMessage):
        for block in msg.content:
            if isinstance(block, TextBlock):
                print("  [Skill 内容已加载]")

    elif isinstance(msg, ResultMessage):
        result = msg.result.replace(SKILL_DONE_MARKER, "").rstrip()
        cost = f"${msg.total_cost_usd:.4f}" if msg.total_cost_usd is not None else "N/A"
        print(f"\n{'─' * 40}")
        print("✨ 结果：")
        print(f"{'─' * 40}")
        if result:
            print(result)
        print(f"{'─' * 40}")
        print(f"⏱ {msg.duration_ms:.0f}ms  💰 {cost}")
        if skill_done_callback and SKILL_DONE_MARKER in msg.result:
            skill_done_callback()

    return skill_loaded
