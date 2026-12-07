#!/usr/bin/env python3
"""Export a Kugou Youth (酷狗概念版) shared playlist to JSON, CSV, and TXT."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SALT = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def extract_collection_info(url_or_id: str) -> tuple[str, int]:
    """Extract (global_collection_id, specialid) from a Kugou share URL or ID."""
    value = url_or_id.strip()
    if not value:
        raise ValueError("Empty URL or collection ID provided.")

    if value.startswith("collection_"):
        return value, -2147483648

    parsed = urllib.parse.urlparse(value)
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

    if "qrcode" in query and query["qrcode"]:
        nested = query["qrcode"][0].strip()
        if nested and nested != value:
            return extract_collection_info(nested)

    global_id = (
        (query.get("global_specialid") or [None])[0]
        or (query.get("global_collection_id") or [None])[0]
        or ""
    ).strip()

    if not global_id:
        raise ValueError(
            "Could not find 'global_specialid' or 'global_collection_id' in input URL."
        )

    raw_specialid = (query.get("specialid") or ["-2147483648"])[0]
    try:
        specialid = int(raw_specialid)
    except (TypeError, ValueError):
        specialid = -2147483648

    return global_id, specialid


def sign_params(params: dict[str, Any], body_str: str = "") -> dict[str, str]:
    """Sign Kugou H5 parameters using sorted key=value pairs and MD5."""
    str_params = {k: "" if v is None else str(v) for k, v in params.items()}
    joined = "".join(f"{k}={str_params[k]}" for k in sorted(str_params.keys()))
    raw = f"{SALT}{joined}{body_str}{SALT}"
    signature = hashlib.md5(raw.encode("utf-8")).hexdigest().lower()
    signed = dict(str_params)
    signed["signature"] = signature
    return signed


def request_json(
    url: str,
    *,
    method: str = "GET",
    body_str: str | None = None,
    headers: dict[str, str] | None = None,
    retries: int = 3,
    timeout: int = 20,
) -> dict[str, Any]:
    """Send an HTTP request and decode the JSON response as UTF-8 with retries."""
    req_headers = {"User-Agent": DEFAULT_USER_AGENT}
    if headers:
        req_headers.update(headers)

    data = body_str.encode("utf-8") if body_str is not None else None
    last_err: Exception | None = None

    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            url, data=data, headers=req_headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_text = resp.read().decode("utf-8")
            return json.loads(raw_text)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.0)
            else:
                break

    raise RuntimeError(f"Request failed after {retries} attempts ({url}): {last_err}")


def fetch_playlist_info(global_collection_id: str, specialid: int) -> dict[str, Any]:
    """Fetch playlist metadata; returns empty fallback dict if metadata call fails."""
    ts = str(int(time.time() * 1000))
    body_obj = {
        "data": [
            {
                "specialid": specialid,
                "global_collection_id": global_collection_id,
            }
        ]
    }
    body_str = json.dumps(body_obj, ensure_ascii=False, separators=(",", ":"))
    params = sign_params(
        {
            "appid": "1058",
            "clienttime": ts,
            "clientver": "1000",
            "dfid": "-",
            "mid": ts,
            "srcappid": "2919",
            "uuid": ts,
        },
        body_str=body_str,
    )
    qs = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    url = f"https://pubsongs.kugou.com/v1/get_list_info?{qs}"

    try:
        payload = request_json(
            url,
            method="POST",
            body_str=body_str,
            headers={"Content-Type": "application/json"},
        )
        items = payload.get("data") or []
        if items and isinstance(items[0], dict):
            info = items[0]
            return {
                "playlist_name": (info.get("name") or "").strip(),
                "creator": (info.get("list_create_username") or "").strip(),
                "intro": (info.get("intro") or "").strip(),
                "reported_list_count": int(info.get("count") or 0),
            }
    except Exception as exc:
        print(f"[warn] Failed to fetch playlist metadata: {exc}", file=sys.stderr)

    return {
        "playlist_name": "",
        "creator": "",
        "intro": "",
        "reported_list_count": 0,
    }


def fetch_all_tracks(
    global_collection_id: str, pagesize: int = 300
) -> tuple[list[dict[str, Any]], int]:
    """Fetch all paginated tracks from Kugou's get_other_list_file endpoint."""
    all_items: list[dict[str, Any]] = []
    reported_total = 0
    page = 1

    while True:
        ts = str(int(time.time() * 1000))
        params = sign_params(
            {
                "appid": "1058",
                "clienttime": ts,
                "clientver": "1000",
                "dfid": "-",
                "global_collection_id": global_collection_id,
                "mid": ts,
                "module": "playlist",
                "page": str(page),
                "pagesize": str(pagesize),
                "srcappid": "2919",
                "token": "",
                "type": "0",
                "uid": "0",
                "uuid": ts,
            }
        )
        qs = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        url = f"https://pubsongscdn.kugou.com/v2/get_other_list_file?{qs}"
        payload = request_json(url, method="GET")

        status = payload.get("status")
        if status != 1:
            raise RuntimeError(
                f"Kugou API returned non-success status={status}, errcode={payload.get('errcode')}"
            )

        data = payload.get("data") or {}
        reported_total = int(data.get("count") or 0)
        batch = data.get("info") or []
        if not batch:
            break

        all_items.extend(batch)
        print(
            f"[page {page}] fetched {len(batch)} tracks (accumulated {len(all_items)}/{reported_total})"
        )

        if reported_total and len(all_items) >= reported_total:
            break

        page += 1
        time.sleep(0.3)

    return all_items, reported_total


def normalize_track(index: int, item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a raw Kugou track entry into clean metadata fields."""
    raw_name = (item.get("name") or "").strip()
    singer_names = [
        str(s.get("name", "")).strip()
        for s in (item.get("singerinfo") or [])
        if isinstance(s, dict) and str(s.get("name") or "").strip()
    ]

    if " - " in raw_name:
        left, right = raw_name.split(" - ", 1)
        title = right.strip()
        artists = " / ".join(singer_names) if singer_names else left.strip()
    else:
        title = raw_name
        artists = " / ".join(singer_names)

    albuminfo = item.get("albuminfo")
    album_name = albuminfo.get("name") if isinstance(albuminfo, dict) else ""
    album = (album_name or item.get("remark") or "").strip()

    duration_ms = int(item.get("timelen") or 0)
    duration_sec = round(duration_ms / 1000) if duration_ms else 0
    language = (item.get("language") or "").strip()
    hash_val = (item.get("hash") or "").strip()

    return {
        "index": index,
        "title": title,
        "artists": artists,
        "album": album,
        "duration_sec": duration_sec,
        "language": language,
        "raw_name": raw_name,
        "hash": hash_val,
    }


def write_outputs(
    outdir: Path,
    source_url: str,
    global_collection_id: str,
    meta: dict[str, Any],
    tracks: list[dict[str, Any]],
) -> None:
    """Write playlist.json, playlist.csv, and playlist.txt to outdir."""
    outdir.mkdir(parents=True, exist_ok=True)
    exported_at = dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")

    json_payload = {
        "playlist_name": meta.get("playlist_name", ""),
        "creator": meta.get("creator", ""),
        "intro": meta.get("intro", ""),
        "global_collection_id": global_collection_id,
        "reported_list_count": meta.get("reported_list_count") or len(tracks),
        "exported_count": len(tracks),
        "source_url": source_url,
        "exported_at": exported_at,
        "tracks": tracks,
    }
    (outdir / "playlist.json").write_text(
        json.dumps(json_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    csv_fields = [
        "index",
        "title",
        "artists",
        "album",
        "duration_sec",
        "language",
        "raw_name",
        "hash",
    ]
    with (outdir / "playlist.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields)
        writer.writeheader()
        for track in tracks:
            writer.writerow({k: track.get(k, "") for k in csv_fields})

    lines = [
        t["raw_name"] if t["raw_name"] else f"{t['artists']} - {t['title']}".strip(" -")
        for t in tracks
    ]
    (outdir / "playlist.txt").write_text(
        "\n".join(lines) + ("\n" if lines else ""),
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export a Kugou Youth shared playlist to JSON, CSV, and TXT."
    )
    parser.add_argument(
        "--url",
        required=True,
        help="Kugou share URL or global_collection_id (collection_3_...)",
    )
    parser.add_argument(
        "--outdir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Output directory (defaults to script directory)",
    )
    parser.add_argument(
        "--pagesize",
        type=int,
        default=300,
        help="Page size for Kugou track pagination (default: 300)",
    )
    args = parser.parse_args()

    global_collection_id, specialid = extract_collection_info(args.url)
    meta = fetch_playlist_info(global_collection_id, specialid)
    raw_items, api_total = fetch_all_tracks(
        global_collection_id, pagesize=args.pagesize
    )
    if not meta.get("reported_list_count"):
        meta["reported_list_count"] = api_total

    tracks = [normalize_track(idx, item) for idx, item in enumerate(raw_items, start=1)]
    write_outputs(args.outdir, args.url, global_collection_id, meta, tracks)

    print(
        f"Exported {len(tracks)} tracks from '{meta.get('playlist_name') or global_collection_id}' "
        f"(creator={meta.get('creator') or 'unknown'}, reported={meta.get('reported_list_count')}) "
        f"to {args.outdir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())