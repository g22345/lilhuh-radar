#!/usr/bin/env python3
"""Collect public multi-country YouTube/IG/TikTok stats for Lil Huh Radar.

Never logs into Instagram or TikTok from local IP. Reads optional local
Studio overrides from data/studio_overrides.json (gitignored).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CHANNELS_PATH = ROOT / "channels.json"
OVERRIDES_PATH = DATA_DIR / "studio_overrides.json"
IG_CACHE_PATH = DATA_DIR / "ig_public_cache.json"
SOCIAL_CACHE_PATH = DATA_DIR / "social_cache.json"
HISTORY_PATH = DATA_DIR / "history.json"
METRICS_PATH = DATA_DIR / "metrics.json"
YTDLP = "/Users/matthewlam/.local/bin/yt-dlp"
HKT = dt.timezone(dt.timedelta(hours=8))
MAX_VIDEOS_PER_CHANNEL = 15
MAX_HISTORY_POINTS = 500


def now_hkt() -> dt.datetime:
    return dt.datetime.now(HKT)


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def parse_compact_count(raw: str | None) -> int | None:
    if not raw:
        return None
    s = raw.strip().lower().replace(",", "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(thousand|million|billion|[kmb萬億])?", s, re.IGNORECASE)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or "").lower()
    mult = {
        "k": 1_000,
        "thousand": 1_000,
        "m": 1_000_000,
        "million": 1_000_000,
        "b": 1_000_000_000,
        "billion": 1_000_000_000,
        "萬": 10_000,
        "億": 100_000_000,
    }.get(unit, 1)
    return int(round(val * mult))


YT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def extract_subscribers_from_html(html: str) -> tuple[int, str]:
    patterns = [
        r'"accessibilityLabel":"([0-9.,KMB]+\s+subscribers?)[^"]*"',
        r'"subscriberCountText":\{"accessibility":\{"accessibilityData":\{"label":"([^"]+)"',
        r'"subscriberCountText":\{"simpleText":"([^"]+)"',
        r'"metadataParts":\[\{"text":\{"content":"([^"]*subscriber[^"]*)"',
        r'"content":"([0-9.,KMB]+\s+subscribers?)"',
    ]
    for pat in patterns:
        m = re.search(pat, html, re.IGNORECASE)
        if m:
            parsed = parse_compact_count(m.group(1))
            if parsed is not None:
                return parsed, "public_html"
    if re.search(r"No subscribers|0 subscribers", html, re.IGNORECASE):
        return 0, "public_html"
    return 0, "public_html_none_shown"


def _extract_json_after(html: str, pattern: str) -> dict[str, Any] | None:
    m = re.search(pattern, html)
    if not m:
        return None
    try:
        dec = json.JSONDecoder()
        obj, _ = dec.raw_decode(html[m.start(1) :])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _walk_shorts_lockups(obj: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        if "shortsLockupViewModel" in obj and isinstance(obj["shortsLockupViewModel"], dict):
            out.append(obj["shortsLockupViewModel"])
        for v in obj.values():
            _walk_shorts_lockups(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_shorts_lockups(v, out)


def fetch_yt_channel_shorts_html(
    channel_id: str,
    handle: str,
) -> tuple[int, str, list[dict[str, Any]], bool]:
    urls = [
        f"https://www.youtube.com/channel/{channel_id}/shorts?hl=en",
        f"https://www.youtube.com/{handle}/shorts?hl=en",
    ]
    last_subs = (0, "unavailable")
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=YT_HEADERS)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            print(f"[warn] shorts HTML fetch failed for {url}: {exc}", file=sys.stderr)
            continue

        subs, subs_src = extract_subscribers_from_html(html)
        if subs_src != "unavailable":
            last_subs = (subs, subs_src)

        data = _extract_json_after(html, r"var ytInitialData\s*=\s*(\{)")
        if not data:
            continue

        lockups: list[dict[str, Any]] = []
        _walk_shorts_lockups(data, lockups)
        seen: set[str] = set()
        seeds: list[dict[str, Any]] = []
        for vm in lockups:
            endpoint = (
                vm.get("onTap", {})
                .get("innertubeCommand", {})
                .get("reelWatchEndpoint", {})
            )
            vid = endpoint.get("videoId") or ""
            if not vid:
                eid = vm.get("entityId") or ""
                if eid.startswith("shorts-shelf-item-"):
                    vid = eid[len("shorts-shelf-item-") :]
            if not vid or vid in seen:
                continue
            seen.add(vid)

            a11y = vm.get("accessibilityText") or ""
            om = vm.get("overlayMetadata") or {}
            title = (om.get("primaryText") or {}).get("content") or ""
            if not title and a11y:
                title = re.sub(
                    r",\s*[0-9.,]+\s*(?:thousand|million|billion|[kmb])?\s*views?\s*-\s*play\s*short\s*$",
                    "",
                    a11y,
                    flags=re.IGNORECASE,
                ).strip()

            sec_text = (om.get("secondaryText") or {}).get("content") or ""
            compact_views = parse_compact_count(sec_text)
            if compact_views is None and a11y:
                mv = re.search(
                    r"([0-9.,]+\s*(?:thousand|million|billion|[kmb])?)\s*views?",
                    a11y,
                    re.IGNORECASE,
                )
                if mv:
                    compact_views = parse_compact_count(mv.group(1))
            if compact_views is None:
                compact_views = 0

            thumbs = (endpoint.get("thumbnail") or {}).get("thumbnails") or []
            thumb_url = (
                thumbs[0].get("url")
                if thumbs and isinstance(thumbs[0], dict) and thumbs[0].get("url")
                else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            )

            seeds.append(
                {
                    "id": vid,
                    "title": title,
                    "url": f"https://www.youtube.com/shorts/{vid}",
                    "compact_views": int(compact_views),
                    "thumbnail": thumb_url,
                }
            )
            if len(seeds) >= MAX_VIDEOS_PER_CHANNEL:
                break

        if subs_src == "public_html_none_shown":
            fb_subs, fb_src = fetch_yt_channel_subscribers(channel_id, handle)
            if fb_subs > 0:
                last_subs = (fb_subs, fb_src)
        return last_subs[0], last_subs[1], seeds, True

    return last_subs[0], last_subs[1], [], False


def _parse_clock_duration(raw: str | None) -> float:
    if not raw:
        return 0.0
    parts = [p.strip() for p in str(raw).strip().split(":") if p.strip().isdigit()]
    if not parts:
        return 0.0
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return float(total)


def _walk_long_videos(obj: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        if "lockupViewModel" in obj and isinstance(obj["lockupViewModel"], dict):
            lv = obj["lockupViewModel"]
            vid = str(lv.get("contentId") or "").strip()
            if vid:
                meta = (lv.get("metadata") or {}).get("lockupMetadataViewModel") or {}
                title = str((meta.get("title") or {}).get("content") or "").strip()
                rows = ((meta.get("metadata") or {}).get("contentMetadataViewModel") or {}).get("metadataRows") or []
                compact_views = 0
                for row in rows:
                    for part in row.get("metadataParts") or []:
                        lbl = str(part.get("accessibilityLabel") or "")
                        txt = str((part.get("text") or {}).get("content") or "")
                        if re.search(r"\bNo views?\b", lbl, re.IGNORECASE):
                            compact_views = 0
                            break
                        if re.search(r"views?", lbl, re.IGNORECASE) or (
                            part.get("leadingIcon", {}).get("name") == "PLAY_ARROW_OUTLINED"
                        ):
                            pv = parse_compact_count(txt)
                            if pv is not None:
                                compact_views = pv
                                break
                dur_s = 0.0
                img_vm = (lv.get("contentImage") or {}).get("thumbnailViewModel") or {}
                for ov in img_vm.get("overlays") or []:
                    badges = (ov.get("thumbnailBottomOverlayViewModel") or {}).get("badges") or []
                    for b in badges:
                        bt = str((b.get("thumbnailBadgeViewModel") or {}).get("text") or "").strip()
                        if ":" in bt:
                            dur_s = _parse_clock_duration(bt)
                            break
                sources = (img_vm.get("image") or {}).get("sources") or []
                thumb = (
                    sources[-1].get("url")
                    if sources and isinstance(sources[-1], dict) and sources[-1].get("url")
                    else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                )
                out.append(
                    {
                        "id": vid,
                        "title": title,
                        "url": f"https://www.youtube.com/watch?v={vid}",
                        "compact_views": int(compact_views),
                        "duration_s": dur_s,
                        "video_format": "long",
                        "thumbnail": thumb,
                    }
                )
        elif "videoRenderer" in obj and isinstance(obj["videoRenderer"], dict):
            vr = obj["videoRenderer"]
            vid = str(vr.get("videoId") or "").strip()
            if vid:
                t_runs = (vr.get("title") or {}).get("runs") or []
                title = str(t_runs[0].get("text") or (vr.get("title") or {}).get("simpleText") or "").strip()
                vc_txt = str(
                    (vr.get("viewCountText") or {}).get("simpleText")
                    or (vr.get("shortViewCountText") or {}).get("simpleText")
                    or ""
                )
                compact_views = parse_compact_count(re.sub(r"\s*views?\s*", "", vc_txt, flags=re.IGNORECASE)) or 0
                len_txt = str((vr.get("lengthText") or {}).get("simpleText") or "")
                thumbs = (vr.get("thumbnail") or {}).get("thumbnails") or []
                thumb = (
                    thumbs[-1].get("url")
                    if thumbs and isinstance(thumbs[-1], dict) and thumbs[-1].get("url")
                    else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                )
                out.append(
                    {
                        "id": vid,
                        "title": title,
                        "url": f"https://www.youtube.com/watch?v={vid}",
                        "compact_views": int(compact_views),
                        "duration_s": _parse_clock_duration(len_txt),
                        "video_format": "long",
                        "thumbnail": thumb,
                    }
                )
        for v in obj.values():
            _walk_long_videos(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_long_videos(v, out)


def fetch_yt_channel_videos_html(channel_id: str, handle: str) -> list[dict[str, Any]]:
    urls = [
        f"https://www.youtube.com/channel/{channel_id}/videos?hl=en",
        f"https://www.youtube.com/{handle}/videos?hl=en",
    ]
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=YT_HEADERS)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
        except Exception:
            continue
        data = _extract_json_after(html, r"var ytInitialData\s*=\s*(\{)")
        if not data:
            continue
        raw: list[dict[str, Any]] = []
        _walk_long_videos(data, raw)
        seen: set[str] = set()
        seeds: list[dict[str, Any]] = []
        for item in raw:
            vid = item["id"]
            if not vid or vid in seen:
                continue
            seen.add(vid)
            seeds.append(item)
            if len(seeds) >= 10:
                break
        if seeds:
            return seeds
        return []
    return []


def fetch_yt_video_detail_html(seed_item: dict[str, Any]) -> dict[str, Any] | None:
    vid = seed_item["id"]
    is_long = seed_item.get("video_format") == "long"
    url = f"https://www.youtube.com/watch?v={vid}&hl=en" if is_long else f"https://www.youtube.com/shorts/{vid}?hl=en"
    public_url = f"https://www.youtube.com/watch?v={vid}" if is_long else f"https://www.youtube.com/shorts/{vid}"
    try:
        req = urllib.request.Request(url, headers=YT_HEADERS)
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception as exc:
        print(f"[warn] video HTML fetch failed for {vid}: {exc}", file=sys.stderr)
        return None

    player = _extract_json_after(html, r"var ytInitialPlayerResponse\s*=\s*(\{)")
    vd = (player or {}).get("videoDetails") or {}
    mf = ((player or {}).get("microformat") or {}).get("playerMicroformatRenderer") or {}

    title = vd.get("title") or seed_item.get("title") or ""
    duration_s = round(float(vd.get("lengthSeconds") or seed_item.get("duration_s") or 0), 1)
    upload_date = ""
    timestamp = 0
    raw_date = mf.get("publishDate") or mf.get("uploadDate") or ""
    if raw_date:
        try:
            parsed_dt = dt.datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            timestamp = int(parsed_dt.timestamp())
            upload_date = parsed_dt.astimezone(HKT).strftime("%Y%m%d")
        except Exception:
            upload_date = re.sub(r"[^0-9]", "", raw_date)[:8]
    if timestamp == 0:
        md = re.search(r'"dateText"\s*:\s*\{"simpleText"\s*:\s*"([^"]+)"\}', html)
        if md:
            try:
                parsed_d = dt.datetime.strptime(md.group(1).strip(), "%b %d, %Y").replace(tzinfo=HKT)
                timestamp = int(parsed_d.timestamp())
                upload_date = parsed_d.strftime("%Y%m%d")
            except Exception:
                pass

    # Exact views priority: 1) viewCountFactoidRenderer, 2) videoViewCountRenderer, 3) videoDetails.viewCount, 4) seed compact_views
    views = 0
    mv_fact = re.search(
        r'"viewCountFactoidRenderer"\s*:\s*\{.{0,300}?"accessibilityText"\s*:\s*"([^"]+)"',
        html,
        re.IGNORECASE | re.DOTALL,
    )
    if mv_fact:
        atxt = mv_fact.group(1).strip()
        if re.search(r"\bno views?\b", atxt, re.IGNORECASE):
            views = 0
        else:
            mn = re.search(r"([0-9,]+)\s+views?", atxt, re.IGNORECASE)
            if mn:
                views = int(mn.group(1).replace(",", ""))
    if views == 0:
        msv = re.search(r'"videoViewCountRenderer"\s*:\s*\{.{0,250}?"simpleText"\s*:\s*"([0-9,]+)\s+views?"', html, re.IGNORECASE | re.DOTALL)
        if msv:
            views = int(msv.group(1).replace(",", ""))
    if views == 0:
        raw_vc = vd.get("viewCount")
        if raw_vc is not None and str(raw_vc).isdigit() and int(raw_vc) > 0:
            views = int(raw_vc)
    if views == 0:
        views = int(seed_item.get("compact_views") or 0)

    # Exact likes priority: 1) Likes factoidRenderer, 2) like a11y label, 3) video-scoped fallback
    likes = 0
    ml_fact = re.search(
        r'"factoidRenderer"\s*:\s*\{\s*"value"\s*:\s*\{\s*"simpleText"\s*:\s*"([^"]+)"\s*\}\s*,\s*"label"\s*:\s*\{\s*"simpleText"\s*:\s*"Likes"\s*\}',
        html,
        re.IGNORECASE,
    )
    if ml_fact:
        likes = parse_compact_count(ml_fact.group(1)) or 0
    else:
        ml = re.search(r"like this video along with ([0-9,]+) other", html, re.IGNORECASE)
        if ml:
            likes = int(ml.group(1).replace(",", ""))
        elif re.search(r'"accessibilityText"\s*:\s*"No likes"', html, re.IGNORECASE):
            likes = 0

    # Exact comments priority: 1) explicit commentCount.simpleText, 2) contextualInfo (only when views > 0 to avoid sidebar leaks on 0-view brand-new videos)
    comments = 0
    mc2 = re.search(r'"commentCount"\s*:\s*\{"simpleText"\s*:\s*"([^"]+)"', html)
    if mc2:
        comments = parse_compact_count(mc2.group(1)) or 0
    elif views > 0:
        mc_ctx = re.search(r'"contextualInfo"\s*:\s*\{"runs"\s*:\s*\[\s*\{\s*"text"\s*:\s*"([0-9.,KMB]+)"', html)
        if mc_ctx:
            comments = parse_compact_count(mc_ctx.group(1)) or 0
        else:
            all_vc = re.findall(r"View\s+([0-9,]+)\s+comments?", html, re.IGNORECASE)
            if all_vc:
                comments = int(all_vc[-1].replace(",", ""))

    return {
        "id": vid,
        "title": title,
        "url": public_url,
        "video_format": "long" if is_long else "short",
        "views": views,
        "likes": likes,
        "comments": comments,
        "duration_s": duration_s,
        "upload_date": upload_date,
        "timestamp": timestamp,
        "thumbnail": seed_item.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
    }


def fetch_yt_channel_subscribers(channel_id: str, handle: str) -> tuple[int, str]:
    urls = [
        f"https://www.youtube.com/channel/{channel_id}?hl=en",
        f"https://www.youtube.com/{handle}?hl=en",
    ]
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=YT_HEADERS)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            return extract_subscribers_from_html(html)
        except Exception:
            continue
    return 0, "unavailable"


def fetch_yt_short_ids(channel_id: str) -> list[str]:
    url = f"https://www.youtube.com/channel/{channel_id}/shorts"
    try:
        proc = subprocess.run(
            [
                YTDLP,
                "--flat-playlist",
                "--dump-json",
                "--no-warnings",
                "--playlist-end",
                str(MAX_VIDEOS_PER_CHANNEL),
                url,
            ],
            capture_output=True,
            text=True,
            timeout=40,
        )
    except Exception as exc:
        print(f"[warn] yt-dlp flat-playlist failed for {channel_id}: {exc}", file=sys.stderr)
        return []
    if proc.returncode != 0:
        # New channels with zero Shorts legitimately return empty / error message
        stderr_l = (proc.stderr or "").lower()
        if "does not have a shorts tab" in stderr_l or "this channel has no" in stderr_l:
            return []
        print(f"[info] no shorts yet or yt-dlp msg for {channel_id}: {proc.stderr.strip()[:160]}", file=sys.stderr)
        return []
    ids: list[str] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            vid = obj.get("id")
            if vid and vid not in ids:
                ids.append(vid)
        except json.JSONDecodeError:
            continue
    return ids


def fetch_yt_video_detail(video_id: str) -> dict[str, Any] | None:
    url = f"https://www.youtube.com/shorts/{video_id}"
    try:
        proc = subprocess.run(
            [YTDLP, "--skip-download", "--dump-json", "--no-warnings", url],
            capture_output=True,
            text=True,
            timeout=40,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        d = json.loads(proc.stdout.splitlines()[0])
        return {
            "id": video_id,
            "title": d.get("title") or "",
            "url": f"https://www.youtube.com/shorts/{video_id}",
            "views": int(d.get("view_count") or 0),
            "likes": int(d.get("like_count") or 0),
            "comments": int(d.get("comment_count") or 0),
            "duration_s": round(float(d.get("duration") or 0), 1),
            "upload_date": d.get("upload_date") or "",
            "timestamp": int(d.get("timestamp") or 0),
            "thumbnail": d.get("thumbnail") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        }
    except Exception as exc:
        print(f"[warn] video detail failed for {video_id}: {exc}", file=sys.stderr)
        return None


def match_concept(title: str, rules: list[dict[str, str]]) -> tuple[str, str]:
    t = title or ""
    for rule in rules:
        if re.search(rule["pattern"], t, re.IGNORECASE):
            return rule["key"], rule["label"]
    clean = re.sub(r"\s*#\S+", "", t).strip()
    return "misc_" + re.sub(r"[^a-z0-9]+", "_", clean.lower())[:28].strip("_"), clean[:36] or "未分類"


def compute_status(views: int, viewed_pct: float | None, apv_pct: float | None) -> tuple[str, str]:
    if viewed_pct is not None and apv_pct is not None and viewed_pct >= 65 and apv_pct >= 75:
        return "green", "爆款候選"
    if viewed_pct is not None and viewed_pct < 45:
        return "red", "開頭要改"
    if (viewed_pct is not None and viewed_pct >= 50) or (apv_pct is not None and apv_pct >= 50) or views >= 500:
        return "amber", "爬坡觀察"
    return "gray", "累積中"


def _fetch_yt_video_with_fallback(
    seed: dict[str, Any],
    prev_video_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    vid = seed["id"]
    item = fetch_yt_video_detail_html(seed)
    if item:
        prev = prev_video_by_id.get(vid)
        if prev:
            if item["views"] == 0 and int(prev.get("views") or 0) > 0:
                item["views"] = int(prev["views"])
            if item["likes"] == 0 and int(prev.get("likes") or 0) > 0:
                item["likes"] = int(prev["likes"])
            if item["comments"] == 0 and int(prev.get("comments") or 0) > 0:
                item["comments"] = int(prev["comments"])
            if not item["timestamp"] and int(prev.get("timestamp") or 0) > 0:
                item["timestamp"] = int(prev["timestamp"])
                item["upload_date"] = prev.get("upload_date") or item["upload_date"]
        return item

    yt_item = fetch_yt_video_detail(vid)
    if yt_item:
        return yt_item

    prev = prev_video_by_id.get(vid)
    if prev:
        print(f"[warn] using cached video stats for {vid}", file=sys.stderr)
        return {
            "id": vid,
            "title": prev.get("title") or seed.get("title") or "",
            "url": prev.get("url") or f"https://www.youtube.com/shorts/{vid}",
            "views": max(int(prev.get("views") or 0), int(seed.get("compact_views") or 0)),
            "likes": int(prev.get("likes") or 0),
            "comments": int(prev.get("comments") or 0),
            "duration_s": float(prev.get("duration_s") or 0),
            "upload_date": prev.get("upload_date") or "",
            "timestamp": int(prev.get("timestamp") or 0),
            "thumbnail": prev.get("thumbnail") or seed.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        }

    if seed.get("title") or seed.get("compact_views"):
        return {
            "id": vid,
            "title": seed.get("title") or "",
            "url": f"https://www.youtube.com/shorts/{vid}",
            "views": int(seed.get("compact_views") or 0),
            "likes": 0,
            "comments": 0,
            "duration_s": 0.0,
            "upload_date": "",
            "timestamp": 0,
            "thumbnail": seed.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        }
    return None


def collect_youtube_channel(
    ch: dict[str, Any],
    overrides: dict[str, Any],
    concept_rules: list[dict[str, str]],
    prev_ch: dict[str, Any] | None = None,
    prev_videos: list[dict[str, Any]] | None = None,
    prev_video_by_id: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cid = ch["channel_id"]
    prev_video_by_id = prev_video_by_id or {}
    prev_videos = prev_videos or []

    subs, subs_src, seeds, fetch_ok = fetch_yt_channel_shorts_html(cid, ch["handle"])
    for s in seeds:
        s.setdefault("video_format", "short")
    if not seeds and not fetch_ok:
        vid_ids = fetch_yt_short_ids(cid)
        seeds = [
            {
                "id": vid,
                "title": "",
                "url": f"https://www.youtube.com/shorts/{vid}",
                "video_format": "short",
                "compact_views": 0,
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            }
            for vid in vid_ids
        ]
        if subs_src == "unavailable":
            subs, subs_src = fetch_yt_channel_subscribers(cid, ch["handle"])

    # Also pull horizontal long-form videos from /videos (deduped against Shorts)
    long_seeds = fetch_yt_channel_videos_html(cid, ch["handle"])
    seen_ids = {s["id"] for s in seeds}
    for ls in long_seeds:
        if ls["id"] not in seen_ids:
            seen_ids.add(ls["id"])
            seeds.append(ls)

    if subs_src == "unavailable" and prev_ch and int(prev_ch.get("subscribers") or 0) > 0:
        subs = int(prev_ch["subscribers"])
        subs_src = "cached_fallback"
        print(f"[warn] preserving cached subscribers ({subs}) for {ch['handle']}", file=sys.stderr)

    videos: list[dict[str, Any]] = []
    if seeds:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(lambda s: _fetch_yt_video_with_fallback(s, prev_video_by_id), seeds))
        for item in results:
            if not item:
                continue
            ov = overrides.get(item["id"], {})
            viewed_pct = ov.get("viewed_pct")
            apv_pct = ov.get("apv_pct")
            views = item["views"]
            likes = item["likes"]
            like_rate = round((likes / views) * 100, 1) if views > 0 else 0.0
            st_key, st_label = compute_status(views, viewed_pct, apv_pct)
            c_key, c_label = match_concept(item["title"], concept_rules)
            videos.append(
                {
                    **item,
                    "channel_id_key": ch["id"],
                    "channel_name": ch["name"],
                    "market": ch["market"],
                    "flag": ch["flag"],
                    "platform": "youtube",
                    "matrix_col": f"{ch['market']}_YT",
                    "like_rate_pct": like_rate,
                    "viewed_pct": viewed_pct,
                    "apv_pct": apv_pct,
                    "studio_captured_at": ov.get("studio_captured_at"),
                    "status": st_key,
                    "status_label": st_label,
                    "concept_key": c_key,
                    "concept_label": c_label,
                }
            )

    collection_state = "ok" if videos else "awaiting_first_post"
    if not videos and prev_videos:
        videos = list(prev_videos)
        collection_state = "cached_fallback"
        print(
            f"[warn] fresh scrape returned 0 videos for {ch['handle']}; keeping {len(videos)} cached videos",
            file=sys.stderr,
        )

    videos.sort(key=lambda v: (v["timestamp"], v["views"]), reverse=True)
    total_views = sum(v["views"] for v in videos)
    total_likes = sum(v["likes"] for v in videos)
    total_comments = sum(v["comments"] for v in videos)
    viewed_vals = [v["viewed_pct"] for v in videos if v["viewed_pct"] is not None]
    apv_vals = [v["apv_pct"] for v in videos if v["apv_pct"] is not None]

    ch_summary = {
        **ch,
        "collection_state": collection_state,
        "subscribers": subs,
        "subscribers_source": subs_src,
        "total_views": total_views,
        "total_likes": total_likes,
        "total_comments": total_comments,
        "video_count": len(videos),
        "avg_viewed_pct": round(sum(viewed_vals) / len(viewed_vals), 1) if viewed_vals else None,
        "avg_apv_pct": round(sum(apv_vals) / len(apv_vals), 1) if apv_vals else None,
    }
    return ch_summary, videos


def collect_instagram_public(
    ch: dict[str, Any],
    concept_rules: list[dict[str, str]] | None = None,
    prev_ch: dict[str, Any] | None = None,
    prev_videos: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read-only IG collector. Uses local cache (never logs into US IG from local IP)."""
    concept_rules = concept_rules or []
    prev_videos = prev_videos or []
    cached = load_json(IG_CACHE_PATH, {}).get(ch["id"])
    if cached and isinstance(cached, dict):
        raw_vids = cached.get("videos", [])
        norm_vids: list[dict[str, Any]] = []
        for rv in raw_vids:
            if not isinstance(rv, dict) or not rv.get("id"):
                continue
            title = str(rv.get("title") or f"Instagram Reel {rv['id']}").strip()
            views = int(rv.get("views") or 0)
            likes = int(rv.get("likes") or 0)
            comments = int(rv.get("comments") or 0)
            ts = int(rv.get("timestamp") or int(now_hkt().timestamp()))
            like_rate = round((likes / views) * 100, 1) if views > 0 else 0.0
            st_key, st_label = compute_status(views, None, None)
            c_key, c_label = match_concept(title, concept_rules)
            norm_vids.append(
                {
                    "id": str(rv["id"]),
                    "title": title,
                    "url": str(rv.get("url") or f"https://www.instagram.com/reel/{rv['id']}/"),
                    "views": views,
                    "likes": likes,
                    "comments": comments,
                    "duration_s": rv.get("duration_s"),
                    "upload_date": str(rv.get("upload_date") or dt.datetime.fromtimestamp(ts, tz=HKT).strftime("%Y%m%d")),
                    "timestamp": ts,
                    "thumbnail": str(rv.get("thumbnail") or ""),
                    "source": cached.get("source", "public_cache"),
                    "channel_id_key": ch["id"],
                    "channel_name": ch["name"],
                    "market": ch["market"],
                    "flag": ch["flag"],
                    "platform": "instagram",
                    "matrix_col": f"{ch['market']}_IG",
                    "like_rate_pct": like_rate,
                    "viewed_pct": None,
                    "apv_pct": None,
                    "studio_captured_at": None,
                    "status": st_key,
                    "status_label": st_label,
                    "concept_key": c_key,
                    "concept_label": c_label,
                }
            )
        state = "ok" if norm_vids else "awaiting_first_post"
        if not norm_vids and prev_videos:
            norm_vids = list(prev_videos)
            state = "cached_fallback"
        norm_vids.sort(key=lambda v: (v["timestamp"], v["views"]), reverse=True)
        followers = int(cached.get("followers") or 0)
        if followers == 0 and prev_ch and int(prev_ch.get("subscribers") or 0) > 0:
            followers = int(prev_ch["subscribers"])
        return (
            {
                **ch,
                "collection_state": state,
                "subscribers": followers,
                "subscribers_source": cached.get("source", "public_cache"),
                "total_views": sum(v["views"] for v in norm_vids),
                "total_likes": sum(v["likes"] for v in norm_vids),
                "total_comments": sum(v["comments"] for v in norm_vids),
                "video_count": len(norm_vids),
                "avg_viewed_pct": None,
                "avg_apv_pct": None,
            },
            norm_vids,
        )

    if prev_videos:
        return (
            {
                **ch,
                "collection_state": "cached_fallback",
                "subscribers": int((prev_ch or {}).get("subscribers") or 0),
                "subscribers_source": "cached_fallback",
                "total_views": sum(int(v.get("views") or 0) for v in prev_videos),
                "total_likes": sum(int(v.get("likes") or 0) for v in prev_videos),
                "total_comments": sum(int(v.get("comments") or 0) for v in prev_videos),
                "video_count": len(prev_videos),
                "avg_viewed_pct": None,
                "avg_apv_pct": None,
            },
            list(prev_videos),
        )

    followers = 0
    note = ch.get("note", "公開只讀；暫無公開數據")
    state = "awaiting_first_post"
    try:
        req = urllib.request.Request(
            ch["url"],
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        m = re.search(r'"og:description"\s+content="([^"]+)"', html)
        if m:
            desc = m.group(1)
            mf = re.search(r"([0-9.,KMB]+)\s*Followers", desc, re.IGNORECASE)
            mp = re.search(r"([0-9.,KMB]+)\s*Posts", desc, re.IGNORECASE)
            if mf:
                followers = parse_compact_count(mf.group(1)) or 0
            if mp and (parse_compact_count(mp.group(1)) or 0) == 0:
                note = "已確認公開頁（0 則貼文；首條 Reel 預定 12/20 23:19 HKT）"
            else:
                note = "公開頁已連線；Reel 數據待首播後更新"
        else:
            note = "公開只讀保護中（首條 Reel 預定 12/20 23:19 HKT）"
    except (urllib.error.URLError, TimeoutError, Exception):
        note = "公開只讀保護中（唔會用本機香港 IP 登入 IG）"

    return (
        {
            **ch,
            "note": note,
            "collection_state": state,
            "subscribers": followers,
            "subscribers_source": "public_only",
            "total_views": 0,
            "total_likes": 0,
            "total_comments": 0,
            "video_count": 0,
            "avg_viewed_pct": None,
            "avg_apv_pct": None,
        },
        [],
    )


def _fetch_x_tweet_fxtwitter(handle_clean: str, tweet_id: str) -> dict[str, Any] | None:
    url = f"https://api.fxtwitter.com/{handle_clean}/status/{tweet_id}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    t = data.get("tweet")
    if not isinstance(t, dict) or not t.get("id"):
        return None
    raw_text = str(t.get("text") or "").strip()
    first_line = next((line.strip() for line in raw_text.splitlines() if line.strip()), f"X Post {tweet_id}")
    title = first_line[:80]
    videos_media = (t.get("media") or {}).get("videos") or []
    dur = videos_media[0].get("duration") if videos_media and isinstance(videos_media[0], dict) else None
    thumb = videos_media[0].get("thumbnail_url", "") if videos_media and isinstance(videos_media[0], dict) else ""
    ts = int(t.get("created_timestamp") or int(now_hkt().timestamp()))
    author = t.get("author") or {}
    return {
        "id": str(t["id"]),
        "title": title,
        "url": str(t.get("url") or f"https://x.com/{handle_clean}/status/{tweet_id}"),
        "views": int(t.get("views") or 0),
        "likes": int(t.get("likes") or 0),
        "comments": int(t.get("replies") or 0),
        "duration_s": float(dur) if dur is not None else None,
        "upload_date": dt.datetime.fromtimestamp(ts, tz=HKT).strftime("%Y%m%d"),
        "timestamp": ts,
        "thumbnail": str(thumb or ""),
        "source": "fxtwitter_api",
        "_author_followers": author.get("followers"),
    }


def collect_x_channel(
    ch: dict[str, Any],
    concept_rules: list[dict[str, str]],
    prev_ch: dict[str, Any] | None = None,
    prev_videos: list[dict[str, Any]] | None = None,
    prev_video_by_id: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read-only X collector combining cached tweet IDs + fxtwitter public JSON."""
    prev_videos = prev_videos or []
    prev_video_by_id = prev_video_by_id or {}
    social_cached = load_json(SOCIAL_CACHE_PATH, {}).get(ch["id"], {})
    if not isinstance(social_cached, dict):
        social_cached = {}

    handle_clean = str(ch.get("handle") or "").lstrip("@").strip()
    seen: set[str] = set()
    tweet_ids: list[str] = []
    for tid in [
        *(ch.get("seed_tweet_ids") or []),
        *(social_cached.get("tweet_ids") or []),
        *(v.get("id") for v in prev_videos),
    ]:
        s = str(tid or "").strip()
        if s and s not in seen:
            seen.add(s)
            tweet_ids.append(s)

    followers = int(social_cached.get("followers") or 0)
    followers_src = social_cached.get("source", "seed_only")
    videos: list[dict[str, Any]] = []

    if tweet_ids and handle_clean:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(lambda tid: (tid, _fetch_x_tweet_fxtwitter(handle_clean, tid)), tweet_ids))
        for tid, item in results:
            if item is None:
                prev_v = prev_video_by_id.get(tid)
                if prev_v:
                    videos.append(dict(prev_v))
                continue
            af = item.pop("_author_followers", None)
            if isinstance(af, (int, float)) and int(af) >= followers:
                followers = int(af)
                followers_src = "fxtwitter_api"
            views = item["views"]
            likes = item["likes"]
            like_rate = round((likes / views) * 100, 1) if views > 0 else 0.0
            st_key, st_label = compute_status(views, None, None)
            c_key, c_label = match_concept(item["title"], concept_rules)
            videos.append(
                {
                    **item,
                    "channel_id_key": ch["id"],
                    "channel_name": ch["name"],
                    "market": ch["market"],
                    "flag": ch["flag"],
                    "platform": "x",
                    "matrix_col": f"{ch['market']}_X",
                    "like_rate_pct": like_rate,
                    "viewed_pct": None,
                    "apv_pct": None,
                    "studio_captured_at": None,
                    "status": st_key,
                    "status_label": st_label,
                    "concept_key": c_key,
                    "concept_label": c_label,
                }
            )

    if not videos and prev_videos:
        videos = list(prev_videos)
    if followers == 0 and prev_ch and int(prev_ch.get("subscribers") or 0) > 0:
        followers = int(prev_ch["subscribers"])
        followers_src = "cached_fallback"

    videos.sort(key=lambda v: (v["timestamp"], v["views"]), reverse=True)
    return (
        {
            **ch,
            "collection_state": "ok" if videos else "awaiting_first_post",
            "subscribers": followers,
            "subscribers_source": followers_src,
            "total_views": sum(v["views"] for v in videos),
            "total_likes": sum(v["likes"] for v in videos),
            "total_comments": sum(v["comments"] for v in videos),
            "video_count": len(videos),
            "avg_viewed_pct": None,
            "avg_apv_pct": None,
        },
        videos,
    )


def build_concept_matrix(videos: list[dict[str, Any]], matrix_cols: list[dict[str, str]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for v in videos:
        ck = v["concept_key"]
        row = grouped.setdefault(
            ck,
            {
                "concept_key": ck,
                "concept_label": v["concept_label"],
                "cells": {},
                "best_col": None,
                "best_views": -1,
                "total_views": 0,
            },
        )
        col = v["matrix_col"]
        existing = row["cells"].get(col)
        if not existing or v["views"] > existing["views"]:
            row["cells"][col] = {
                "video_id": v["id"],
                "title": v["title"],
                "url": v["url"],
                "views": v["views"],
                "likes": v["likes"],
                "comments": v["comments"],
                "viewed_pct": v["viewed_pct"],
                "apv_pct": v["apv_pct"],
                "status": v["status"],
                "status_label": v["status_label"],
            }
        row["total_views"] += v["views"]

    rows = []
    for row in grouped.values():
        best_col = None
        best_views = -1
        for col in matrix_cols:
            cell = row["cells"].get(col["key"])
            if cell and cell["views"] > best_views:
                best_views = cell["views"]
                best_col = col["key"]
        row["best_col"] = best_col
        row["best_views"] = max(best_views, 0)
        rows.append(row)
    rows.sort(key=lambda r: r["total_views"], reverse=True)
    return rows


def find_24h_baseline(history: list[dict[str, Any]], now_ts: int) -> dict[str, Any] | None:
    if not history:
        return None
    target = now_ts - 86400
    older = [h for h in history if h.get("ts", 0) <= target]
    if older:
        return older[-1]
    return history[0]


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect Lil Huh multi-market metrics")
    parser.add_argument("--with-studio", action="store_true", help="Run optional read-only Ego Studio helper first")
    parser.add_argument("--skip-social", action="store_true", help="Skip local Ego JP IG/X cache refresh")
    args = parser.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_json(CHANNELS_PATH, {})
    channels_cfg = cfg.get("channels", [])
    concept_rules = cfg.get("concept_rules", [])
    matrix_cols = cfg.get("matrix_columns", [])

    if args.with_studio:
        studio_script = ROOT / "fetch_studio_metrics.mjs"
        if studio_script.exists():
            print("[info] running optional read-only Studio metric refresh...")
            subprocess.run(["node", str(studio_script)], check=False)

    if not args.skip_social:
        social_script = ROOT / "fetch_jp_social_metrics.mjs"
        if social_script.exists():
            print("[info] running read-only JP IG/X metric refresh...")
            try:
                subprocess.run(["node", str(social_script)], check=False, timeout=75)
            except Exception as exc:
                print(f"[warn] JP IG/X refresh skipped: {exc}", file=sys.stderr)

    overrides = load_json(OVERRIDES_PATH, {})
    history: list[dict[str, Any]] = load_json(HISTORY_PATH, [])
    prev_metrics = load_json(METRICS_PATH, {})
    prev_channels: dict[str, dict[str, Any]] = {
        c["id"]: c for c in prev_metrics.get("channels", []) if isinstance(c, dict) and c.get("id")
    }
    prev_videos_by_ch: dict[str, list[dict[str, Any]]] = {}
    prev_video_by_id: dict[str, dict[str, Any]] = {}
    for pv in prev_metrics.get("videos", []):
        if not isinstance(pv, dict) or not pv.get("id"):
            continue
        prev_video_by_id[pv["id"]] = pv
        ck = pv.get("channel_id_key")
        if ck:
            prev_videos_by_ch.setdefault(ck, []).append(pv)

    channel_summaries: list[dict[str, Any]] = []
    all_videos: list[dict[str, Any]] = []

    for ch in channels_cfg:
        if ch.get("status") != "active":
            st = ch.get("status") or "planned"
            channel_summaries.append(
                {
                    **ch,
                    "collection_state": st,
                    "subscribers": 0,
                    "subscribers_source": st,
                    "total_views": 0,
                    "total_likes": 0,
                    "total_comments": 0,
                    "video_count": 0,
                    "avg_viewed_pct": None,
                    "avg_apv_pct": None,
                }
            )
            continue

        if ch["platform"] == "youtube":
            print(f"[info] collecting YouTube {ch['handle']}...")
            cs, vids = collect_youtube_channel(
                ch,
                overrides,
                concept_rules,
                prev_ch=prev_channels.get(ch["id"]),
                prev_videos=prev_videos_by_ch.get(ch["id"], []),
                prev_video_by_id=prev_video_by_id,
            )
            channel_summaries.append(cs)
            all_videos.extend(vids)
        elif ch["platform"] == "instagram":
            print(f"[info] checking Instagram {ch['handle']}...")
            cs, vids = collect_instagram_public(
                ch,
                concept_rules=concept_rules,
                prev_ch=prev_channels.get(ch["id"]),
                prev_videos=prev_videos_by_ch.get(ch["id"], []),
            )
            channel_summaries.append(cs)
            all_videos.extend(vids)
        elif ch["platform"] == "x":
            print(f"[info] collecting X {ch['handle']}...")
            cs, vids = collect_x_channel(
                ch,
                concept_rules=concept_rules,
                prev_ch=prev_channels.get(ch["id"]),
                prev_videos=prev_videos_by_ch.get(ch["id"], []),
                prev_video_by_id=prev_video_by_id,
            )
            channel_summaries.append(cs)
            all_videos.extend(vids)
        else:
            channel_summaries.append(
                {
                    **ch,
                    "collection_state": "awaiting_first_post",
                    "subscribers": 0,
                    "subscribers_source": "public_only",
                    "total_views": 0,
                    "total_likes": 0,
                    "total_comments": 0,
                    "video_count": 0,
                    "avg_viewed_pct": None,
                    "avg_apv_pct": None,
                }
            )

    all_videos.sort(key=lambda v: v["views"], reverse=True)
    now = now_hkt()
    now_ts = int(now.timestamp())
    total_views = sum(c["total_views"] for c in channel_summaries)
    total_subs = sum(c["subscribers"] for c in channel_summaries)

    baseline = find_24h_baseline(history, now_ts)
    views_24h_delta = total_views - int(baseline.get("total_views", total_views)) if baseline else 0
    subs_24h_delta = total_subs - int(baseline.get("total_subs", total_subs)) if baseline else 0

    alerts: list[dict[str, str]] = []
    for v in all_videos:
        age_h = (now_ts - v["timestamp"]) / 3600 if v.get("timestamp") else 0
        if v["viewed_pct"] is not None and v["viewed_pct"] < 45:
            alerts.append(
                {
                    "level": "red",
                    "video_id": v["id"],
                    "text": f"{v['flag']} 續看率偏低 ({v['viewed_pct']}%)：{v['concept_label']}",
                }
            )
        elif v.get("platform") == "youtube" and v.get("video_format", "short") == "short" and age_h >= 6 and v["views"] < 200:
            alerts.append(
                {
                    "level": "amber",
                    "video_id": v["id"],
                    "text": f"{v['flag']} 上線 {int(age_h)}h 未破 200 播：{v['concept_label']} ({v['views']} 播)",
                }
            )

    snapshot = {
        "ts": now_ts,
        "at": now.isoformat(timespec="seconds"),
        "total_views": total_views,
        "total_subs": total_subs,
        "by_channel": {c["id"]: {"views": c["total_views"], "subs": c["subscribers"]} for c in channel_summaries},
    }
    has_nonzero_history = any(int(h.get("total_views") or 0) > 0 for h in history)
    if total_views == 0 and has_nonzero_history:
        print("[warn] skipping zero-view snapshot to protect history.json", file=sys.stderr)
    else:
        history.append(snapshot)
        history = history[-MAX_HISTORY_POINTS:]
        HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    top_video = all_videos[0] if all_videos else None
    payload = {
        "schema_version": 1,
        "generated_at": now.isoformat(timespec="seconds"),
        "generated_at_label": now.strftime("%Y-%m-%d %H:%M HKT"),
        "matrix_columns": matrix_cols,
        "kpis": {
            "total_views": total_views,
            "views_24h_delta": views_24h_delta,
            "total_subs": total_subs,
            "subs_24h_delta": subs_24h_delta,
            "active_channels": sum(1 for c in channel_summaries if c.get("status") == "active"),
            "total_videos": len(all_videos),
            "alert_count": len(alerts),
            "top_video": {
                "title": top_video["concept_label"] if top_video else "暫無影片",
                "views": top_video["views"] if top_video else 0,
                "flag": top_video["flag"] if top_video else "",
                "url": top_video["url"] if top_video else "",
                "viewed_pct": top_video["viewed_pct"] if top_video else None,
                "apv_pct": top_video["apv_pct"] if top_video else None,
            },
        },
        "channels": channel_summaries,
        "videos": all_videos,
        "concept_matrix": build_concept_matrix(all_videos, matrix_cols),
        "alerts": alerts,
        "history": history[-60:],
    }
    METRICS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[ok] wrote {METRICS_PATH} | total_views={total_views} total_subs={total_subs} "
        f"videos={len(all_videos)} alerts={len(alerts)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
