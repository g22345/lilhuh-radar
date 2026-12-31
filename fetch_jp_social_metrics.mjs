#!/usr/bin/env node
/**
 * Read-only helper to pull live Japan Instagram (@moshimokun3d) and X (@MoshimoKun3D)
 * metrics via the local ego-browser "Lil Huh・日語" desk (Profile 8).
 *
 * - Strictly read-only; never logs into US IG (@lilhuh3d).
 * - Always closes its own task space ("radar-ro-jp-social") in finally.
 * - Exits 0 with a warning if Ego is temporarily unavailable so sync.sh never breaks.
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const DATA_DIR = path.join(ROOT, "data");
const IG_CACHE_PATH = path.join(DATA_DIR, "ig_public_cache.json");
const SOCIAL_CACHE_PATH = path.join(DATA_DIR, "social_cache.json");
const CHANNELS_PATH = path.join(ROOT, "channels.json");

const PROFILE_ID = "Profile 8";
const IG_KEY = "ig_jp_moshimo";
const IG_HANDLE = "moshimokun3d";
const X_KEY = "x_jp_moshimo";
const X_HANDLE = "MoshimoKun3D";
const SPACE_NAME = "radar-ro-jp-social";
const MAX_IG_REELS_DETAIL = 5;

function loadJson(filePath, fallback) {
  try {
    if (!fs.existsSync(filePath)) return fallback;
    return JSON.parse(fs.readFileSync(filePath, "utf-8"));
  } catch {
    return fallback;
  }
}

function saveJson(filePath, data) {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, JSON.stringify(data, null, 2), "utf-8");
}

function parseCompactCount(raw) {
  if (raw == null) return null;
  const s = String(raw).trim().replace(/,/g, "");
  if (!s) return null;
  const m = s.match(/^([0-9]+(?:\.[0-9]+)?)\s*([KMB萬億]?)$/i);
  if (!m) return null;
  const num = parseFloat(m[1]);
  const suf = m[2].toUpperCase();
  if (suf === "K") return Math.round(num * 1_000);
  if (suf === "M") return Math.round(num * 1_000_000);
  if (suf === "B") return Math.round(num * 1_000_000_000);
  if (suf === "萬") return Math.round(num * 10_000);
  if (suf === "億") return Math.round(num * 100_000_000);
  return Math.round(num);
}

const existingIg = loadJson(IG_CACHE_PATH, {});
const existingSocial = loadJson(SOCIAL_CACHE_PATH, {});
const channelsCfg = loadJson(CHANNELS_PATH, { channels: [] }).channels || [];
const igActive = channelsCfg.some((c) => c.id === IG_KEY && c.status === "active");
const xActive = channelsCfg.some((c) => c.id === X_KEY && c.status === "active");
if (!igActive && !xActive) {
  console.log("[info] JP IG and X both inactive; skipping Ego refresh");
  process.exit(0);
}
const prevIgVideos = Array.isArray(existingIg[IG_KEY]?.videos) ? existingIg[IG_KEY].videos : [];
const prevIgById = Object.fromEntries(prevIgVideos.map((v) => [v.id, v]));
const prevTweetIds = Array.isArray(existingSocial[X_KEY]?.tweet_ids) ? existingSocial[X_KEY].tweet_ids : [];

const egoScript = `
const PROFILE_ID = ${JSON.stringify(PROFILE_ID)};
const SPACE_NAME = ${JSON.stringify(SPACE_NAME)};
const IG_HANDLE = ${JSON.stringify(IG_HANDLE)};
const X_HANDLE = ${JSON.stringify(X_HANDLE)};
const IG_ACTIVE = ${JSON.stringify(igActive)};
const X_ACTIVE = ${JSON.stringify(xActive)};
const MAX_IG_REELS_DETAIL = ${JSON.stringify(MAX_IG_REELS_DETAIL)};

const existing = (await listTaskSpaces()).find((s) => s.name === SPACE_NAME);
const task = existing && existing.ownership === "agent"
  ? await useTaskSpace(SPACE_NAME)
  : existing && existing.ownership === "user"
    ? await claimTaskSpace(SPACE_NAME)
    : await createTaskSpace(SPACE_NAME, { profileId: PROFILE_ID });

const out = { ig: null, x: null, errors: [] };

try {
  const page = task.page("p1");

  // 1. Japan Instagram (@moshimokun3d) — only when active in channels.json
  if (IG_ACTIVE) try {
    await page.goto("https://www.instagram.com/" + IG_HANDLE + "/reels/");
    await page.waitForLoadState("networkidle").catch(() => {});
    await page.waitForTimeout(2000);

    const grid = await page.evaluate(() => {
      const txt = document.body.innerText || "";
      const isLoginWall = /\\bLog in\\b|登入 Instagram/i.test(txt) && !txt.includes("編輯個人檔案") && !txt.includes("Edit profile");
      const fm = txt.match(/([0-9][0-9.,KMB萬億]*)\\s*(?:位粉絲|Followers)/i);
      const links = Array.from(document.querySelectorAll('a[href*="/reel/"]')).map((a) => ({
        href: a.getAttribute("href") || "",
        text: (a.innerText || "").trim(),
      }));
      const seen = new Set();
      const reels = [];
      for (const l of links) {
        const m = l.href.match(/\\/reel\\/([^/?#]+)/);
        if (!m || seen.has(m[1])) continue;
        seen.add(m[1]);
        reels.push({ id: m[1], href: l.href, text: l.text });
      }
      return { isLoginWall, followersRaw: fm ? fm[1] : null, reels: reels.slice(0, 10) };
    });

    if (grid.isLoginWall) {
      out.errors.push("ig_login_wall");
    } else {
      const details = [];
      for (const r of grid.reels.slice(0, MAX_IG_REELS_DETAIL)) {
        const fullUrl = "https://www.instagram.com/" + IG_HANDLE + "/reel/" + r.id + "/";
        try {
          await page.goto(fullUrl);
          await page.waitForLoadState("networkidle").catch(() => {});
          await page.waitForTimeout(1400);
          const d = await page.evaluate((handle) => {
            const ogDesc = document.querySelector('meta[property="og:description"]')?.getAttribute("content") || "";
            const mainTxt = document.querySelector("main")?.innerText || "";
            // Extract caption: from og:description quoted body first, else fallback to main text
            let title = "";
            const qm = ogDesc.match(/:\\s*"([\\s\\S]+)"\\.?\\s*$/);
            if (qm) {
              title = qm[1].split("\\n").map((s) => s.trim()).filter(Boolean)[0] || "";
            }
            if (!title) {
              const lines = mainTxt.split("\\n").map((s) => s.trim()).filter(Boolean);
              const skip = new Set([handle, "原始音訊", "Original audio", "已編輯", "Edited", "翻譯年糕", "See translation", "尚無留言。", "開始對話。"]);
              for (const line of lines) {
                if (skip.has(line) || /^[•·\\d]+[秒分時天週周月年前\\s]*$/.test(line) || /^\\d+$/.test(line)) continue;
                title = line;
                break;
              }
            }
            // Extract likes & comments from og:description first
            let likesRaw = null;
            let commentsRaw = null;
            const lm = ogDesc.match(/([0-9.,KMB]+)\\s*likes?/i);
            const cm = ogDesc.match(/([0-9.,KMB]+)\\s*comments?/i);
            if (lm) likesRaw = lm[1];
            if (cm) commentsRaw = cm[1];

            // Fallback likes from main text if og:description reports 0 or missing
            if (likesRaw === null || likesRaw === "0") {
              const likesLine = mainTxt.match(/([0-9][0-9.,KMB]*)\\s*(?:個讚|likes?)/i);
              if (likesLine) {
                likesRaw = likesLine[1];
              } else {
                // Standalone numeric line right before timestamp ("47分鐘前" / "2 hours ago")
                const lines = mainTxt.split("\\n").map((s) => s.trim()).filter(Boolean);
                for (let i = lines.length - 1; i >= 1; i--) {
                  if (/(?:分鐘前|小時前|天前|週前|秒前|ago)$/i.test(lines[i]) && /^[0-9][0-9.,KMB]*$/.test(lines[i - 1])) {
                    likesRaw = lines[i - 1];
                    break;
                  }
                }
              }
            }

            // Video duration if loaded
            const v = document.querySelector("video");
            const dur = v && Number.isFinite(v.duration) && v.duration > 0 ? v.duration : null;
            // Time element datetime
            const tEl = document.querySelector("time[datetime]");
            const dtIso = tEl ? tEl.getAttribute("datetime") : null;
            const thumbnail = document.querySelector('meta[property="og:image"]')?.getAttribute("content") || "";
            return { title: title.slice(0, 120), likesRaw, commentsRaw, dur, dtIso, thumbnail };
          }, IG_HANDLE);
          details.push({
            id: r.id,
            url: fullUrl,
            viewsRaw: r.text.split("\\n").map((s) => s.trim()).filter(Boolean)[0] || "0",
            ...d,
          });
        } catch (err) {
          out.errors.push("ig_detail_" + r.id + ":" + String(err?.message || err).slice(0, 80));
        }
      }
      out.ig = {
        followersRaw: grid.followersRaw,
        reelCount: grid.reels.length,
        gridReels: grid.reels,
        details,
      };
    }
  } catch (err) {
    out.errors.push("ig_error:" + String(err?.message || err).slice(0, 120));
  }

  // 2. Japan X (@MoshimoKun3D)
  if (X_ACTIVE) try {
    await page.goto("https://x.com/" + X_HANDLE);
    await page.waitForLoadState("networkidle").catch(() => {});
    await page.waitForTimeout(2000);

    const xData = await page.evaluate((handle) => {
      const col = document.querySelector('[data-testid="primaryColumn"]') || document.body;
      const head = col.innerText || "";
      const isLoginWall = /Sign in to X|登入 X/i.test(head) && !document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"]');
      const fm = head.match(/([0-9][0-9.,KMB]*)\\s*Followers/i);
      const articles = Array.from(document.querySelectorAll("article"));
      const tweetIds = [];
      const seen = new Set();
      const re = new RegExp("/" + handle + "/status/(\\\\d+)", "i");
      for (const a of articles) {
        const text = (a.innerText || "").trim();
        // Exclude pure self-reply YouTube link tweets
        const isSelfReply = text.includes("YouTubeでも毎日更新中") && !text.includes("#もしも");
        if (isSelfReply) continue;
        const links = Array.from(a.querySelectorAll('a[href*="/status/"]'));
        for (const l of links) {
          const href = l.getAttribute("href") || "";
          if (href.includes("/analytics") || href.includes("/photo/") || href.includes("/video/")) continue;
          const m = href.match(re);
          if (m && !seen.has(m[1])) {
            seen.add(m[1]);
            tweetIds.push(m[1]);
            break;
          }
        }
      }
      return { isLoginWall, followersRaw: fm ? fm[1] : null, tweetIds };
    }, X_HANDLE);

    if (xData.isLoginWall) {
      out.errors.push("x_login_wall");
    } else {
      out.x = xData;
    }
  } catch (err) {
    out.errors.push("x_error:" + String(err?.message || err).slice(0, 120));
  }
} finally {
  await task.finish({ keep: [] }).catch(() => {});
}

console.log("JP_SOCIAL_JSON:" + JSON.stringify(out));
`;

let combinedOut = "";
try {
  const res = spawnSync("ego-browser", ["nodejs", "-e", egoScript], {
    encoding: "utf-8",
    timeout: 70000,
    maxBuffer: 1024 * 1024 * 4,
  });
  if (res.error) throw res.error;
  combinedOut = `${res.stdout || ""}\n${res.stderr || ""}`;
} catch (err) {
  console.warn(`[warn] JP social ego-browser read skipped: ${String(err?.message || err).slice(0, 160)}`);
  process.exit(0);
}

const line = combinedOut.split("\n").find((l) => l.startsWith("JP_SOCIAL_JSON:"));
if (!line) {
  console.warn("[warn] JP social ego-browser output missing JP_SOCIAL_JSON marker");
  process.exit(0);
}

let payload;
try {
  payload = JSON.parse(line.slice("JP_SOCIAL_JSON:".length));
} catch (err) {
  console.warn(`[warn] Failed to parse JP_SOCIAL_JSON: ${err?.message || err}`);
  process.exit(0);
}

const nowIso = new Date().toISOString();
const nowSec = Math.floor(Date.now() / 1000);

if (payload.errors?.length) {
  console.warn(`[warn] JP social partial errors: ${payload.errors.join(", ")}`);
}

// Merge IG cache carefully (never touch ig_us_lilhuh or other keys!)
if (payload.ig) {
  const detailById = Object.fromEntries((payload.ig.details || []).map((d) => [d.id, d]));
  const gridById = Object.fromEntries((payload.ig.gridReels || []).map((r) => [r.id, r]));
  const allIds = [...new Set([...(payload.ig.gridReels || []).map((r) => r.id), ...prevIgVideos.map((v) => v.id)])];

  const mergedVideos = allIds.map((id) => {
    const prev = prevIgById[id] || {};
    const d = detailById[id];
    const g = gridById[id];
    const views = d
      ? (parseCompactCount(d.viewsRaw) ?? prev.views ?? 0)
      : g
        ? (parseCompactCount(String(g.text || "").split("\n")[0]) ?? prev.views ?? 0)
        : (prev.views ?? 0);
    const likes = d && d.likesRaw != null ? (parseCompactCount(d.likesRaw) ?? prev.likes ?? 0) : (prev.likes ?? 0);
    const comments = d && d.commentsRaw != null ? (parseCompactCount(d.commentsRaw) ?? prev.comments ?? 0) : (prev.comments ?? 0);
    let ts = prev.timestamp || nowSec;
    if (d?.dtIso) {
      const parsed = Math.floor(Date.parse(d.dtIso) / 1000);
      if (Number.isFinite(parsed) && parsed > 0) ts = parsed;
    }
    return {
      id,
      title: (d?.title || prev.title || `Instagram Reel ${id}`).trim(),
      url: d?.url || prev.url || `https://www.instagram.com/${IG_HANDLE}/reel/${id}/`,
      views,
      likes,
      comments,
      duration_s: d?.dur ?? prev.duration_s ?? null,
      timestamp: ts,
      upload_date: new Date(ts * 1000).toISOString().slice(0, 10).replace(/-/g, ""),
      thumbnail: d?.thumbnail || prev.thumbnail || "",
    };
  });

  if (mergedVideos.length > 0 || prevIgVideos.length === 0) {
    existingIg[IG_KEY] = {
      followers: parseCompactCount(payload.ig.followersRaw) ?? existingIg[IG_KEY]?.followers ?? 0,
      source: "ego_readonly",
      updated_at: nowIso,
      videos: mergedVideos,
    };
    saveJson(IG_CACHE_PATH, existingIg);
    console.log(`[ok] ${IG_KEY}: ${mergedVideos.length} reel(s), followers=${existingIg[IG_KEY].followers}`);
  }
}

// Merge X cache carefully (union tweet_ids so older tweets never disappear)
if (payload.x) {
  const mergedTweetIds = [...new Set([...(payload.x.tweetIds || []), ...prevTweetIds])];
  existingSocial[X_KEY] = {
    followers: parseCompactCount(payload.x.followersRaw) ?? existingSocial[X_KEY]?.followers ?? 0,
    tweet_ids: mergedTweetIds,
    source: "ego_readonly",
    updated_at: nowIso,
  };
  saveJson(SOCIAL_CACHE_PATH, existingSocial);
  console.log(`[ok] ${X_KEY}: ${mergedTweetIds.length} tweet id(s), followers=${existingSocial[X_KEY].followers}`);
}
