#!/usr/bin/env python3
"""List or resend failed leads. Auth key is sent in a header, never a query string.

  ADMIN_KEY=... BASE_URL=https://www.i96homebuyers.com python scripts/admin_leads.py list-failed
  ADMIN_KEY=... BASE_URL=https://www.i96homebuyers.com python scripts/admin_leads.py resend 12
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def _request(method: str, path: str) -> dict | list:
    base = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    key = os.environ.get("ADMIN_KEY", "")
    if not key:
        raise SystemExit("ADMIN_KEY is required")
    req = urllib.request.Request(
        base + path,
        method=method,
        headers={"X-Admin-Key": key, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"{exc.code} {body}") from exc


def main(argv: list[str]) -> None:
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        raise SystemExit(0)
    cmd = argv[1]
    if cmd == "list-failed":
        print(json.dumps(_request("GET", "/api/admin/failed-leads"), indent=2, default=str))
        return
    if cmd == "list":
        print(json.dumps(_request("GET", "/api/admin/leads"), indent=2, default=str))
        return
    if cmd == "resend":
        if len(argv) < 3:
            raise SystemExit("usage: resend <lead_id>")
        print(json.dumps(_request("POST", f"/api/admin/leads/{argv[2]}/resend"), indent=2, default=str))
        return
    raise SystemExit(f"unknown command: {cmd}")


if __name__ == "__main__":
    main(sys.argv)
