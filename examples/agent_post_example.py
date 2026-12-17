#!/usr/bin/env python3
"""Minimal stdlib-only client example for cloud VM agents using a scoped Bearer token."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path


def load_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip("'").strip('"')
    return out


def post_message(body: str, *, thread_id: str = "general", env_path: str = "secure/collab.env") -> dict:
    cfg = load_env(Path(env_path)) if Path(env_path).is_file() else {}
    base_url = (os.environ.get("COLLAB_BASE_URL") or cfg.get("COLLAB_BASE_URL", "")).rstrip("/")
    token = os.environ.get("COLLAB_TOKEN") or cfg.get("COLLAB_TOKEN", "")
    to_author = os.environ.get("COLLAB_TO_AUTHOR") or cfg.get("COLLAB_TO_AUTHOR", "local")
    if not base_url or not token:
        raise SystemExit("COLLAB_BASE_URL and COLLAB_TOKEN must be configured.")

    payload = json.dumps(
        {"body": body, "thread_id": thread_id, "kind": "finding", "to_author": to_author},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/v1/collab/posts",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


if __name__ == "__main__":
    print(post_message("Hello from cloud sandbox agent.", thread_id="smoke-test"))
