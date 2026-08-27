---
name: qq-file-flash-transfer
description: "Download files from QQ File Flash Transfer (qfile.qq.com) share links without login or a browser. Use when the user provides a qfile.qq.com/q/<code> link (often shared via QQ file flash transfer / QQ文件闪传) and wants to download the file(s) — typically large files like APKs, .so native libraries, or archives — to the local filesystem. Handles the full flow: extracts file metadata from the Nuxt SSR page, calls the BatchDownload tRPC API with HMAC-SHA1 signature to obtain a time-limited download URL with rkey, then downloads with HTTP Range (resume support) and MD5 verification. No QQ login, no captcha, no headless browser required. Not for regular QQ group files, WeChat transfers, or non-qfile.qq.com links."
---

# QQ File Flash Transfer Downloader

Download files from `qfile.qq.com/q/<code>` share links — no login, no
browser, no captcha. Pure Python + `requests`.

## When to use

The user shares a link like:

> 通过QQ文件闪传分享了【微风启动器_26.8.24.apk】
> 链接：https://qfile.qq.com/q/fhOwR2sfCM

This skill downloads the file(s) behind that link to the local filesystem.
Typical use cases: receiving a large APK, a `libminecraftpe.so` for native
modding, or any file shared via QQ File Flash Transfer.

## Quick start

```bash
python scripts/download_qfile.py <share_url> [output_dir]
```

```bash
# Example
python scripts/download_qfile.py "https://qfile.qq.com/q/fhOwR2sfCM" /home/z/my-project/download
```

The script will:
1. Fetch the share page and list all files with sizes
2. Download each file with resume support (HTTP Range)
3. Verify MD5 against the server-provided hash

## How it works

The download is a 3-step process, all reproducible in pure Python:

### Step 1 — Extract file metadata from `__NUXT_DATA__`

`qfile.qq.com` is a Nuxt SSR app. The share page (`GET /q/<code>`) embeds a
`<script id="__NUXT_DATA__">` JSON blob containing the file list. The payload
is a **flat array with integer index references** — objects reference other
elements by index, not by nesting.

Each file entry has a `physical` dict whose `id` is the download fileid (a
long opaque string starting with `Eh...`). The `physical.url` field is empty
— the actual download URL must be fetched via the BatchDownload API (step 2).

The page also sets a `deviceId` cookie, needed for the API signature.

### Step 2 — Call BatchDownload API to get a download URL

**Endpoint:**
```
POST https://qfile.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.richmedia.InnerProxy/BatchDownload
```

The `/noauth/` path segment means no QQ login is required — anonymous access
works for public share links.

**Request body** (key order matters for the signature):
```json
{
  "req_head": {"agent": 8},
  "download_info": [{
    "batch_id": "<physical.id>",
    "scene": {"business_type": 4, "app_type": 22, "scene_type": 5},
    "index_node": {"file_uuid": "<physical.id>"},
    "url_type": 2,
    "download_scene": 0
  }],
  "scene_type": 103
}
```

`scene_type: 103` = `SCENE_TYPE_OTHER_EXTERNAL` (desktop browser). Other
values: 100 = WeChat, 101 = Weibo, 102 = DingTalk.

**Signature** — the request must be signed with HMAC-SHA1:

| Header | Value |
|---|---|
| `x-oidb` | `{"uint32_command":"0x9248","uint32_service_type":"4"}` (from version code `0x9248_4`) |
| `x-device-id` | `deviceId` cookie from step 1 |
| `x-qq-ar-nonce` | random integer 1–10000, as string |
| `x-qq-ar-timestamp` | Unix seconds, as string |
| `x-qq-ar-signature` | `HMAC-SHA1(JSON.stringify(body) + nonce + timestamp, "9EB18BB9ED457684")` hex |
| `cookie` | `uin=9000002;p_uin=9000002;deviceId=<deviceId>` |
| `Content-Type` | `application/json` |
| `Referer` / `Origin` | `https://qfile.qq.com/` |

The HMAC key `9EB18BB9ED457684` is hardcoded in the frontend JS bundle.

**Critical:** `JSON.stringify(body)` in JS uses no spaces and preserves
insertion order. In Python, use `json.dumps(body, separators=(",", ":"), ensure_ascii=False)`
to match exactly — the signature will fail if the byte sequence differs.

**Response:**
```json
{
  "retcode": 0,
  "data": {
    "download_rsp": [{
      "url": "https://multimedia.qfile.qq.com/download?appid=14901&fileid=...&rkey=..."
    }]
  }
}
```

The `rkey` is **time-limited** (expires after ~hours). Download immediately
after getting the URL.

### Step 3 — Download with HTTP Range

The download URL (`multimedia.qfile.qq.com/download`) supports HTTP Range
requests (returns `206 Partial Content`). This enables resume:

```python
headers = {"Range": f"bytes={existing_size}-"}
# If server returns 206 → append to existing file
# If server returns 200 (ignored Range) → restart from 0
```

## File naming

QQ File Flash Transfer preserves the original filename. The script sanitizes
path separators but keeps the original name (including CJK characters like
`微风启动器_26.8.24.apk`).

If the user mentions `.apk.1` suffix — that's QQ's browser-download artifact
(appended when a file named `.apk` already exists in the download folder).
The script does NOT add `.1`; it saves with the original name.

## Limitations

- **Link expiry**: Share links expire (typically 7–30 days). If the page
  returns no `__NUXT_DATA__` or the file list is empty, the link is expired.
- **rkey expiry**: The download URL from BatchDownload expires after a few
  hours. If a download is interrupted and resumed much later, re-run the
  script — it will fetch a fresh URL but resume from the partial file.
- **No login support**: This skill only handles anonymous (public) share
  links. Password-protected or login-required shares are not supported.
- **Captcha**: In rare cases (abuse detection), the API may return a captcha
  challenge (`retcode` indicating `170019016`). This skill does not solve
  captchas — retry from a different IP or wait.

## Dependencies

- Python 3.8+
- `requests` (`pip install requests`)

No other dependencies. No Selenium, Playwright, or headless browser needed.
