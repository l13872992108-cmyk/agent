#!/usr/bin/env python3
"""
YS Knowledge Base HTTP Client — async polling mode.

POST /api/v1/qa/async → returns job_id immediately → poll GET /api/v1/jobs/{job_id} until done.

Usage:
    python3 scripts/knowledge_qa.py --question "Your question"
    python3 scripts/knowledge_qa.py -q "Your question"
    python3 scripts/knowledge_qa.py --list-databases
"""

import argparse
import http.client
import json
import os
import sys
import urllib.parse


def _do_poll(conn: http.client.HTTPConnection, path: str, token: str | None, job_id: str, poll_interval: int, max_total: int | None, show_usage: bool) -> str:
    """Poll job status until completed or failed. Reuses keep-alive connection; reconnects on drop."""
    import time
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    poll_path = path.rstrip("/") + f"/api/v1/jobs/{job_id}"
    elapsed = 0
    while True:
        start = time.time()
        try:
            conn.request("GET", poll_path, headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read())
            resp.close()
        except (ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected, http.client.BadStatusLine):
            conn.close()
            conn.connect()
            conn.request("GET", poll_path, headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read())
            resp.close()
        elapsed += time.time() - start

        status = data.get("status", "")
        progress = data.get("progress")
        if status == "completed":
            result = data.get("result", "")
            print(result, end="")
            if show_usage:
                usage = data.get("usage")
                if usage:
                    print(f"\n[usage] total_tokens={usage.get('total_tokens', '?')} tool_uses={usage.get('tool_uses', '?')} duration_ms={usage.get('duration_ms', '?')}", file=sys.stderr)
                else:
                    print(f"\n[usage] not available", file=sys.stderr)
            return result
        elif status == "failed":
            error = data.get("error", "unknown error")
            print(f"[failed] {error}", file=sys.stderr)
            sys.exit(1)
        else:
            if max_total and elapsed >= max_total:
                print(f"[timeout] exceeded {max_total}s total polling time", file=sys.stderr)
                sys.exit(2)
            turn_info = f" turn {progress['turn']}" if progress else ""
            remaining = f" ({max_total - int(elapsed)}s left)" if max_total else ""
            print(f"[polling{turn_info}]{remaining} sleeping {poll_interval}s...", file=sys.stderr)
            time.sleep(poll_interval)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--question", "-q", help="Question (mutually exclusive with --list-databases)")
    parser.add_argument("--database", "-d", default=None, help="Knowledge base description (exact match, fallback to Haiku routing)")
    parser.add_argument("--list-databases", action="store_true", help="List available knowledge bases and exit")
    parser.add_argument("--poll-interval", type=int, default=20, help="Poll interval in seconds (default 20)")
    parser.add_argument("--max-poll-time", type=int, default=0, help="Max total polling time in seconds (0=unlimited, default 0)")
    parser.add_argument("--show-usage", action="store_true", help="Show token usage after result")
    args = parser.parse_args()

    try:
        base_url = os.environ["YSINSIGHT_KNOWLEDGE_QA_URL"]
        token = os.environ["YSINSIGHT_KNOWLEDGE_QA_TOKEN"]
    except KeyError as e:
        print(f"Error: environment variable {e.args[0]} is not set", file=sys.stderr)
        sys.exit(1)

    parsed = urllib.parse.urlparse(base_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"

    timeout = int(os.environ.get("YSINSIGHT_KNOWLEDGE_QA_TIMEOUT", "600"))

    if args.list_databases:
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}" if token else ""}
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.request("GET", path.rstrip("/") + "/api/v1/databases", headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read())
            resp.close()
            for db in data.get("databases", []):
                print(db["name"])
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        finally:
            conn.close()
        return

    if not args.question:
        print("Error: --question is required", file=sys.stderr)
        sys.exit(1)

    payload = json.dumps({"question": args.question, "database": args.database}).encode()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {token}" if token else "",
    }

    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("POST", path.rstrip("/") + "/api/v1/qa/async", body=payload, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read())
        resp.close()

        job_id = data.get("job_id")
        if not job_id:
            print("Error: no job_id returned", file=sys.stderr)
            sys.exit(1)

        _do_poll(conn, path, token, job_id, args.poll_interval, args.max_poll_time or None, args.show_usage)

    except TimeoutError as exc:
        print(f"TimeoutError: {exc}", file=sys.stderr)
        sys.exit(2)
    except http.client.HTTPException as exc:
        print(f"HTTPError: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()