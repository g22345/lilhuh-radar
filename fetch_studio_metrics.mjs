#!/usr/bin/env node
/**
 * Optional read-only helper to pull live Viewed% & APV from YouTube Studio
 * via local ego-browser profiles listed in data/studio_profiles.local.json (gitignored).
 *
 * Usage: node fetch_studio_metrics.mjs
 */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const PROFILES_PATH = path.join(ROOT, "data", "studio_profiles.local.json");
const OVERRIDES_PATH = path.join(ROOT, "data", "studio_overrides.json");

if (!fs.existsSync(PROFILES_PATH)) {
  console.log("[info] No data/studio_profiles.local.json found; skipping Studio read-only pull.");
  process.exit(0);
}

const profilesCfg = JSON.parse(fs.readFileSync(PROFILES_PATH, "utf-8"));
const existing = fs.existsSync(OVERRIDES_PATH)
  ? JSON.parse(fs.readFileSync(OVERRIDES_PATH, "utf-8"))
  : {};

const nowIso = new Date().toISOString();

for (const [key, { profileId, channelId }] of Object.entries(profilesCfg)) {
  const spaceName = `radar-ro-${key}`;
  const script = `
    const task = await createTaskSpace(${JSON.stringify(spaceName)}, { profileId: ${JSON.stringify(profileId)} });
    const page = task.page("p1");
    await page.goto(${JSON.stringify(`https://studio.youtube.com/channel/${channelId}/videos/short`)});
    await page.waitForTimeout(5000);
    const ids = await page.evaluate(() => {
      return Array.from(document.querySelectorAll("a[href*='/video/']"))
        .map(a => (a.getAttribute("href") || "").match(/\\/video\\/([a-zA-Z0-9_-]{8,15})/))
        .filter(Boolean)
        .map(m => m[1]);
    });
    const unique = [...new Set(ids)].slice(0, 10);
    const out = {};
    for (const vid of unique) {
      await page.goto("https://studio.youtube.com/video/" + vid + "/analytics/tab-reach_viewers/period-default");
      await page.waitForTimeout(3500);
      const txt = await page.evaluate(() => document.body.innerText || "");
      const vm = txt.match(/([0-9]+\\.?[0-9]*)%\\s*(?:Stayed to watch|選擇觀看|續看觀眾比率|Viewed)/i);
      const am = txt.match(/([0-9]+\\.?[0-9]*)%\\s*(?:Average percentage viewed|平均觀看比例)/i);
      if (vm || am) {
        out[vid] = {
          viewed_pct: vm ? parseFloat(vm[1]) : null,
          apv_pct: am ? parseFloat(am[1]) : null,
        };
      }
    }
    console.log("RADAR_JSON:" + JSON.stringify(out));
    await task.finish({ keep: [] });
  `;
  try {
    const stdout = execFileSync("ego-browser", ["nodejs", "-e", script], {
      encoding: "utf-8",
      timeout: 120000,
    });
    const line = stdout.split("\n").find((l) => l.startsWith("RADAR_JSON:"));
    if (!line) continue;
    const data = JSON.parse(line.slice("RADAR_JSON:".length));
    for (const [vid, vals] of Object.entries(data)) {
      const prev = existing[vid] || {};
      existing[vid] = {
        viewed_pct: vals.viewed_pct ?? prev.viewed_pct ?? null,
        apv_pct: vals.apv_pct ?? prev.apv_pct ?? null,
        studio_captured_at: nowIso,
        source: "studio_ego_readonly",
      };
    }
    console.log(`[ok] ${key}: updated ${Object.keys(data).length} video Studio metrics`);
  } catch (err) {
    console.warn(`[warn] ${key} Studio read-only pull skipped:`, err?.message?.slice(0, 120));
  }
}

fs.writeFileSync(OVERRIDES_PATH, JSON.stringify(existing, null, 2), "utf-8");
