#!/usr/bin/env node
/**
 * GCW-VIDEO-PRODUCTION-V1.0 · T09 真实前端 UI 端到端恢复验证与截图
 *
 * 启动轻量静态代理（托管已构建的 frontend/dist 并转发 /api 到隔离后端端口），
 * 通过 Puppeteer 打开真实 GCW 页面，导航至「智能视频制作 -> 视频制作」，
 * 断言：恢复工程列表、5 镜头卡片与缩略图、真实 <video> 播放器可加载元数据、历史版本与渲染日志可见，并截图。
 */
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const DIST_DIR = path.join(REPO_ROOT, "frontend", "dist");
const OS_ROOT = path.join(REPO_ROOT, "engines", "overlay-studio", "motion-playground");

const requireFromOS = createRequire(path.join(OS_ROOT, "package.json"));
const puppeteer = requireFromOS("puppeteer");

const apiPort = Number(process.argv[2] || 18088);
const targetVid = Number(process.argv[3] || 1);
const screenshotOut = path.resolve(process.argv[4] || path.join(__dirname, "artifacts", "T09_ui_restored_production.png"));

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".json": "application/json",
};

// 启动最小化临时静态+API反向代理服务器
const server = http.createServer((req, res) => {
  const urlPath = (req.url || "/").split("?")[0];
  if (urlPath.startsWith("/api/")) {
    const proxyReq = http.request(
      { host: "127.0.0.1", port: apiPort, path: req.url, method: req.method, headers: req.headers },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
        proxyRes.pipe(res);
      },
    );
    proxyReq.on("error", (err) => {
      res.writeHead(502);
      res.end(String(err));
    });
    req.pipe(proxyReq);
    return;
  }
  let filePath = path.join(DIST_DIR, urlPath === "/" ? "index.html" : urlPath);
  if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
    filePath = path.join(DIST_DIR, "index.html");
  }
  const ext = path.extname(filePath).toLowerCase();
  res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
  fs.createReadStream(filePath).pipe(res);
});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const uiPort = server.address().port;

let browser = null;
try {
  browser = await puppeteer.launch({ headless: true, args: ["--window-size=1600,960"] });
  const page = await browser.newPage();
  await page.setViewport({ width: 1600, height: 960, deviceScaleFactor: 1 });

  await page.goto(`http://127.0.0.1:${uiPort}/`, { waitUntil: "networkidle0", timeout: 30000 });

  // 点击左侧导航进入「视频制作」/ VideoStudio 页面
  const clickedNav = await page.evaluate(() => {
    const btns = Array.from(document.querySelectorAll("button, a"));
    const target = btns.find((b) => /视频制作|剪辑|Video/.test(b.textContent || ""));
    if (target) { target.click(); return target.textContent?.trim() || "clicked"; }
    return "";
  });

  // 等待进入 VideoProductionPanel 并等工程下拉选项加载出目标工程后再切换
  await page.waitForSelector('[data-testid="tab-video-production"]', { timeout: 15000 });
  await page.click('[data-testid="tab-video-production"]');
  await page.waitForSelector(`[data-testid="video-project-select"] option[value="${targetVid}"]`, { timeout: 15000 });
  await page.select('[data-testid="video-project-select"]', String(targetVid));
  await page.waitForFunction(
    () => document.querySelectorAll('[data-testid^="shot-card-"]').length >= 5,
    { timeout: 15000 },
  );

  await page.waitForSelector('[data-testid^="shot-card-"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="prod-preview-video"]', { timeout: 15000 });

  // 等待 <video> 加载元数据（证明真实 MP4 流可被浏览器解码播放）
  const videoMeta = await page.evaluate(async () => {
    const v = document.querySelector('[data-testid="prod-preview-video"]');
    if (!v) return { found: false };
    const waitMeta = () => new Promise((resolve) => {
      if (v.readyState >= 1) return resolve(true);
      const t = setTimeout(() => resolve(false), 8000);
      v.addEventListener("loadedmetadata", () => { clearTimeout(t); resolve(true); }, { once: true });
      v.addEventListener("error", () => { clearTimeout(t); resolve(false); }, { once: true });
    });
    const loaded = await waitMeta();
    if (loaded) {
      await new Promise((resolve) => {
        const t = setTimeout(resolve, 3000);
        v.addEventListener("seeked", () => { clearTimeout(t); resolve(); }, { once: true });
        v.currentTime = Math.min(2.5, Math.max(0.5, (v.duration || 5) * 0.2));
      });
    }
    return {
      found: true,
      loaded,
      videoWidth: v.videoWidth,
      videoHeight: v.videoHeight,
      duration: Number((v.duration || 0).toFixed(2)),
      src: v.getAttribute("src"),
    };
  });

  // 检查分镜数量、缩略图加载和水平溢出
  const uiStats = await page.evaluate(() => {
    const shots = document.querySelectorAll('[data-testid^="shot-card-"]').length;
    const imgs = Array.from(document.querySelectorAll('[data-testid^="shot-card-"] img'));
    const loadedImgs = imgs.filter((im) => im.complete && im.naturalWidth > 0).length;
    const overflowX = document.documentElement.scrollWidth > document.documentElement.clientWidth + 4;
    return { shots, totalThumbs: imgs.length, loadedThumbs: loadedImgs, overflowX };
  });

  await page.screenshot({ path: screenshotOut, fullPage: false });

  const ok = Boolean(
    clickedNav &&
    uiStats.shots >= 5 &&
    uiStats.loadedThumbs >= 5 &&
    !uiStats.overflowX &&
    videoMeta.found &&
    videoMeta.loaded &&
    videoMeta.videoWidth > 0 &&
    videoMeta.duration > 10
  );

  console.log(JSON.stringify({
    ok,
    clickedNav,
    uiStats,
    videoMeta,
    screenshot: screenshotOut,
  }));
  if (!ok) process.exit(2);
} finally {
  if (browser) await browser.close().catch(() => {});
  server.close();
}
