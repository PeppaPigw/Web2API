#!/usr/bin/env python3
"""简单的 OpenAI 兼容接口长稳测试脚本。"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Soak test for OpenAI-compatible chat endpoint")
    parser.add_argument("--url", required=True, help="chat/completions URL")
    parser.add_argument("--model", required=True, help="model id")
    parser.add_argument("--message", default="请回复 OK", help="prompt text")
    parser.add_argument("--duration-seconds", type=int, default=300, help="total soak duration")
    parser.add_argument("--interval-seconds", type=float, default=30.0, help="interval between requests")
    parser.add_argument("--request-timeout", type=float, default=120.0, help="per request timeout")
    parser.add_argument("--stream", action="store_true", help="use stream=true")
    parser.add_argument("--header", action="append", default=[], help="extra header like 'Authorization: Bearer xxx'")
    return parser.parse_args()


def build_headers(items: list[str]) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    for item in items:
        if ":" not in item:
            raise ValueError(f"invalid header: {item!r}")
        key, value = item.split(":", 1)
        headers[key.strip()] = value.strip()
    return headers


def run_once(url: str, headers: dict[str, str], payload: dict[str, object], timeout: float) -> tuple[int, float, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    started_at = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            return resp.status, time.time() - started_at, body[:400]
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        return exc.code, time.time() - started_at, body[:400]


def main() -> int:
    args = parse_args()
    headers = build_headers(args.header)
    started_at = time.time()
    attempts = 0
    failures = 0
    while time.time() - started_at < args.duration_seconds:
        attempts += 1
        payload = {
            "model": args.model,
            "stream": args.stream,
            "messages": [{"role": "user", "content": f"{args.message} #{attempts}"}],
        }
        status, latency, snippet = run_once(args.url, headers, payload, args.request_timeout)
        ok = 200 <= status < 300
        if not ok:
            failures += 1
        print(
            json.dumps(
                {
                    "attempt": attempts,
                    "status": status,
                    "latency_seconds": round(latency, 3),
                    "ok": ok,
                    "snippet": snippet,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        time.sleep(args.interval_seconds)
    print(
        json.dumps(
            {
                "attempts": attempts,
                "failures": failures,
                "duration_seconds": round(time.time() - started_at, 1),
            },
            ensure_ascii=False,
        )
    )
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
