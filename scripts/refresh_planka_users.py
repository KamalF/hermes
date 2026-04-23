#!/usr/bin/env python3
"""Refresh planka_users.json from the Planka API.

Requires the bot (or any admin account) to be a Planka admin.
Reads PLANKA_URL and PLANKA_API_TOKEN from the environment or a .env file.

Usage:
    uv run scripts/refresh_planka_users.py
"""
from __future__ import annotations

import json
import os
import ssl
import sys
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).parent.parent
OUTPUT_FILE = REPO_ROOT / "planka_users.json"


def load_env() -> None:
    env_file = REPO_ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def main() -> None:
    load_env()

    base_url = os.environ.get("PLANKA_URL", "").rstrip("/")
    token = os.environ.get("PLANKA_API_TOKEN", "")

    if not base_url or not token:
        print("Error: PLANKA_URL and PLANKA_API_TOKEN must be set", file=sys.stderr)
        sys.exit(1)

    ssl_context = ssl.create_default_context()
    ssl_context.verify_flags &= ~0x20  # X509_V_FLAG_X509_STRICT
    ca_cert = REPO_ROOT / "Intersec_CA.crt"
    if ca_cert.exists():
        ssl_context.load_verify_locations(ca_cert)

    with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, verify=ssl_context) as client:
        resp = client.get("/api/users")
        if resp.status_code == 403:
            print("Error: bot account is not a Planka admin", file=sys.stderr)
            sys.exit(1)
        resp.raise_for_status()
        users = resp.json().get("items", [])

    mapping = {u["email"]: u["id"] for u in users if u.get("email")}
    OUTPUT_FILE.write_text(json.dumps(mapping, indent=2, ensure_ascii=False) + "\n")
    print(f"Written {len(mapping)} users to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
