#!/usr/bin/env python3
"""Match exported Kugou tracks on Bilibili and batch-collect into a Bilibili favlist."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import html
import json
import math
import os
import random
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests

try:
    import qrcode
except ImportError:  # pragma: no cover
    qrcode = None

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

GENERIC_ARTISTS = {
    "网络歌手",
    "群星",
    "various artists",
    "unknown",
    "未知歌手",
    "va",
}

NOISE_PAREN_PATTERNS = [
    r"\bexplicit\b",
    r"\bclean\b",
    r"\bremaster(?:ed)?\b",
    r"\bradio\s*edit\b",
    r"\bsingle\s*ver(?:sion)?\b",
    r"\balbum\s*ver(?:sion)?\b",
    r"\bver(?:sion)?\b",
    r"\blive\b",
    r"现场",
    r"伴奏",
    r"纯音乐",
    r"\binstrumental\b",
    r"\btv\s*size\b",
    r"片段",
    r"\d+\s*秒",
    r"\b(?:feat|ft)\.?\s",
    r"^(?:ot|op|ed|ost)\s*[:：]",
    r"^(?:主题曲|插曲|片尾曲|片头曲|原曲)",
]

POSITIVE_TITLE_KEYWORDS = [
    ("官方", False),
    ("official", True),
    ("mv", True),
    ("hi-res", False),
    ("hires", True),
    ("无损", False),
    ("flac", True),
    ("动态歌词", False),
    ("纯享", False),
    ("原版", False),
    ("完整版", False),
    ("录音室", False),
]

NEGATIVE_TITLE_KEYWORDS = [
    ("翻唱", False, "cover"),
    ("cover", True, "cover"),
    ("翻跳", False, "always"),
    ("reaction", True, "always"),
    ("伴奏", False, "instrumental"),
    ("ktv", True, "always"),
    ("消音", False, "always"),
    ("钢琴版", False, "instrumental"),
    ("吉他版", False, "instrumental"),
    ("教学", False, "always"),
    ("教程", False, "always"),
    ("鬼畜", False, "always"),
    ("ai翻唱", False, "always"),
    ("合集", False, "always"),
    ("串烧", False, "always"),
    ("盘点", False, "always"),
    ("混剪", False, "always"),
    ("amv", True, "always"),
    ("mad", True, "always"),
    ("慢放", False, "always"),
    ("加速", False, "always"),
    ("0.8x", False, "always"),
    ("1.2x", False, "always"),
    ("dj版", False, "dj"),
    ("电音版", False, "dj"),
    ("预告", False, "always"),
    ("花絮", False, "always"),
    ("片段", False, "clip"),
    ("剪辑", False, "always"),
    ("instrumental", True, "instrumental"),
    ("off vocal", False, "instrumental"),
    ("inst", True, "instrumental"),
    ("学唱", False, "always"),
    ("教唱", False, "always"),
    ("谐音", False, "always"),
    ("琴谱", False, "always"),
    ("钢琴谱", False, "always"),
    ("吉他谱", False, "always"),
]

GOOD_TYPENAMES = {"MV", "音乐综合", "原创音乐", "电音"}
BAD_TYPENAMES = {
    "音乐教学",
    "鬼畜调教",
    "人力VOCALOID",
    "鬼畜剧场",
    "宅舞",
    "街舞",
    "明星舞蹈",
    "舞蹈综合",
    "搞笑",
    "日常",
    "影视剪辑",
    "MAD·AMV",
}


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def parse_duration(dur_value: Any) -> int:
    """Parse Bilibili duration string like '4:15', '8:8', '1:02:30' or int seconds."""
    if dur_value is None or dur_value == "":
        return 0
    if isinstance(dur_value, (int, float)):
        return max(0, int(round(dur_value)))
    s = str(dur_value).strip()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    parts = s.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 2:
        return max(0, nums[0] * 60 + nums[1])
    if len(nums) == 3:
        return max(0, nums[0] * 3600 + nums[1] * 60 + nums[2])
    return 0


def clean_html_title(title: str) -> str:
    no_tags = re.sub(r"<[^>]+>", "", title or "")
    return html.unescape(no_tags).strip()


def norm_text(text: str) -> str:
    cleaned = clean_html_title(text).lower()
    return re.sub(r"[^\w]|_", "", cleaned)


def compute_title_similarity(target_raw: str, vid_title_raw: str) -> float:
    """Compute token/bigram title similarity without single-letter unigram false positives."""
    clean_target = clean_html_title(target_raw)
    clean_vid = clean_html_title(vid_title_raw)
    vid_norm = norm_text(clean_vid)
    vid_words = set(re.findall(r"[a-z0-9]{2,}", clean_vid.lower()))
    target_words = re.findall(r"[a-z0-9]{2,}", clean_target.lower())
    target_cjk = "".join(
        re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", clean_target)
    )

    if target_cjk:
        cjk_units = (
            [target_cjk[i : i + 2] for i in range(len(target_cjk) - 1)]
            if len(target_cjk) >= 2
            else [target_cjk]
        )
        matched = sum(1 for u in cjk_units if u in vid_norm) + sum(
            1
            for w in target_words
            if (w in vid_words) or (len(w) >= 4 and w in vid_norm)
        )
        total = len(cjk_units) + len(target_words)
        return matched / max(total, 1)

    if target_words:
        matched = sum(
            1
            for w in target_words
            if (w in vid_words) or (len(w) >= 4 and w in vid_norm)
        )
        return matched / len(target_words)

    norm_t = norm_text(clean_target)
    return 1.0 if norm_t and norm_t in vid_norm else 0.0


def has_keyword(text_lower: str, kw: str, word_boundary: bool) -> bool:
    if not word_boundary:
        return kw in text_lower
    pattern = rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])"
    return bool(re.search(pattern, text_lower))


def split_artists(raw_artists: str) -> tuple[list[str], list[str]]:
    """Return (valid_artists, all_match_tokens) handling bilingual joined names."""
    parts = [p.strip() for p in re.split(r"[/、,&]+", raw_artists or "") if p.strip()]
    valid_artists: list[str] = []
    match_tokens: list[str] = []

    for artist in parts:
        if artist.lower() in GENERIC_ARTISTS:
            continue
        valid_artists.append(artist)
        norm_full = norm_text(artist)
        if norm_full:
            match_tokens.append(norm_full)

        cjk_runs = re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]{2,}", artist)
        latin_runs = re.findall(r"[a-zA-Z]{2,}", artist)
        for sub in cjk_runs + latin_runs:
            sub_norm = norm_text(sub)
            if sub_norm and sub_norm not in match_tokens:
                match_tokens.append(sub_norm)

    return valid_artists, match_tokens


def extract_query_parts(track: dict[str, Any]) -> dict[str, Any]:
    """Parse Kugou track metadata into normalized intent flags and search queries."""
    raw_title = (track.get("title") or "").strip()
    raw_artists = (track.get("artists") or "").strip()
    language = (track.get("language") or "").strip()
    combined_lower = f"{raw_title} {raw_artists}".lower()

    want_live = bool(re.search(r"\blive\b|现场", combined_lower))
    want_cover = bool(re.search(r"\bcover\b|翻唱", combined_lower))
    want_dj = bool(re.search(r"\bdj\b|\bremix\b", combined_lower))
    want_instrumental = bool(
        language == "纯音乐"
        or re.search(r"纯音乐|伴奏|钢琴版|吉他版|\binstrumental\b", combined_lower)
    )
    want_clip = bool(re.search(r"片段|\d+\s*秒", combined_lower))

    parens = re.findall(r"[（(]([^()（）]*)[)）]", raw_title)
    alt_titles: list[str] = []
    for p_text in parens:
        p_clean = p_text.strip()
        if not p_clean:
            continue
        ot_match = re.match(r"^(?:ot|原曲)\s*[:：]\s*(.+)$", p_clean, flags=re.IGNORECASE)
        if ot_match:
            candidate = ot_match.group(1).strip()
            if candidate:
                alt_titles.append(candidate)
            continue
        is_noise = any(
            re.search(pat, p_clean, flags=re.IGNORECASE) for pat in NOISE_PAREN_PATTERNS
        )
        if not is_noise and len(norm_text(p_clean)) >= 2:
            alt_titles.append(p_clean)

    core_title = re.sub(r"\s*[（(][^()（）]*[)）]", "", raw_title).strip()
    if not core_title:
        core_title = raw_title

    alt_title = alt_titles[0] if alt_titles else ""
    valid_artists, artist_tokens = split_artists(raw_artists)
    primary_artist = valid_artists[0] if valid_artists else ""

    cjk_artist = ""
    if primary_artist:
        cjk_hits = re.findall(r"[\u4e00-\u9fff]{2,}", primary_artist)
        latin_hits = re.findall(r"[a-zA-Z]{2,}", primary_artist)
        if cjk_hits and latin_hits:
            cjk_artist = cjk_hits[0]

    queries: list[str] = []

    def add_query(q: str) -> None:
        q_clean = re.sub(r"\s+", " ", q).strip()
        if q_clean and q_clean not in queries:
            queries.append(q_clean)

    if primary_artist:
        if want_live:
            add_query(f"{primary_artist} {core_title} Live")
            add_query(f"{primary_artist} {core_title}")
            if cjk_artist:
                add_query(f"{cjk_artist} {core_title} Live")
        else:
            add_query(f"{primary_artist} {core_title}")
            if cjk_artist:
                add_query(f"{cjk_artist} {core_title}")
            if alt_title and norm_text(alt_title) != norm_text(core_title):
                add_query(f"{primary_artist} {alt_title}")
            add_query(core_title)
    else:
        if want_live:
            add_query(f"{core_title} Live")
        add_query(core_title)
        if alt_title and norm_text(alt_title) != norm_text(core_title):
            add_query(alt_title)

    return {
        "raw_title": raw_title,
        "core_title": core_title,
        "alt_title": alt_title,
        "valid_artists": valid_artists,
        "artist_tokens": artist_tokens,
        "primary_artist": primary_artist,
        "want_live": want_live,
        "want_cover": want_cover,
        "want_dj": want_dj,
        "want_instrumental": want_instrumental,
        "want_clip": want_clip,
        "queries": queries,
    }


def score_candidate(
    track: dict[str, Any], item: dict[str, Any], qparts: dict[str, Any] | None = None
) -> tuple[float, list[str]]:
    """Score a Bilibili search result item against a Kugou track."""
    if qparts is None:
        qparts = extract_query_parts(track)

    reasons: list[str] = []
    score = 0.0

    vid_title_raw = clean_html_title(item.get("title") or "")
    vid_title_lower = vid_title_raw.lower()
    vid_author_norm = norm_text(item.get("author") or "")
    vid_title_norm = norm_text(vid_title_raw)
    vid_sec = parse_duration(item.get("duration"))
    track_sec = int(track.get("duration_sec") or 0)
    play_count = int(item.get("play") or 0)
    typename = (item.get("typename") or "").strip()

    norm_core = norm_text(qparts["core_title"])
    norm_alt = norm_text(qparts["alt_title"])
    stem_raw = re.split(r"[～~—:：]", qparts["core_title"])[0].strip()
    norm_stem = norm_text(stem_raw) if len(norm_text(stem_raw)) >= 2 else ""

    if norm_core and norm_core in vid_title_norm:
        score += 45.0
        reasons.append("title_exact(+45)")
    elif norm_alt and len(norm_alt) >= 2 and norm_alt in vid_title_norm:
        score += 35.0
        reasons.append("alt_title_exact(+35)")
    elif norm_stem and len(norm_stem) >= 3 and norm_stem in vid_title_norm:
        score += 35.0
        reasons.append("title_stem(+35)")
    else:
        ratio = compute_title_similarity(
            qparts["core_title"] or qparts["raw_title"], vid_title_raw
        )
        pts = round(30.0 * ratio, 1)
        score += pts
        reasons.append(f"title_overlap({ratio:.2f}:+{pts})")
        if ratio < 0.65:
            score -= 40.0
            reasons.append("title_mismatch(-40)")

    artist_tokens = qparts["artist_tokens"]
    if artist_tokens:
        matched_artist = any(
            tok in vid_title_norm or tok in vid_author_norm for tok in artist_tokens
        )
        if matched_artist:
            score += 25.0
            reasons.append("artist_match(+25)")
        else:
            score -= 15.0
            reasons.append("artist_miss(-15)")

    if track_sec > 0 and vid_sec > 0:
        diff = abs(vid_sec - track_sec)
        if diff <= 5:
            score += 40.0
            reasons.append(f"dur_exact_{diff}s(+40)")
        elif diff <= 15:
            score += 30.0
            reasons.append(f"dur_close_{diff}s(+30)")
        elif diff <= 30:
            score += 18.0
            reasons.append(f"dur_near_{diff}s(+18)")
        elif diff <= 60:
            score += 5.0
            reasons.append(f"dur_ok_{diff}s(+5)")
        elif vid_sec > max(track_sec * 2.5, 600):
            score -= 55.0
            reasons.append(f"dur_too_long_{vid_sec}s(-55)")
        elif track_sec >= 90 and vid_sec < 60:
            score -= 45.0
            reasons.append(f"dur_too_short_{vid_sec}s(-45)")
        elif diff > 180:
            score -= 35.0
            reasons.append(f"dur_far_{diff}s(-35)")

    if typename in GOOD_TYPENAMES:
        score += 10.0
        reasons.append(f"cat_{typename}(+10)")
    elif typename == "音乐现场":
        pts = 15.0 if qparts["want_live"] else 4.0
        score += pts
        reasons.append(f"cat_音乐现场(+{int(pts)})")
    elif typename == "翻唱":
        if qparts["want_cover"]:
            score += 8.0
            reasons.append("cat_翻唱(+8)")
        else:
            score -= 25.0
            reasons.append("cat_翻唱(-25)")
    elif typename in BAD_TYPENAMES:
        score -= 35.0
        reasons.append(f"cat_{typename}(-35)")

    pos_pts = 0.0
    for kw, wb in POSITIVE_TITLE_KEYWORDS:
        if has_keyword(vid_title_lower, kw, wb):
            pos_pts += 6.0
            if pos_pts >= 18.0:
                pos_pts = 18.0
                break
    if pos_pts > 0:
        score += pos_pts
        reasons.append(f"kw_pos(+{int(pos_pts)})")

    vid_has_live = (
        has_keyword(vid_title_lower, "live", True)
        or has_keyword(vid_title_lower, "concert", True)
        or ("现场" in vid_title_lower)
        or ("演唱会" in vid_title_lower)
    )
    if qparts["want_live"] and vid_has_live:
        score += 15.0
        reasons.append("live_match(+15)")
    elif (not qparts["want_live"]) and vid_has_live and ("live" not in qparts["core_title"].lower()):
        score -= 6.0
        reasons.append("live_penalty(-6)")

    neg_pts = 0.0
    neg_hits: list[str] = []
    raw_title_lower = qparts["raw_title"].lower()
    for kw, wb, guard in NEGATIVE_TITLE_KEYWORDS:
        if guard == "cover" and qparts["want_cover"]:
            continue
        if guard == "instrumental" and qparts["want_instrumental"]:
            continue
        if guard == "dj" and qparts["want_dj"]:
            continue
        if guard == "clip" and qparts["want_clip"]:
            continue
        if kw in raw_title_lower:
            continue
        if has_keyword(vid_title_lower, kw, wb):
            neg_pts += 22.0
            neg_hits.append(kw)
            if neg_pts >= 60.0:
                neg_pts = 60.0
                break
    if neg_pts > 0:
        score -= neg_pts
        reasons.append(f"kw_neg_{'+'.join(neg_hits)}(-{int(neg_pts)})")

    pop_pts = round(min(18.0, math.log10(max(play_count, 1)) * 2.8), 1)
    score += pop_pts
    reasons.append(f"pop(+{pop_pts})")

    return round(score, 2), reasons


class BiliClient:
    """Thin Bilibili Web API client with QR/Cookie auth, buvid3/4, WBI signing, and favlist ops."""

    def __init__(self, auth_path: Path) -> None:
        self.auth_path = auth_path
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": DEFAULT_USER_AGENT,
                "Referer": "https://www.bilibili.com/",
                "Origin": "https://www.bilibili.com",
            }
        )
        self.mid: int | None = None
        self.uname: str = ""
        self._wbi_mixin_key: str = ""
        self._wbi_fetched_at: float = 0.0
        self.load_auth()

    def cookie_dict(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for c in self.session.cookies:
            if c.value is not None:
                out[c.name] = c.value
        return out

    def set_cookie(self, name: str, value: str) -> None:
        self.session.cookies.set(name, value, domain=".bilibili.com", path="/")

    def load_auth(self) -> None:
        if not self.auth_path.exists():
            return
        try:
            data = json.loads(self.auth_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[warn] Could not read auth file {self.auth_path}: {exc}", file=sys.stderr)
            return
        for k, v in (data.get("cookies") or {}).items():
            if v:
                self.set_cookie(k, str(v))
        if data.get("mid"):
            self.mid = int(data["mid"])
        self.uname = str(data.get("uname") or "")

    def save_auth(self) -> None:
        payload = {
            "mid": self.mid,
            "uname": self.uname,
            "updated_at": now_iso(),
            "cookies": self.cookie_dict(),
        }
        atomic_write_json(self.auth_path, payload)

    def ensure_buvid(self, force: bool = False) -> None:
        cookies = self.cookie_dict()
        if not force and cookies.get("buvid3") and cookies.get("buvid4"):
            return
        resp = self.session.get(
            "https://api.bilibili.com/x/frontend/finger/spi", timeout=15
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") == 0 and isinstance(payload.get("data"), dict):
            b3 = payload["data"].get("b_3")
            b4 = payload["data"].get("b_4")
            if b3:
                self.set_cookie("buvid3", b3)
            if b4:
                self.set_cookie("buvid4", b4)

    def _fetch_nav(self) -> dict[str, Any]:
        resp = self.session.get(
            "https://api.bilibili.com/x/web-interface/nav", timeout=15
        )
        resp.raise_for_status()
        return resp.json()

    def verify_login(self) -> tuple[bool, int | None, str, dict[str, Any]]:
        payload = self._fetch_nav()
        data = payload.get("data") or {}
        is_login = bool(data.get("isLogin"))
        mid = int(data["mid"]) if data.get("mid") else None
        uname = str(data.get("uname") or "")
        if is_login and mid:
            self.mid = mid
            self.uname = uname
        return is_login, mid, uname, payload

    def ensure_wbi_keys(self, force: bool = False) -> str:
        if (
            not force
            and self._wbi_mixin_key
            and (time.time() - self._wbi_fetched_at) < 1800
        ):
            return self._wbi_mixin_key

        payload = self._fetch_nav()
        wbi_img = (payload.get("data") or {}).get("wbi_img") or {}
        img_url = wbi_img.get("img_url") or ""
        sub_url = wbi_img.get("sub_url") or ""
        img_key = img_url.rsplit("/", 1)[-1].split(".")[0]
        sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0]
        if not img_key or not sub_key:
            raise RuntimeError("Failed to obtain WBI keys from Bilibili nav API.")

        raw_key = img_key + sub_key
        self._wbi_mixin_key = "".join(raw_key[i] for i in MIXIN_KEY_ENC_TAB)[:32]
        self._wbi_fetched_at = time.time()
        return self._wbi_mixin_key

    def wbi_sign(self, params: dict[str, Any]) -> str:
        mixin_key = self.ensure_wbi_keys()
        cleaned = {
            k: "".join(c for c in str(v) if c not in "!'()*")
            for k, v in params.items()
        }
        cleaned["wts"] = str(int(time.time()))
        query = urllib.parse.urlencode(
            sorted(cleaned.items()), quote_via=urllib.parse.quote
        )
        cleaned["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
        return urllib.parse.urlencode(
            sorted(cleaned.items()), quote_via=urllib.parse.quote
        )

    @staticmethod
    def _print_terminal_qr(url: str, png_path: Path) -> None:
        if qrcode is None:
            print("[info] qrcode 库未安装，无法生成二维码图片。")
            return
        qr = qrcode.QRCode(border=2)
        qr.add_data(url)
        qr.make(fit=True)

        img = qr.make_image(fill_color="black", back_color="white")
        png_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(png_path)

        matrix = qr.get_matrix()
        print("\n请使用手机 B站 App 扫描下方二维码（或扫描已弹出的图片）：\n")
        for r in range(0, len(matrix), 2):
            line_chars: list[str] = []
            for c in range(len(matrix[r])):
                top = matrix[r][c]
                bot = matrix[r + 1][c] if r + 1 < len(matrix) else False
                if top and bot:
                    line_chars.append("█")
                elif top and not bot:
                    line_chars.append("▀")
                elif (not top) and bot:
                    line_chars.append("▄")
                else:
                    line_chars.append(" ")
            print("  " + "".join(line_chars))
        print("")

    def qr_login(
        self, qr_png_path: Path, open_image: bool = True, timeout_sec: int = 180
    ) -> tuple[int, str]:
        self.ensure_buvid()
        gen_resp = self.session.get(
            "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
            timeout=15,
        )
        gen_resp.raise_for_status()
        gen_json = gen_resp.json()
        if gen_json.get("code") != 0:
            raise RuntimeError(f"获取二维码失败: {gen_json}")

        qr_url = gen_json["data"]["url"]
        qrcode_key = gen_json["data"]["qrcode_key"]

        self._print_terminal_qr(qr_url, qr_png_path)
        print(f"二维码图片已保存: {qr_png_path}")
        print(f"登录链接（备用）: {qr_url}")

        if open_image and qr_png_path.exists() and os.name == "nt":
            try:
                os.startfile(str(qr_png_path))
            except Exception as exc:
                print(f"[warn] 自动打开图片失败，请手动打开上方路径: {exc}")

        deadline = time.time() + timeout_sec
        scanned_notified = False
        while time.time() < deadline:
            poll_resp = self.session.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                params={"qrcode_key": qrcode_key},
                timeout=15,
            )
            poll_resp.raise_for_status()
            poll_json = poll_resp.json()
            if poll_json.get("code") != 0:
                raise RuntimeError(f"轮询登录状态异常: {poll_json}")

            data = poll_json.get("data") or {}
            status_code = data.get("code")

            if status_code == 86101:
                pass
            elif status_code == 86090:
                if not scanned_notified:
                    print("已扫码，请在手机端点击确认登录...")
                    scanned_notified = True
            elif status_code == 86038:
                raise RuntimeError("二维码已过期，请重新运行 login 命令。")
            elif status_code == 0:
                redirect_url = data.get("url") or ""
                if redirect_url:
                    parsed = urllib.parse.urlparse(redirect_url)
                    qs = urllib.parse.parse_qs(parsed.query)
                    for key in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5"):
                        if qs.get(key) and qs[key][0]:
                            self.set_cookie(key, qs[key][0])

                self.ensure_buvid()
                is_login, mid, uname, _ = self.verify_login()
                if not is_login or not mid:
                    raise RuntimeError("扫码返回成功，但验证登录态失败，请重试。")
                self.save_auth()
                print(f"登录成功！用户：{uname} (UID: {mid})，凭据已保存至 {self.auth_path}")
                return mid, uname
            else:
                raise RuntimeError(f"未知扫码状态 {status_code}: {data.get('message')}")

            time.sleep(2.0)

        raise TimeoutError(f"等待扫码超时（{timeout_sec} 秒），请重试。")

    def cookie_login(self, cookie_str: str) -> tuple[int, str]:
        raw = cookie_str.strip()
        if not raw:
            raise ValueError("Cookie 字符串不能为空。")
        for pair in raw.split(";"):
            pair = pair.strip()
            if "=" not in pair:
                continue
            k, v = pair.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k:
                self.set_cookie(k, v)

        cookies = self.cookie_dict()
        if not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
            raise ValueError("Cookie 中缺少必要的 SESSDATA 或 bili_jct 字段。")

        self.ensure_buvid()
        is_login, mid, uname, _ = self.verify_login()
        if not is_login or not mid:
            raise RuntimeError("Cookie 验证失败（未登录状态），请检查 SESSDATA 是否有效。")

        self.save_auth()
        print(f"Cookie 登录成功！用户：{uname} (UID: {mid})，凭据已保存至 {self.auth_path}")
        return mid, uname

    def require_auth(self) -> tuple[int, str]:
        cookies = self.cookie_dict()
        if not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
            raise RuntimeError(
                f"未找到有效 B 站登录信息（{self.auth_path}）。请先运行: python bili_sync.py login"
            )
        if not self.mid:
            is_login, mid, _, _ = self.verify_login()
            if not is_login or not mid:
                raise RuntimeError("B 站登录态已失效，请重新运行 login 命令。")
            self.save_auth()
        assert self.mid is not None
        return self.mid, cookies["bili_jct"]

    def search_videos(
        self, keyword: str, page_size: int = 15
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        self.ensure_buvid()
        backoffs = [5.0, 15.0, 30.0]
        last_err: Exception | None = None

        for attempt in range(4):
            try:
                qs = self.wbi_sign(
                    {
                        "search_type": "video",
                        "keyword": keyword,
                        "page": 1,
                        "page_size": page_size,
                    }
                )
                url = f"https://api.bilibili.com/x/web-interface/wbi/search/type?{qs}"
                resp = self.session.get(
                    url,
                    headers={"Referer": "https://search.bilibili.com/"},
                    timeout=15,
                )
                if resp.status_code == 412:
                    raise RuntimeError("HTTP 412 risk control")
                resp.raise_for_status()
                payload = resp.json()
                code = payload.get("code")
                if code in (-412, -352):
                    raise RuntimeError(f"Bilibili risk control code={code}: {payload.get('message')}")
                if code != 0:
                    raise RuntimeError(f"Bilibili search API error code={code}: {payload.get('message')}")
                items = (payload.get("data") or {}).get("result") or []
                return items, payload
            except Exception as exc:
                last_err = exc
                if attempt < len(backoffs):
                    wait_s = backoffs[attempt]
                    print(
                        f"[warn] 搜索 '{keyword}' 触发异常 ({exc})，{wait_s:.0f}s 后刷新指纹重试...",
                        file=sys.stderr,
                    )
                    time.sleep(wait_s)
                    try:
                        self.ensure_buvid(force=True)
                        self.ensure_wbi_keys(force=True)
                    except Exception:
                        pass
                else:
                    break

        raise RuntimeError(f"搜索失败 ({keyword}): {last_err}")

    def list_folders(self) -> list[dict[str, Any]]:
        mid, _ = self.require_auth()
        resp = self.session.get(
            "https://api.bilibili.com/x/v3/fav/folder/created/list-all",
            params={"up_mid": mid},
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"获取收藏夹列表失败: {payload}")
        return (payload.get("data") or {}).get("list") or []

    def create_folder(
        self, title: str, intro: str = "", privacy: int = 0
    ) -> dict[str, Any]:
        _, csrf = self.require_auth()
        resp = self.session.post(
            "https://api.bilibili.com/x/v3/fav/folder/add",
            data={
                "title": title,
                "intro": intro,
                "privacy": str(privacy),
                "csrf": csrf,
            },
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"创建收藏夹失败: {payload}")
        return payload.get("data") or {}

    def get_folder_aids(self, media_id: int) -> set[int]:
        self.require_auth()
        resp = self.session.get(
            "https://api.bilibili.com/x/v3/fav/resource/ids",
            params={"media_id": str(media_id)},
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"获取收藏夹已有视频 ID 失败: {payload}")
        aids: set[int] = set()
        for item in payload.get("data") or []:
            if isinstance(item, dict) and item.get("id") is not None:
                aids.add(int(item["id"]))
            elif isinstance(item, int):
                aids.add(item)
        return aids

    def add_to_folder(self, aid: int, media_id: int) -> dict[str, Any]:
        _, csrf = self.require_auth()
        resp = self.session.post(
            "https://api.bilibili.com/x/v3/fav/resource/deal",
            data={
                "rid": str(aid),
                "type": "2",
                "add_media_ids": str(media_id),
                "del_media_ids": "",
                "platform": "web",
                "csrf": csrf,
            },
            timeout=15,
        )
        if resp.status_code == 412:
            return {"code": -412, "message": "HTTP 412 Precondition Failed"}
        resp.raise_for_status()
        return resp.json()

def match_single_track(
    client: BiliClient,
    track: dict[str, Any],
    min_score: float = 25.0,
    page_size: int = 15,
) -> dict[str, Any]:
    """Search Bilibili for one track and return the highest-scoring candidate record."""
    qparts = extract_query_parts(track)
    queries = qparts["queries"]
    candidates_by_aid: dict[int, tuple[float, list[str], dict[str, Any], str]] = {}
    used_queries: list[str] = []

    for idx, query in enumerate(queries):
        used_queries.append(query)
        items, _ = client.search_videos(query, page_size=page_size)
        for item in items:
            aid = item.get("aid")
            if not aid:
                continue
            aid_int = int(aid)
            sc, reasons = score_candidate(track, item, qparts=qparts)
            existing = candidates_by_aid.get(aid_int)
            if existing is None or sc > existing[0]:
                candidates_by_aid[aid_int] = (sc, reasons, item, query)

        best_so_far = max((v[0] for v in candidates_by_aid.values()), default=-999.0)
        if items and best_so_far >= 35.0:
            break
        if idx + 1 < len(queries):
            time.sleep(0.35)

    if not candidates_by_aid:
        return {
            "index": track.get("index"),
            "song_title": track.get("title", ""),
            "song_artists": track.get("artists", ""),
            "song_sec": int(track.get("duration_sec") or 0),
            "raw_name": track.get("raw_name", ""),
            "status": "unmatched",
            "score": -999.0,
            "bvid": "",
            "aid": None,
            "bilibili_title": "",
            "bilibili_author": "",
            "bilibili_sec": 0,
            "bilibili_play": 0,
            "bilibili_typename": "",
            "url": "",
            "search_query": " | ".join(used_queries),
            "reasons": ["no_results"],
        }

    best_score, best_reasons, best_item, best_query = max(
        candidates_by_aid.values(), key=lambda x: x[0]
    )
    if best_score >= min_score:
        status = "matched"
    elif best_score >= 0.0:
        status = "low_confidence"
    else:
        status = "unmatched"

    bvid = (best_item.get("bvid") or "").strip()
    aid = int(best_item["aid"])
    return {
        "index": track.get("index"),
        "song_title": track.get("title", ""),
        "song_artists": track.get("artists", ""),
        "song_sec": int(track.get("duration_sec") or 0),
        "raw_name": track.get("raw_name", ""),
        "status": status,
        "score": best_score,
        "bvid": bvid,
        "aid": aid,
        "bilibili_title": clean_html_title(best_item.get("title") or ""),
        "bilibili_author": (best_item.get("author") or "").strip(),
        "bilibili_sec": parse_duration(best_item.get("duration")),
        "bilibili_play": int(best_item.get("play") or 0),
        "bilibili_typename": (best_item.get("typename") or "").strip(),
        "url": f"https://www.bilibili.com/video/{bvid}" if bvid else f"https://www.bilibili.com/video/av{aid}",
        "search_query": best_query,
        "reasons": best_reasons,
    }


def export_preview_csv(csv_path: Path, results: list[dict[str, Any]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "index",
        "status",
        "score",
        "song_title",
        "song_artists",
        "song_sec",
        "bvid",
        "aid",
        "bilibili_title",
        "bilibili_author",
        "bilibili_sec",
        "bilibili_play",
        "bilibili_typename",
        "url",
        "search_query",
        "reasons",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in results:
            row = dict(r)
            row["reasons"] = "; ".join(r.get("reasons") or [])
            writer.writerow({k: row.get(k, "") for k in fields})


def save_match_outputs(
    out_path: Path,
    preview_csv: Path,
    playlist_name: str,
    source_playlist: Path,
    total_tracks: int,
    results_by_index: dict[int, dict[str, Any]],
    write_csv: bool = False,
) -> dict[str, int]:
    sorted_results = [results_by_index[k] for k in sorted(results_by_index.keys())]
    stats = {
        "total": total_tracks,
        "processed": len(sorted_results),
        "matched": sum(1 for r in sorted_results if r.get("status") == "matched"),
        "low_confidence": sum(
            1 for r in sorted_results if r.get("status") == "low_confidence"
        ),
        "unmatched": sum(1 for r in sorted_results if r.get("status") == "unmatched"),
    }
    atomic_write_json(
        out_path,
        {
            "playlist_name": playlist_name,
            "source_playlist": str(source_playlist),
            "updated_at": now_iso(),
            "stats": stats,
            "results": sorted_results,
        },
    )
    if write_csv:
        export_preview_csv(preview_csv, sorted_results)
    return stats


def cmd_login(args: argparse.Namespace) -> int:
    client = BiliClient(args.auth)
    if args.cookie:
        client.cookie_login(args.cookie)
    else:
        client.qr_login(
            args.qr_out,
            open_image=not args.no_open,
            timeout_sec=args.timeout,
        )
    return 0


def cmd_folders(args: argparse.Namespace) -> int:
    client = BiliClient(args.auth)
    if args.create:
        privacy = 1 if args.private else 0
        created = client.create_folder(args.create, intro=args.intro, privacy=privacy)
        print(
            f"已创建收藏夹: {created.get('title', args.create)} | media_id={created.get('id')} "
            f"(fid={created.get('fid')}, privacy={'私密' if privacy else '公开'})"
        )
    folders = client.list_folders()
    if not folders:
        print("当前账号下没有自建收藏夹。")
        return 0
    print(f"共找到 {len(folders)} 个自建收藏夹：")
    for f in folders:
        is_private = bool(int(f.get("attr") or 0) & 1)
        print(
            f"  - media_id={f.get('id')} | {f.get('title')} "
            f"({f.get('media_count', 0)} 个视频, {'私密' if is_private else '公开'})"
        )
    return 0


def cmd_match(args: argparse.Namespace) -> int:
    playlist_data = json.loads(args.playlist.read_text(encoding="utf-8"))
    tracks: list[dict[str, Any]] = playlist_data.get("tracks") or []
    playlist_name = playlist_data.get("playlist_name") or args.playlist.stem
    total_tracks = len(tracks)

    results_by_index: dict[int, dict[str, Any]] = {}
    if args.out.exists() and not args.force:
        existing_data = json.loads(args.out.read_text(encoding="utf-8"))
        for r in existing_data.get("results") or []:
            if r.get("index") is not None:
                results_by_index[int(r["index"])] = r

    start_idx = max(1, args.start)
    end_idx = args.end if args.end > 0 else total_tracks

    todo: list[dict[str, Any]] = []
    for t in tracks:
        idx = int(t["index"])
        if idx < start_idx or idx > end_idx:
            continue
        prev = results_by_index.get(idx)
        if prev is not None and not args.force:
            if not (args.retry_failed and prev.get("status") != "matched"):
                continue
        todo.append(t)

    if args.limit > 0:
        todo = todo[: args.limit]

    print(
        f"歌单《{playlist_name}》共 {total_tracks} 首；已缓存 {len(results_by_index)} 首，"
        f"本次待匹配 {len(todo)} 首。"
    )
    if not todo:
        stats = save_match_outputs(
            args.out,
            args.preview_csv,
            playlist_name,
            args.playlist,
            total_tracks,
            results_by_index,
            write_csv=True,
        )
        print(f"无需新增搜索，预览已刷新: {stats}")
        return 0

    client = BiliClient(args.auth)
    client.ensure_buvid()
    client.ensure_wbi_keys()

    interrupted = False
    consecutive_empty = 0
    recent_empty_tracks: list[dict[str, Any]] = []

    def probe_search() -> list[dict[str, Any]]:
        try:
            items, _ = client.search_videos("周杰伦 晴天", page_size=3)
            return items
        except Exception:
            return []

    try:
        for i, track in enumerate(todo, start=1):
            idx = int(track["index"])
            try:
                rec = match_single_track(client, track, min_score=args.min_score)
            except Exception as exc:
                print(f"[{idx}/{total_tracks}] 搜索异常，记录为未匹配: {exc}", file=sys.stderr)
                rec = {
                    "index": idx,
                    "song_title": track.get("title", ""),
                    "song_artists": track.get("artists", ""),
                    "song_sec": int(track.get("duration_sec") or 0),
                    "raw_name": track.get("raw_name", ""),
                    "status": "unmatched",
                    "score": -999.0,
                    "bvid": "",
                    "aid": None,
                    "bilibili_title": "",
                    "bilibili_author": "",
                    "bilibili_sec": 0,
                    "bilibili_play": 0,
                    "bilibili_typename": "",
                    "url": "",
                    "search_query": "",
                    "reasons": [f"error:{exc}"],
                }

            results_by_index[idx] = rec
            save_match_outputs(
                args.out,
                args.preview_csv,
                playlist_name,
                args.playlist,
                total_tracks,
                results_by_index,
                write_csv=False,
            )
            print(
                f"[{i}/{len(todo)} | #{idx}] {track.get('raw_name')} -> "
                f"[{rec['status']} {rec['score']}] {rec['bvid']} {rec['bilibili_title'][:42]}"
            )

            if rec.get("reasons") == ["no_results"]:
                consecutive_empty += 1
                recent_empty_tracks.append(track)
            else:
                consecutive_empty = 0
                recent_empty_tracks.clear()

            if consecutive_empty >= 3:
                probe_items = probe_search()
                if probe_items:
                    consecutive_empty = 0
                    recent_empty_tracks.clear()
                else:
                    for wait_s in (90.0, 180.0, 300.0, 480.0):
                        print(
                            f"[throttle] 检测到 B 站搜索静默限流（连续空结果且探针返回空），"
                            f"冷却 {int(wait_s)} 秒并刷新指纹..."
                        )
                        time.sleep(wait_s)
                        try:
                            client.ensure_buvid(force=True)
                            client.ensure_wbi_keys(force=True)
                        except Exception:
                            pass
                        probe_items = probe_search()
                        if probe_items:
                            break
                    if not probe_items:
                        print(
                            "[stop] 搜索静默限流仍未解除，已保存当前进度，稍后使用 --retry-failed 继续。"
                        )
                        break

                    print(f"[throttle] 搜索已恢复，正在重搜刚才受影响的 {len(recent_empty_tracks)} 首...")
                    for rt in recent_empty_tracks:
                        ridx = int(rt["index"])
                        try:
                            rrec = match_single_track(client, rt, min_score=args.min_score)
                        except Exception as exc:
                            print(f"[retry | #{ridx}] 搜索异常: {exc}", file=sys.stderr)
                            continue
                        results_by_index[ridx] = rrec
                        save_match_outputs(
                            args.out,
                            args.preview_csv,
                            playlist_name,
                            args.playlist,
                            total_tracks,
                            results_by_index,
                            write_csv=False,
                        )
                        print(
                            f"[retry | #{ridx}] {rt.get('raw_name')} -> "
                            f"[{rrec['status']} {rrec['score']}] {rrec['bvid']} {rrec['bilibili_title'][:42]}"
                        )
                        time.sleep(args.delay + random.uniform(0.0, 0.4))
                    consecutive_empty = 0
                    recent_empty_tracks.clear()

            if (
                args.batch_pause_every > 0
                and i < len(todo)
                and (i % args.batch_pause_every == 0)
            ):
                print(
                    f"[pause] 已搜索 {i}/{len(todo)} 首，主动冷却 {int(args.batch_pause_sec)} 秒并刷新指纹..."
                )
                time.sleep(args.batch_pause_sec)
                try:
                    client.ensure_buvid(force=True)
                    client.ensure_wbi_keys(force=True)
                except Exception:
                    pass
            elif i < len(todo) and args.delay > 0:
                time.sleep(args.delay + random.uniform(0.0, 0.5))
    except KeyboardInterrupt:
        interrupted = True
        print("\n收到中断信号，正在保存已完成进度和预览 CSV...")

    stats = save_match_outputs(
        args.out,
        args.preview_csv,
        playlist_name,
        args.playlist,
        total_tracks,
        results_by_index,
        write_csv=True,
    )
    print(f"匹配结果已保存 -> {args.out}")
    print(f"预览表格已保存 -> {args.preview_csv}")
    print(f"统计: {stats}")
    return 130 if interrupted else 0


def resolve_or_create_folder(
    client: BiliClient,
    title: str,
    privacy: int,
    existing_folders: list[dict[str, Any]],
) -> dict[str, Any]:
    for f in existing_folders:
        if (f.get("title") or "").strip() == title.strip():
            return f
    created = client.create_folder(title, intro="由酷狗歌单自动同步", privacy=privacy)
    folder = {
        "id": int(created["id"]),
        "fid": created.get("fid"),
        "title": created.get("title") or title,
        "media_count": int(created.get("media_count") or 0),
    }
    existing_folders.append(folder)
    return folder


def cmd_collect(args: argparse.Namespace) -> int:
    match_data = json.loads(args.matches.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = match_data.get("results") or []
    playlist_name = match_data.get("playlist_name") or "酷狗导入歌单"

    allowed_statuses = {"matched"}
    if args.include_low_confidence:
        allowed_statuses.add("low_confidence")

    candidates = [
        r
        for r in results
        if r.get("status") in allowed_statuses
        and float(r.get("score") or -999) >= args.min_score
        and r.get("aid")
    ]
    if args.reverse:
        candidates = list(reversed(candidates))

    state: dict[str, Any] = {"collected_aids": [], "collected_by_index": {}, "updated_at": ""}
    if args.state.exists():
        try:
            state = json.loads(args.state.read_text(encoding="utf-8"))
        except Exception:
            pass
    collected_aids_state: set[int] = {int(x) for x in (state.get("collected_aids") or [])}
    collected_by_index: dict[str, Any] = dict(state.get("collected_by_index") or {})

    if args.dry_run and not args.auth.exists():
        pending = [r for r in candidates if int(r["aid"]) not in collected_aids_state]
        if args.limit > 0:
            pending = pending[: args.limit]
        target_label = str(args.media_id) if args.media_id else (args.folder_name or playlist_name)
        print(
            f"[dry-run] 候选曲目 {len(candidates)} 首，本地状态未收藏 {len(pending)} 首，"
            f"目标收藏夹: {target_label}（未登录账号，未检查线上已有收藏）"
        )
        for r in pending[:10]:
            print(f"  #{r['index']} {r['bvid']} (aid={r['aid']}) {r['bilibili_title']}")
        return 0

    client = BiliClient(args.auth)
    client.require_auth()

    if not args.media_id and not args.folder_name:
        args.folder_name = playlist_name

    privacy = 1 if args.private else 0
    existing_folders = client.list_folders()

    if args.media_id:
        current_folder = None
        for f in existing_folders:
            if int(f["id"]) == args.media_id:
                current_folder = f
                break
        if current_folder is None:
            current_folder = {"id": args.media_id, "title": str(args.media_id), "media_count": 0}
        folder_base_name = current_folder.get("title") or str(args.media_id)
        allow_split = False
    else:
        folder_base_name = (args.folder_name or playlist_name).strip()
        current_folder = resolve_or_create_folder(
            client, folder_base_name, privacy, existing_folders
        )
        allow_split = args.auto_split

    part_num = 1
    current_media_id = int(current_folder["id"])
    folder_aids = client.get_folder_aids(current_media_id)
    current_count = max(int(current_folder.get("media_count") or 0), len(folder_aids))

    if allow_split and current_count >= args.max_per_folder:
        while current_count >= args.max_per_folder:
            part_num += 1
            split_name = f"{folder_base_name} ({part_num})"
            current_folder = resolve_or_create_folder(
                client, split_name, privacy, existing_folders
            )
            current_media_id = int(current_folder["id"])
            folder_aids = client.get_folder_aids(current_media_id)
            current_count = max(int(current_folder.get("media_count") or 0), len(folder_aids))

    pending = [
        r
        for r in candidates
        if int(r["aid"]) not in folder_aids and int(r["aid"]) not in collected_aids_state
    ]
    if args.limit > 0:
        pending = pending[: args.limit]

    print(
        f"目标收藏夹: {current_folder.get('title')} (media_id={current_media_id}, 当前 {current_count} 个)；"
        f"候选 {len(candidates)} 首，去重后待添加 {len(pending)} 首。"
    )

    if args.dry_run:
        for r in pending[:15]:
            print(f"  [dry-run] #{r['index']} {r['bvid']} (aid={r['aid']}) {r['bilibili_title']}")
        return 0

    added = 0
    skipped = 0
    failed = 0
    interrupted = False
    last_pause_added = 0

    def save_state() -> None:
        atomic_write_json(
            args.state,
            {
                "updated_at": now_iso(),
                "last_media_id": current_media_id,
                "collected_aids": sorted(collected_aids_state),
                "collected_by_index": collected_by_index,
            },
        )

    try:
        for i, r in enumerate(pending, start=1):
            aid = int(r["aid"])
            idx_key = str(r["index"])

            if allow_split and current_count >= args.max_per_folder:
                part_num += 1
                split_name = f"{folder_base_name} ({part_num})"
                current_folder = resolve_or_create_folder(
                    client, split_name, privacy, existing_folders
                )
                current_media_id = int(current_folder["id"])
                folder_aids = client.get_folder_aids(current_media_id)
                current_count = max(int(current_folder.get("media_count") or 0), len(folder_aids))
                print(f"已切换至分卷收藏夹: {split_name} (media_id={current_media_id})")

            if aid in folder_aids:
                skipped += 1
                collected_aids_state.add(aid)
                save_state()
                continue

            resp = client.add_to_folder(aid, current_media_id)
            code = resp.get("code")
            msg = str(resp.get("message") or "")

            if code in (-412, -509):
                for wait_s in (30.0, 60.0, 120.0):
                    print(f"[warn] 触发限频 ({code}: {msg})，等待 {int(wait_s)} 秒刷新指纹后重试...")
                    time.sleep(wait_s)
                    try:
                        client.ensure_buvid(force=True)
                    except Exception:
                        pass
                    resp = client.add_to_folder(aid, current_media_id)
                    code = resp.get("code")
                    msg = str(resp.get("message") or "")
                    if code not in (-412, -509):
                        break
            if code in (-412, -509):
                print(f"[stop] 连续退避后仍受 B 站限频 ({code}: {msg})，已保存当前进度，稍后重跑即可续传。")
                break

            if code == 11203 or "上限" in msg or "已满" in msg:
                if allow_split:
                    part_num += 1
                    split_name = f"{folder_base_name} ({part_num})"
                    current_folder = resolve_or_create_folder(
                        client, split_name, privacy, existing_folders
                    )
                    current_media_id = int(current_folder["id"])
                    folder_aids = client.get_folder_aids(current_media_id)
                    current_count = max(int(current_folder.get("media_count") or 0), len(folder_aids))
                    print(f"当前收藏夹已满，切换至: {split_name} (media_id={current_media_id})")
                    resp = client.add_to_folder(aid, current_media_id)
                    code = resp.get("code")
                    msg = str(resp.get("message") or "")
                else:
                    print(f"[stop] 收藏夹已满 ({code}: {msg})，停止写入。")
                    break

            if code in (-101, -111):
                print(f"[stop] 登录态或 CSRF 校验失败 ({code}: {msg})，请重新运行 login。")
                break

            if code == 0:
                added += 1
                current_count += 1
                folder_aids.add(aid)
                collected_aids_state.add(aid)
                collected_by_index[idx_key] = {
                    "bvid": r["bvid"],
                    "aid": aid,
                    "media_id": current_media_id,
                    "collected_at": now_iso(),
                }
                save_state()
                print(
                    f"[{i}/{len(pending)} | #{r['index']}] 已收藏 {r['bvid']} | {r['bilibili_title'][:42]}"
                )
            elif code in (11201, 11007) or "已经" in msg or "存在" in msg:
                skipped += 1
                folder_aids.add(aid)
                collected_aids_state.add(aid)
                save_state()
                print(f"[{i}/{len(pending)} | #{r['index']}] 已在收藏夹中，跳过 {r['bvid']}")
            else:
                failed += 1
                print(
                    f"[{i}/{len(pending)} | #{r['index']}] 收藏失败 ({code}: {msg}) {r['bvid']}",
                    file=sys.stderr,
                )

            if (
                args.batch_pause_every > 0
                and added > last_pause_added
                and (added % args.batch_pause_every == 0)
                and i < len(pending)
            ):
                last_pause_added = added
                print(
                    f"[pause] 已连续新增收藏 {added} 首，主动冷却 {int(args.batch_pause_sec)} 秒以防触发 HTTP 412..."
                )
                time.sleep(args.batch_pause_sec)
                try:
                    client.ensure_buvid(force=True)
                except Exception:
                    pass
            elif i < len(pending) and args.delay > 0:
                time.sleep(args.delay + random.uniform(0.0, 0.4))
    except KeyboardInterrupt:
        interrupted = True
        print("\n收到中断信号，正在保存进度...")
    finally:
        save_state()

    print(f"本次完成：新增收藏 {added}，跳过重复 {skipped}，失败 {failed}。状态已保存至 {args.state}")
    return 130 if interrupted else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Search Kugou tracks on Bilibili and sync them to a Bilibili favlist."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="登录 B 站（默认扫码登录，或传入 --cookie）")
    p_login.add_argument("--auth", type=Path, default=BASE_DIR / "bili_auth.json")
    p_login.add_argument("--cookie", default="", help="直接粘贴浏览器完整 Cookie 字符串")
    p_login.add_argument("--qr-out", type=Path, default=BASE_DIR / "bili_login_qr.png")
    p_login.add_argument("--no-open", action="store_true", help="不自动弹出二维码图片")
    p_login.add_argument("--timeout", type=int, default=180, help="扫码等待超时秒数")
    p_login.set_defaults(func=cmd_login)

    p_folders = sub.add_parser("folders", help="查看或新建 B 站收藏夹")
    p_folders.add_argument("--auth", type=Path, default=BASE_DIR / "bili_auth.json")
    p_folders.add_argument("--create", default="", help="新建收藏夹名称")
    p_folders.add_argument("--intro", default="", help="新建收藏夹简介")
    p_folders.add_argument("--private", action="store_true", help="新建为私密收藏夹")
    p_folders.set_defaults(func=cmd_folders)

    p_match = sub.add_parser("match", help="在 B 站搜索并智能匹配歌单曲目")
    p_match.add_argument("--auth", type=Path, default=BASE_DIR / "bili_auth.json")
    p_match.add_argument("--playlist", type=Path, default=BASE_DIR / "playlist.json")
    p_match.add_argument("--out", type=Path, default=BASE_DIR / "match_results.json")
    p_match.add_argument("--preview-csv", type=Path, default=BASE_DIR / "match_preview.csv")
    p_match.add_argument("--start", type=int, default=1, help="起始曲目序号 (1-based)")
    p_match.add_argument("--end", type=int, default=0, help="结束曲目序号 (0 表示全部)")
    p_match.add_argument("--limit", type=int, default=0, help="本次最多新搜索多少首 (0 表示不限)")
    p_match.add_argument("--delay", type=float, default=1.2, help="每首歌搜索基础间隔秒数")
    p_match.add_argument("--min-score", type=float, default=25.0, help="高置信匹配最低分")
    p_match.add_argument("--batch-pause-every", type=int, default=70, help="每连续搜索多少首后主动休息一次 (0 表示关闭)")
    p_match.add_argument("--batch-pause-sec", type=float, default=60.0, help="每批主动休息冷却秒数")
    p_match.add_argument("--retry-failed", action="store_true", help="重新搜索非 matched 的曲目")
    p_match.add_argument("--force", action="store_true", help="忽略缓存全部重新搜索")
    p_match.set_defaults(func=cmd_match)

    p_collect = sub.add_parser("collect", help="将匹配到的视频批量加入 B 站收藏夹")
    p_collect.add_argument("--auth", type=Path, default=BASE_DIR / "bili_auth.json")
    p_collect.add_argument("--matches", type=Path, default=BASE_DIR / "match_results.json")
    p_collect.add_argument("--state", type=Path, default=BASE_DIR / "collect_state.json")
    p_collect.add_argument("--media-id", type=int, default=0, help="指定已有收藏夹 media_id")
    p_collect.add_argument("--folder-name", default="", help="按名称查找或自动创建收藏夹")
    p_collect.add_argument("--private", action="store_true", help="自动创建时设为私密收藏夹")
    p_collect.add_argument(
        "--auto-split",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="超过上限时自动新建分卷收藏夹（默认开启）",
    )
    p_collect.add_argument("--max-per-folder", type=int, default=990, help="单收藏夹分卷阈值")
    p_collect.add_argument("--min-score", type=float, default=25.0, help="仅收藏达到该分数的结果")
    p_collect.add_argument(
        "--include-low-confidence",
        action="store_true",
        help="同时包含 low_confidence 曲目",
    )
    p_collect.add_argument(
        "--reverse",
        action="store_true",
        help="倒序添加（让第 1 首最终排在收藏夹最顶部）",
    )
    p_collect.add_argument("--limit", type=int, default=0, help="本次最多收藏多少首 (0 表示不限)")
    p_collect.add_argument("--delay", type=float, default=1.3, help="每次收藏操作间隔秒数")
    p_collect.add_argument("--batch-pause-every", type=int, default=60, help="每连续新增收藏多少首后主动休息一次 (0 表示关闭)")
    p_collect.add_argument("--batch-pause-sec", type=float, default=90.0, help="每批主动休息冷却秒数")
    p_collect.add_argument("--dry-run", action="store_true", help="只预览不实际写入收藏夹")
    p_collect.set_defaults(func=cmd_collect)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
