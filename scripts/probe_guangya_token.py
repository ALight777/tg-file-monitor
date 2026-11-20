#!/usr/bin/env python3
"""Probe Guangya refresh_token rotation semantics.

Answers three facts needed to design token auto-renewal:
  1. Does refresh_token rotate (does the server return a new refresh_token)?
  2. Does the old refresh_token get invalidated immediately (strict rotation)?
  3. What is the access_token lifetime (expires_in)?

Security / safety:
  * Never prints token values (only length + first/last chars for comparison).
  * Backs up config.json before touching it, and atomically writes the latest
    valid token pair back so the running monitor never ends up with a dead token.

Usage:
  python3 probe_guangya_token.py --config /app/config/config.json
  python3 probe_guangya_token.py --refresh-token <RT>
  python3 probe_guangya_token.py --config ... --no-write-back   # read-only probe
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import requests

ACCOUNT_API = "https://account.guangyapan.com"
TOKEN_PATH = "/v1/auth/token"
CLIENT_ID = "aMe-8VSlkrbQXpUR"
API_BASE = "https://api.guangyapan.com"


def _mask(value: str) -> str:
    value = str(value or "")
    if not value:
        return "(empty)"
    if len(value) <= 12:
        return f"len={len(value)}"
    return f"len={len(value)} {value[:4]}...{value[-4:]}"


def _headers() -> dict:
    return {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "origin": "https://www.guangyapan.com",
        "referer": "https://www.guangyapan.com/",
        "user-agent": "Mozilla/5.0 (compatible; tg-file-monitor/Guangya-probe)",
        "did": "tg-file-monitor",
        "dt": "4",
    }


def _find_token(data: dict, keys) -> str:
    if not isinstance(data, dict):
        return ""
    for key in keys:
        value = data.get(key)
        if value:
            return str(value).strip()
    for value in data.values():
        if isinstance(value, dict):
            nested = _find_token(value, keys)
            if nested:
                return nested
    return ""


def _refresh(refresh_token: str):
    """Return (ok, dict) where dict has access_token, refresh_token, expires_in, raw."""
    payload = {
        "client_id": CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    resp = requests.post(
        f"{ACCOUNT_API}{TOKEN_PATH}",
        json=payload,
        timeout=30,
        headers=_headers(),
    )
    try:
        resp.raise_for_status()
    except requests.HTTPError as exc:
        return False, {"error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
    data = resp.json()
    access = _find_token(data, ("access_token", "accessToken", "token"))
    new_refresh = _find_token(data, ("refresh_token", "refreshToken"))
    if not access:
        return False, {"error": "no access_token in response", "raw": data}
    return True, {
        "access_token": access,
        "refresh_token": new_refresh or refresh_token,
        "expires_in": data.get("expires_in", data.get("expiresIn")),
        "raw": data,
    }


def _verify_access_token(access_token: str):
    """Lightweight call to confirm the access token actually works."""
    try:
        resp = requests.post(
            f"{API_BASE}/userres/v1/file/get_file_list",
            json={"parentId": "", "page": 0, "pageSize": 1, "needSubFolderStat": True,
                  "orderBy": 0, "sortType": 0},
            timeout=20,
            headers={**_headers(), "authorization": f"Bearer {access_token}"},
        )
        return resp.status_code, (resp.json().get("code") if resp.headers.get("content-type", "").startswith("application/json") else None)
    except Exception as exc:
        return None, str(exc)


def _load_refresh_token_from_config(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    token = str(data.get("guangya_refresh_token") or "").strip()
    if token:
        return token
    accounts = ((data.get("playback_proxy") or {}).get("accounts_guangya")) or []
    for account in accounts:
        if isinstance(account, dict) and account.get("refresh_token"):
            return str(account["refresh_token"]).strip()
    return ""


def _write_back(path: str, access_token: str, refresh_token: str):
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    changed = False
    if data.get("guangya_access_token") != access_token:
        data["guangya_access_token"] = access_token
        changed = True
    if data.get("guangya_refresh_token") != refresh_token:
        data["guangya_refresh_token"] = refresh_token
        changed = True
    accounts = ((data.get("playback_proxy") or {}).get("accounts_guangya")) or []
    for account in accounts:
        if isinstance(account, dict) and account.get("refresh_token"):
            if account.get("access_token") != access_token:
                account["access_token"] = access_token
                changed = True
            if account.get("refresh_token") != refresh_token:
                account["refresh_token"] = refresh_token
                changed = True
    if not changed:
        return False
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe Guangya refresh_token rotation")
    parser.add_argument("--config", default="/app/config/config.json",
                        help="config.json path to read refresh_token from")
    parser.add_argument("--refresh-token", default="",
                        help="refresh_token directly (overrides --config)")
    parser.add_argument("--no-write-back", action="store_true",
                        help="do not persist the rotated token back to config")
    args = parser.parse_args()

    rt0 = args.refresh_token.strip()
    source = "arg"
    if not rt0 and args.config and os.path.exists(args.config):
        rt0 = _load_refresh_token_from_config(args.config)
        source = args.config
    if not rt0:
        print(json.dumps({"ok": False, "error": "no refresh_token found"}, ensure_ascii=False))
        return 1

    report = {"ok": True, "source": source, "rt0": _mask(rt0)}

    # --- Step 1: refresh with RT0 ---
    ok1, r1 = _refresh(rt0)
    report["refresh_rt0_ok"] = ok1
    if not ok1:
        report["error"] = r1.get("error", "unknown")
        report["conclusion"] = "refresh_token already dead; manual re-login required"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    report["rt_rotated_on_first_refresh"] = (r1["refresh_token"] != rt0)
    report["expires_in"] = r1["expires_in"]
    report["access_token_len"] = len(r1["access_token"])

    latest_at, latest_rt = r1["access_token"], r1["refresh_token"]

    # --- Step 2: refresh with the NEW refresh_token (confirm chain continues) ---
    ok2, r2 = _refresh(latest_rt)
    report["refresh_new_rt_ok"] = ok2
    if ok2:
        report["rt_rotated_again"] = (r2["refresh_token"] != latest_rt)
        latest_at, latest_rt = r2["access_token"], r2["refresh_token"]
    else:
        report["refresh_new_rt_error"] = r2.get("error", "unknown")

    # --- Step 3: refresh with the ORIGINAL RT0 (does old token still work?) ---
    ok3, r3 = _refresh(rt0)
    if ok3:
        report["old_rt_still_valid"] = True
        report["strict_rotation"] = False
        # The old token worked, so the token it produced is the latest valid pair.
        latest_at, latest_rt = r3["access_token"], r3["refresh_token"]
    else:
        report["old_rt_still_valid"] = False
        report["strict_rotation"] = True
        report["old_rt_error"] = r3.get("error", "unknown")[:160]

    # --- Step 4: verify the latest access token works ---
    status, code = _verify_access_token(latest_at)
    report["verify_latest_access"] = {"http_status": status, "code": code}

    # --- Write back latest valid pair ---
    wrote = False
    if args.config and os.path.exists(args.config) and not args.no_write_back:
        backup = args.config + ".probe-bak"
        try:
            with open(args.config, encoding="utf-8") as src, open(backup, "w", encoding="utf-8") as dst:
                dst.write(src.read())
        except Exception as exc:
            report["backup_error"] = str(exc)
        try:
            wrote = _write_back(args.config, latest_at, latest_rt)
        except Exception as exc:
            report["write_back_error"] = str(exc)
    report["write_back"] = wrote

    if report["strict_rotation"]:
        report["conclusion"] = (
            "strict rotation: old refresh_token dies immediately -> must use a "
            "single refresh owner + distribute tokens, never refresh on multiple machines"
        )
    else:
        report["conclusion"] = (
            "loose rotation: old refresh_token stays usable for a grace window; "
            "still recommend single refresh owner for consistency"
        )

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
