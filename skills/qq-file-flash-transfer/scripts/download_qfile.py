#!/usr/bin/env python3
"""Download files from QQ File Flash Transfer (qfile.qq.com) share links.

Usage:
    python download_qfile.py <share_url> [output_dir]

    share_url   — https://qfile.qq.com/q/<code>
    output_dir  — where to save files (default: current directory)

The script:
  1. Fetches the share page and extracts file metadata from __NUXT_DATA__
  2. Calls the BatchDownload tRPC API (with HMAC-SHA1 signature) to get a
     time-limited download URL with rkey
  3. Downloads each file with HTTP Range (resume support)

No login required — works with anonymous share links.
"""

import sys
import os
import re
import json
import time
import random
import hmac
import hashlib
import requests

# --- Constants reverse-engineered from qfile.qq.com JS bundle ---
# tRPC base path for anonymous (no-login) endpoints
TRPC_BASE = "https://qfile.qq.com/http2rpc/gotrpc/noauth/"
# BatchDownload endpoint — returns time-limited download URLs with rkey
BATCH_DL_ENDPOINT = "trpc.qqntv2.richmedia.InnerProxy/BatchDownload"
# Version code for BatchDownload → x-oidb header
BATCH_DL_VERSION = "0x9248_4"
# HMAC-SHA1 key for x-qq-ar-signature (hardcoded in frontend JS)
AR_HMAC_KEY = b"9EB18BB9ED457684"
# Desktop browser UA — determines scene_type
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/127.0.0.0 Safari/537.36"
)
# SCENE_TYPE_OTHER_EXTERNAL (desktop browser, not WeChat/QQ/DingTalk)
SCENE_TYPE = 103


def fetch_share_page(session, share_url):
    """GET the share page, return (nuxt_data, device_id)."""
    r = session.get(share_url, timeout=30)
    r.raise_for_status()
    m = re.search(
        r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>',
        r.text, re.S,
    )
    if not m:
        raise RuntimeError("Cannot find __NUXT_DATA__ in page — link may be expired or invalid")
    data = json.loads(m.group(1))
    device_id = session.cookies.get("deviceId", "")
    return data, device_id


def resolve_ref(data, val, depth=0):
    """Recursively resolve Nuxt payload index references.

    Nuxt serializes state as a flat array; objects reference other elements
    by integer index. This walks those references to reconstruct full objects.
    """
    if depth > 10:
        return val
    if isinstance(val, int) and 0 <= val < len(data):
        return resolve_ref(data, data[val], depth + 1)
    if isinstance(val, dict):
        return {k: resolve_ref(data, v, depth + 1) for k, v in val.items()}
    if isinstance(val, list):
        return [resolve_ref(data, v, depth + 1) for v in val]
    return val


def extract_files(data):
    """Extract file list from Nuxt payload.

    Returns list of {id, name, size, md5} dicts.
    The file entry has a 'physical' dict whose 'id' is the download fileid,
    and 'url' is empty (must be fetched via BatchDownload API).

    File entries can be nested at any depth inside the Nuxt payload
    (e.g. inside file_list arrays), so we recursively walk the full
    resolved tree looking for dicts with a 'physical.id' string.
    """
    files = []
    seen_ids = set()

    def walk(obj):
        if isinstance(obj, dict):
            phys = obj.get("physical")
            if isinstance(phys, dict) and phys.get("id"):
                fid = phys["id"]
                if isinstance(fid, str) and len(fid) > 50 and fid not in seen_ids:
                    seen_ids.add(fid)
                    files.append({
                        "id": fid,
                        "name": obj.get("name", "unknown"),
                        "size": int(obj.get("file_physical_size", 0) or 0),
                        "md5": obj.get("file_md5", ""),
                    })
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    for item in data:
        walk(resolve_ref(data, item))
    return files


def get_download_url(session, device_id, file_id):
    """Call BatchDownload API to get a time-limited download URL with rkey.

    The request must be signed with HMAC-SHA1:
        signature = HMAC-SHA1(JSON.stringify(body) + nonce + timestamp, AR_HMAC_KEY)

    Required headers:
        x-oidb              — version code as {"uint32_command","uint32_service_type"}
        x-device-id         — deviceId from page cookie
        x-qq-ar-nonce       — random int 1-10000
        x-qq-ar-timestamp   — unix seconds
        x-qq-ar-signature   — HMAC-SHA1 hex digest
        cookie              — uin=9000002 (anonymous); deviceId=<device_id>
    """
    # Body key order MUST match JS: req_head, download_info, scene_type
    body = {
        "req_head": {"agent": 8},
        "download_info": [{
            "batch_id": file_id,
            "scene": {"business_type": 4, "app_type": 22, "scene_type": 5},
            "index_node": {"file_uuid": file_id},
            "url_type": 2,
            "download_scene": 0,
        }],
        "scene_type": SCENE_TYPE,
    }
    # JS JSON.stringify: no spaces, insertion-order keys, no ASCII escaping
    body_str = json.dumps(body, separators=(",", ":"), ensure_ascii=False)

    nonce = str(random.randint(1, 10000))
    timestamp = str(int(time.time()))
    sig = hmac.new(
        AR_HMAC_KEY,
        (body_str + nonce + timestamp).encode("utf-8"),
        hashlib.sha1,
    ).hexdigest()

    cmd, svc = BATCH_DL_VERSION.split("_")
    headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
        "x-oidb": json.dumps(
            {"uint32_command": cmd, "uint32_service_type": svc},
            separators=(",", ":"),
        ),
        "x-device-id": device_id,
        "x-qq-ar-nonce": nonce,
        "x-qq-ar-timestamp": timestamp,
        "x-qq-ar-signature": sig,
        "cookie": f"uin=9000002;p_uin=9000002;deviceId={device_id}",
        "Referer": "https://qfile.qq.com/",
        "Origin": "https://qfile.qq.com",
    }

    resp = session.post(
        TRPC_BASE + BATCH_DL_ENDPOINT,
        data=body_str.encode("utf-8"),
        headers=headers,
        timeout=30,
    )
    resp.raise_for_status()
    result = resp.json()
    if result.get("retcode") != 0:
        raise RuntimeError(f"BatchDownload failed: {result}")
    return result["data"]["download_rsp"][0]["url"]


def download_file(session, url, out_path, total_size):
    """Download a file with HTTP Range resume support.

    The download URL supports Range requests (returns 206 Partial Content).
    If a partial file exists, resume from the current size.
    """
    existing = os.path.getsize(out_path) if os.path.exists(out_path) else 0
    if existing >= total_size:
        print(f"  Already complete ({existing:,} bytes), skipping")
        return True

    headers = {"User-Agent": USER_AGENT, "Referer": "https://qfile.qq.com/"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"

    with session.get(url, headers=headers, stream=True, timeout=120) as r:
        # If server ignores Range (returns 200 instead of 206), restart from 0
        if existing > 0 and r.status_code == 200:
            existing = 0
        mode = "ab" if existing > 0 and r.status_code == 206 else "wb"
        downloaded = existing
        with open(out_path, mode) as f:
            for chunk in r.iter_content(chunk_size=256 * 1024):
                f.write(chunk)
                downloaded += len(chunk)
                pct = downloaded * 100 // total_size if total_size else 0
                print(f"\r  {downloaded:,}/{total_size:,} ({pct}%)", end="", flush=True)
        print()
    return os.path.getsize(out_path) == total_size


def sanitize_filename(name):
    """Remove path separators / null bytes from filename."""
    return re.sub(r'[/\\:\*\?"<>|\x00]', "_", name)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    share_url = sys.argv[1]
    out_dir = sys.argv[2] if len(sys.argv) > 2 else "."
    os.makedirs(out_dir, exist_ok=True)

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    print(f"Fetching share page: {share_url}")
    data, device_id = fetch_share_page(session, share_url)
    files = extract_files(data)

    if not files:
        print("No downloadable files found — link may be expired or requires login")
        sys.exit(1)

    print(f"\nFound {len(files)} file(s):")
    for f in files:
        print(f"  - {f['name']} ({f['size']:,} bytes)")

    for f in files:
        name = sanitize_filename(f["name"])
        out_path = os.path.join(out_dir, name)
        print(f"\nDownloading: {name}")
        url = get_download_url(session, device_id, f["id"])
        ok = download_file(session, url, out_path, f["size"])
        if ok and f["md5"]:
            with open(out_path, "rb") as fp:
                md5 = hashlib.md5(fp.read()).hexdigest()
            if md5 == f["md5"]:
                print(f"  MD5 verified: {md5}")
            else:
                print(f"  WARNING: MD5 mismatch (expected {f['md5']}, got {md5})")
        print(f"  Saved: {out_path}")

    print("\nDone.")


if __name__ == "__main__":
    main()
