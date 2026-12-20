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
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([kmb萬億]?)", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000, "萬": 10_000, "億": 100_000_000}.get(unit, 1)
    return int(round(val * mult))


def fetch_yt_channel_subscribers(channel_id: str, handle: str) -> tuple[int, str]:
    urls = [
        f"https://www.youtube.com/channel/{channel_id}?hl=en",
        f"https://www.youtube.com/{handle}?hl=en",
    ]
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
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


def collect_youtube_channel(
    ch: dict[str, Any],
    overrides: dict[str, Any],
    concept_rules: list[dict[str, str]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cid = ch["channel_id"]
    subs, subs_src = fetch_yt_channel_subscribers(cid, ch["handle"])
    vid_ids = fetch_yt_short_ids(cid)
    videos: list[dict[str, Any]] = []
    if vid_ids:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(fetch_yt_video_detail, vid_ids))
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
    videos.sort(key=lambda v: (v["timestamp"], v["views"]), reverse=True)
    total_views = sum(v["views"] for v in videos)
    total_likes = sum(v["likes"] for v in videos)
    total_comments = sum(v["comments"] for v in videos)
    viewed_vals = [v["viewed_pct"] for v in videos if v["viewed_pct"] is not None]
    apv_vals = [v["apv_pct"] for v in videos if v["apv_pct"] is not None]

    ch_summary = {
        **ch,
        "collection_state": "ok" if videos else "awaiting_first_post",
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


def collect_instagram_public(ch: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Strictly public/anonymous read-only check — never logs in from local IP."""
    cached = load_json(IG_CACHE_PATH, {}).get(ch["id"])
    if cached and isinstance(cached, dict):
        vids = cached.get("videos", [])
        return (
            {
                **ch,
                "collection_state": "ok" if vids else "awaiting_first_post",
                "subscribers": int(cached.get("followers") or 0),
                "subscribers_source": cached.get("source", "public_cache"),
                "total_views": sum(int(v.get("views") or 0) for v in vids),
                "total_likes": sum(int(v.get("likes") or 0) for v in vids),
                "total_comments": sum(int(v.get("comments") or 0) for v in vids),
                "video_count": len(vids),
                "avg_viewed_pct": None,
                "avg_apv_pct": None,
            },
            vids,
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

    overrides = load_json(OVERRIDES_PATH, {})
    history: list[dict[str, Any]] = load_json(HISTORY_PATH, [])

    channel_summaries: list[dict[str, Any]] = []
    all_videos: list[dict[str, Any]] = []

    for ch in channels_cfg:
        if ch.get("status") != "active":
            channel_summaries.append(
                {
                    **ch,
                    "collection_state": "planned",
                    "subscribers": 0,
                    "subscribers_source": "planned",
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
            cs, vids = collect_youtube_channel(ch, overrides, concept_rules)
            channel_summaries.append(cs)
            all_videos.extend(vids)
        elif ch["platform"] == "instagram":
            print(f"[info] checking public Instagram {ch['handle']}...")
            cs, vids = collect_instagram_public(ch)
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
        elif age_h >= 6 and v["views"] < 200:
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
