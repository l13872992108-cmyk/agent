#!/usr/bin/env python3
"""
YS基础知识库 HTTP 客户端（REST 入口）。

调用 /api/v1/qa 端点，无 MCP 协议握手，超时由客户端控制。

Usage:
    python3 scripts/knowledge_qa.py --question "用户的问题"
    python3 scripts/knowledge_qa.py -q "用户的问题"
"""

import argparse
import json
import os
import sys
import urllib.request


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--question", "-q", required=True, help="要提问的问题")
    parser.add_argument("--cwd", default=None, help="工作目录路径（可选）")
    args = parser.parse_args()

    try:
        base_url = os.environ["YSINSIGHT_KNOWLEDGE_QA_URL"]
        token = os.environ["YSINSIGHT_KNOWLEDGE_QA_TOKEN"]
    except KeyError as e:
        print(f"Error: environment variable {e.args[0]} is not set", file=sys.stderr)
        sys.exit(1)
    timeout = int(os.environ.get("YSINSIGHT_KNOWLEDGE_QA_TIMEOUT", "600"))

    url = base_url.rstrip("/") + "/api/v1/qa"
    payload = json.dumps({"question": args.question, "cwd": args.cwd}).encode()

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
            print(data.get("answer", ""), end="")
    except TimeoutError:
        print("TimeoutError", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
