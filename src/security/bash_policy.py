"""Bash command policy: parse → check executable allowlist → check write paths.

Replaces the old ``BASH_WRITE_BLOCK_PATTERNS`` regex blocklist with a structural
parser. The previous approach was bypassable by trivial syntax tweaks; this
module walks a real bash AST (via ``bashlex``) and applies:

1. **Executable allowlist** — first word of every command (including those
   inside ``$(...)`` / `` `...` `` / pipelines / && || ;) must be in
   ``BASH_EXECUTABLE_ALLOWLIST``. Anything in ``BASH_EXECUTABLE_DENYLIST``
   is rejected with a specific reason; anything outside both lists is rejected
   as 'unknown executable'.

2. **Interpreter script-arg rule** — ``node`` (the only allow-listed
   interpreter) must be invoked with a script-path arg (no ``-c``/``-m``/``-e``/
   ``-`` stdin form). ``python``/``python3`` are denied outright via the
   denylist (2026-06-22) — no skill runs model-authored Python.

3. **Write target containment** — every redirect destination (``>``, ``>>``,
   ``&>``, ``2>``) and every positional arg of write-capable utilities (``tee``,
   ``cp``/``mv`` destinations) must resolve under the workspace root.

What this layer does **not** stop — the argv[0]-only check is blind to what an
allow-listed tool does with its *following* arguments, so any allow-listed tool
that can spawn or fetch is an indirect-exec / exfil vector this layer lets
through. Empirically (verified 2026-06-22) these are still ALLOW and rely on L3
(container egress firewall + read-only rootfs) to contain:
- ``find … -exec <cmd>`` — runs an arbitrary command per match.
- ``awk``/``gawk 'BEGIN { system("…") }'`` (also ``cmd | getline``).
- ``tar --to-command=<cmd>`` / ``--use-compress-program=<cmd>``.
- ``node`` — JS can ``child_process.spawn`` / ``fetch`` (allow-listed for the
  ``pptx`` project's ``node compile.js``).

  **Why these stay allow-listed:** each has a real, in-workflow use (file ops /
  text processing / archiving / deck compile); their exec capability is
  incidental. Closing it here would mean either deleting legitimate tools or
  parsing every tool's option grammar (a fragile, bypassable surface in its own
  right). The deliberate design (see CLAUDE.md «Security» + docs/92) bounds this
  whole class at **L3**, not here.

  Contrast: ``env`` / ``xargs`` were REMOVED from the allowlist (2026-06-22)
  because they are *pure* wrapper-execers with **no** legitimate in-workflow use
  — so denying them outright is free and needs no option-parsing. The rule of
  thumb when touching the allowlist: a command whose *only* job is to run
  another command, and that no skill needs, gets denied; a useful tool whose
  exec is incidental stays and is L3-bounded. **Do not add a wrapper-execer
  (``env``/``xargs``/``timeout``/``nice``/``nohup``/``stdbuf``/``watch``/
  ``setsid``…) to the allowlist** — it reopens the denylist bypass for *every*
  denied command (``timeout python3 x`` / ``nice curl …``), which the argv[0]
  check cannot see.
- Heredoc bodies are treated as data, never re-parsed — the consumer command's
  argv[0] check is what matters.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import bashlex
import bashlex.errors

from .constants import (
    BASH_EXECUTABLE_ALLOWLIST,
    BASH_EXECUTABLE_DENYLIST,
    BASH_INTERPRETER_SCRIPT_ARG,
    BASH_MAX_COMMAND_LENGTH,
)

# ---------------------------------------------------------------------------
# Heredoc workaround for bashlex
# ---------------------------------------------------------------------------

# bashlex 0.18 has a bug parsing quoted heredoc markers (``<< 'EOF'``): it
# looks for the literal ``'EOF'`` as the closing line, but bash actually
# closes on the unquoted token ``EOF``. The quotes only suppress body
# expansion, which is irrelevant to our security check (we don't recurse into
# heredoc bodies — they're stdin data, not commands).
_HEREDOC_QUOTED_MARKER_RE = re.compile(r"(<<-?\s*)['\"](\w+)['\"]")


def _normalise_for_parser(command: str) -> str:
    """Strip quotes from heredoc markers so bashlex can find the closer.

    Bash semantics: ``<< 'EOF'`` and ``<< EOF`` close on the same ``EOF`` line.
    The quotes only disable expansion in the body. Stripping them does not
    change which command runs or what redirects exist.
    """
    return _HEREDOC_QUOTED_MARKER_RE.sub(r"\1\2", command)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PolicyViolation:
    """Why a command was denied. ``argv0`` may be None for path violations."""

    reason: str
    argv0: str | None = None
    path: str | None = None


# ---------------------------------------------------------------------------
# AST walking
# ---------------------------------------------------------------------------


def _word_value(node) -> str | None:
    """Extract the literal text of a WordNode, or None if it contains an
    unevaluable substitution (``$(...)`` etc.) we shouldn't trust."""
    if getattr(node, "kind", None) != "word":
        return None
    parts = getattr(node, "parts", None) or []
    if any(
        getattr(p, "kind", None) in ("commandsubstitution", "processsubstitution")
        for p in parts
    ):
        # The word is built from a subshell — caller treats this as untrusted.
        return None
    return getattr(node, "word", None)


def _iter_command_nodes(tree):
    """Depth-first yield every ``command``-kind node in the AST.

    Pipelines, lists (``;`` ``&&`` ``||``), and ``$(...)`` substitutions all
    embed individual command nodes which we want to evaluate uniformly.
    """
    stack = [tree]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        kind = getattr(node, "kind", None)
        if kind == "command":
            yield node
        # Walk the union of attribute names bashlex uses for children.
        for attr in (
            "parts",
            "list",
            "commands",
            "pipe",
            "left",
            "right",
            "command",
            "body",
            "output",
        ):
            child = getattr(node, attr, None)
            if child is None:
                continue
            if isinstance(child, (list, tuple)):
                stack.extend(child)
            else:
                stack.append(child)


def _extract_argv_and_redirects(
    cmd_node,
) -> tuple[list[str | None], list[tuple[str, str | None]]]:
    """Pull (argv, redirects) out of one CommandNode.

    Returns:
        argv: list of literal words; ``None`` placeholders mark args whose
              value is a subshell (we still record their position).
        redirects: list of (op, target_path) where op is ``>``, ``>>``, ``&>``,
                   ``2>``, ``<<``, etc.; target may be ``None`` for untrusted.
    """
    argv: list[str | None] = []
    redirects: list[tuple[str, str | None]] = []
    for part in getattr(cmd_node, "parts", []) or []:
        kind = getattr(part, "kind", None)
        if kind == "word":
            argv.append(_word_value(part))
        elif kind == "redirect":
            op = getattr(part, "type", "?")
            output_word = getattr(part, "output", None)
            target = _word_value(output_word) if output_word is not None else None
            redirects.append((op, target))
    return argv, redirects


# ---------------------------------------------------------------------------
# Path containment
# ---------------------------------------------------------------------------


def is_path_inside_workspace(path: str, workspace: Path) -> bool:
    """Return True iff ``path`` resolves to a location inside ``workspace``.

    Resolution rules (security-critical):
    - ``~`` expansion happens first (an attacker-supplied ``~/.ssh/id_rsa``
      shouldn't be silently treated as relative).
    - Relative paths resolve against ``workspace``.
    - ``realpath`` follows symlinks — a workspace-rooted symlink that points
      out is rejected.
    - The workspace itself is also realpath'd up front so ``/var → /private/var``
      style aliases (macOS) match correctly.
    """
    if not path:
        return False
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        expanded = os.path.join(str(workspace), expanded)
    target_real = os.path.realpath(expanded)
    workspace_real = os.path.realpath(str(workspace))
    try:
        Path(target_real).relative_to(workspace_real)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Per-command checks
# ---------------------------------------------------------------------------

# Subset of allowed executables that, when used with a write redirect or
# with their own destination arg, must have that destination inside workspace.
_REDIRECT_OPS_WRITE = frozenset({">", ">>", "&>", "2>", "1>", "&>>", "2>>"})
_FILE_PRODUCERS = frozenset({"tee", "cp", "mv", "ln", "tar", "zip", "gzip", "bzip2"})

# Commands whose first positional is a pattern, not a path. We skip workspace
# containment on argv[1] for these so ``grep '/etc' file`` doesn't false-deny
# on a literal pattern that happens to look like a path.
_PATTERN_FIRST = frozenset({"grep", "egrep", "fgrep", "awk", "gawk", "sed"})


def _check_command(cmd_node, workspace: Path) -> PolicyViolation | None:
    argv, redirects = _extract_argv_and_redirects(cmd_node)
    if not argv:
        return None  # empty command (e.g. just a redirect — bashlex shouldn't emit but defensive)

    argv0_raw = argv[0]
    if argv0_raw is None:
        return PolicyViolation(
            reason="第一个词来自子 shell 替换，无法静态校验", argv0=None
        )

    # bash allows path-prefixed invocations (`/usr/bin/cat`); reduce to basename
    # for the lookup but we already deny absolute interpreter paths via the
    # denylist (e.g. `/bin/bash`).
    argv0 = os.path.basename(argv0_raw)

    if argv0 in BASH_EXECUTABLE_DENYLIST:
        return PolicyViolation(
            reason=f"命令 {argv0} 在禁用列表（网络/代码执行/包管理/VCS 等）",
            argv0=argv0,
        )
    if argv0 not in BASH_EXECUTABLE_ALLOWLIST:
        return PolicyViolation(reason=f"命令 {argv0} 不在白名单", argv0=argv0)

    # Interpreter script-arg rule: argv[1] must be a literal path inside
    # workspace; reject -c / -m / -e / - / no-args invocations.
    if argv0 in BASH_INTERPRETER_SCRIPT_ARG:
        if len(argv) < 2:
            return PolicyViolation(
                reason=f"{argv0} 必须带脚本路径参数（禁止 REPL/stdin 模式）。"
                f"改用：{argv0} <workspace 内的脚本路径> [args...]，"
                f"例如 {argv0} .claude/skills/<skill>/scripts/<file>.js",
                argv0=argv0,
            )
        script_arg = argv[1]
        if script_arg is None:
            return PolicyViolation(
                reason=f"{argv0} 的脚本参数来自子 shell，禁止", argv0=argv0
            )
        if script_arg.startswith("-"):
            return PolicyViolation(
                reason=f"{argv0} 禁止 {script_arg} 选项（仅允许 '解释器 脚本路径' 形式）。"
                f"先把代码 Write 到 workspace 内的脚本文件，再 {argv0} 这个文件；"
                f"否则直接 {argv0} <现有脚本路径> [args...]",
                argv0=argv0,
            )
        if not is_path_inside_workspace(script_arg, workspace):
            return PolicyViolation(
                reason=f"{argv0} 脚本路径不在 workspace 内: {script_arg}。"
                f"workspace 是当前 cwd，目标脚本应当用相对路径如 ./xxx.js 或 .claude/skills/.../xxx.js",
                argv0=argv0,
                path=script_arg,
            )

    # Redirect targets — every write redirect destination must be in workspace.
    for op, target in redirects:
        if op in _REDIRECT_OPS_WRITE:
            if target is None:
                return PolicyViolation(
                    reason=f"重定向目标来自子 shell ({op})，禁止",
                    argv0=argv0,
                )
            if not is_path_inside_workspace(target, workspace):
                return PolicyViolation(
                    reason=f"重定向写入目标不在 workspace: {target}",
                    argv0=argv0,
                    path=target,
                )

    # File-producer utilities — their destination args must also be in workspace.
    if argv0 in _FILE_PRODUCERS:
        violation = _check_file_producer_paths(argv0, argv, workspace)
        if violation:
            return violation

    # Read-side containment — any positional arg that *looks like an absolute
    # or escaping path* must resolve inside workspace. Closes the gap where
    # ``cat /etc/passwd`` would otherwise be allowed (cat is on the allowlist;
    # only writes were checked previously). False positives on grep/awk/sed
    # patterns are bounded by skipping argv[1] for those.
    violation = _check_argv_escape_paths(argv0, argv, workspace)
    if violation:
        return violation

    return None


def _looks_like_escape_path(arg: str) -> bool:
    """True if the arg syntactically points outside cwd (workspace).

    We only validate args that have a clear escape syntax; bare relative paths
    like ``output/data.json`` resolve inside workspace by definition (cwd is
    the workspace) so they're skipped to keep the check cheap and false-
    positive-free on legitimate skill ops.
    """
    return (
        arg.startswith("/")
        or arg.startswith("~")
        or arg == ".."
        or arg.startswith("../")
        or "/../" in arg
        or arg.endswith("/..")
    )


def _check_argv_escape_paths(
    argv0: str,
    argv: list[str | None],
    workspace: Path,
) -> PolicyViolation | None:
    skip_first = argv0 in _PATTERN_FIRST
    positional_index = -1
    for arg in argv[1:]:
        if arg is None or arg.startswith("-"):
            continue
        positional_index += 1
        if skip_first and positional_index == 0:
            continue
        if not _looks_like_escape_path(arg):
            continue
        if not is_path_inside_workspace(arg, workspace):
            return PolicyViolation(
                reason=f"参数路径在 workspace 之外: {arg}",
                argv0=argv0,
                path=arg,
            )
    return None


def _check_file_producer_paths(
    argv0: str,
    argv: list[str | None],
    workspace: Path,
) -> PolicyViolation | None:
    """For tee/cp/mv/etc., enforce that destination paths land in workspace.

    Heuristic — kept narrow on purpose, treats anything not understood as
    'must be in workspace'. False positives are safer than false negatives.
    """
    # tee writes to every non-flag positional arg.
    if argv0 == "tee":
        for arg in argv[1:]:
            if arg is None or arg.startswith("-"):
                continue
            if not is_path_inside_workspace(arg, workspace):
                return PolicyViolation(
                    reason=f"tee 写入目标不在 workspace: {arg}",
                    argv0=argv0,
                    path=arg,
                )
        return None

    # cp/mv: last positional is the destination.
    if argv0 in ("cp", "mv"):
        positional = [a for a in argv[1:] if a is not None and not a.startswith("-")]
        if positional:
            dest = positional[-1]
            if not is_path_inside_workspace(dest, workspace):
                return PolicyViolation(
                    reason=f"{argv0} 目标不在 workspace: {dest}",
                    argv0=argv0,
                    path=dest,
                )
        return None

    # ln/tar/zip/gzip/bzip2: any -f / -o option's value, plus any positional
    # path that points outside workspace, is suspicious. Conservative pass.
    for arg in argv[1:]:
        if arg is None:
            continue
        if arg.startswith("-"):
            continue
        # Only flag args that look like paths (contain / or .) — bare names
        # like "archive" are typically inside cwd anyway.
        if "/" in arg and not is_path_inside_workspace(arg, workspace):
            return PolicyViolation(
                reason=f"{argv0} 路径参数不在 workspace: {arg}",
                argv0=argv0,
                path=arg,
            )
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def evaluate_bash_command(command: str, workspace: Path) -> PolicyViolation | None:
    """Return None if the command is safe, otherwise a PolicyViolation.

    Conservative on parse failure: any bashlex error → deny. Real malicious
    payloads tend to be malformed for off-the-shelf parsers, so failing
    closed is the right default.
    """
    if not command:
        return PolicyViolation(reason="空命令")
    if len(command) > BASH_MAX_COMMAND_LENGTH:
        return PolicyViolation(
            reason=f"命令长度超过上限 {BASH_MAX_COMMAND_LENGTH}（防止 prompt smuggling）",
        )

    normalised = _normalise_for_parser(command)
    try:
        trees = bashlex.parse(normalised)
    except (bashlex.errors.ParsingError, NotImplementedError, IndexError) as exc:
        # Fail closed. The audit log will surface what was rejected.
        return PolicyViolation(reason=f"无法解析的 bash 语法: {type(exc).__name__}")

    if not trees:
        return PolicyViolation(reason="bashlex 未能产出 AST")

    workspace = Path(workspace)
    for tree in trees:
        for cmd_node in _iter_command_nodes(tree):
            violation = _check_command(cmd_node, workspace)
            if violation is not None:
                return violation
    return None


def audit_interpreter_runs(command: str) -> list[tuple[str, str | None]]:
    """Return ``(interpreter, script_path)`` for each python/node invocation.

    Audit-only signal for the Bash hook: the policy *allows* an interpreter
    when it carries a workspace-rooted script path (see ``_check_command``),
    but a skill author may want that running-a-script behaviour flagged for
    later review (e.g. "should this step have used an MCP tool instead?").
    This extracts the interpreter calls so the hook can log them **without
    blocking**. Never raises — a command that reached here already parsed in
    ``evaluate_bash_command``; on any re-parse hiccup we return ``[]`` (lose
    the audit line, never break the call).
    """
    if not command:
        return []
    try:
        trees = bashlex.parse(_normalise_for_parser(command))
    except (bashlex.errors.ParsingError, NotImplementedError, IndexError):
        return []
    runs: list[tuple[str, str | None]] = []
    for tree in trees:
        for cmd_node in _iter_command_nodes(tree):
            argv, _ = _extract_argv_and_redirects(cmd_node)
            if not argv or argv[0] is None:
                continue
            if os.path.basename(argv[0]) in BASH_INTERPRETER_SCRIPT_ARG:
                script = argv[1] if len(argv) > 1 and argv[1] is not None else None
                runs.append((os.path.basename(argv[0]), script))
    return runs
