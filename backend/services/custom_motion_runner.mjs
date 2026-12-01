#!/usr/bin/env node
/**
 * GCW-VIDEO-PRODUCTION-V1.0 · 隔离安全原创动效独立渲染器
 *
 * 复用原版 Overlay Studio 既有底座（零修改原版任何文件，零引入新框架）：
 * - puppeteer (engines/overlay-studio/motion-playground/node_modules/puppeteer)
 * - export-browser.mjs / capture-export-frame.mjs / png-stream.mjs (ProRes 4444 MOV & VP9 WebM)
 *
 * 安全隔离保障：
 * 1. 独立空临时 userDataDir（无任何正式 Cookie/历史/凭证），结束后立即清理；
 * 2. 通过 page.setContent(html) 内存注入，不暴露 file:// URL；
 * 3. 开启 page.setRequestInterception(true)，强制拦截一切外部网络请求与本地文件访问；
 * 4. 运行前冻结/禁用 fetch / XMLHttpRequest / WebSocket / EventSource / window.open / sendBeacon；
 * 5. 限制 V8 堆内存 (--js-flags=--max-old-space-size=512) 与禁用扩展/后台网络。
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { pathToFileURL, fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const OS_ROOT = path.join(REPO_ROOT, "engines", "overlay-studio", "motion-playground");

const requireFromOS = createRequire(path.join(OS_ROOT, "package.json"));
const puppeteer = requireFromOS("puppeteer");
const { exportBrowserOptions } = await import(pathToFileURL(path.join(OS_ROOT, "scripts", "export-browser.mjs")).href);
const { captureExportFrame } = await import(pathToFileURL(path.join(OS_ROOT, "scripts", "capture-export-frame.mjs")).href);
const { createPngStream } = await import(pathToFileURL(path.join(OS_ROOT, "scripts", "png-stream.mjs")).href);

const jobPath = process.argv[2];
if (!jobPath) {
  console.error("Usage: node custom_motion_runner.mjs <job.json>");
  process.exit(1);
}

const job = JSON.parse(fs.readFileSync(jobPath, "utf8").replace(/^\uFEFF/, ""));
const htmlPath = path.resolve(job.htmlFile);
const htmlContent = fs.readFileSync(htmlPath, "utf8");
const width = Math.min(3840, Math.max(160, Number(job.width ?? 1920)));
const height = Math.min(2160, Math.max(160, Number(job.height ?? 1080)));
const fps = Math.min(60, Math.max(15, Number(job.fps ?? 30)));
const totalFrames = Math.min(3600, Math.max(1, Math.round(Number(job.totalFrames ?? Math.round((job.durationSec ?? 5) * fps)))));
const durationSec = totalFrames / fps;
const params = job.params ?? {};
const inspectOnly = Boolean(job.inspectOnly);
const outDir = path.resolve(job.outDir);
fs.mkdirSync(outDir, { recursive: true });

const stem = job.outputName ?? "motion";
const formats = Array.isArray(job.formats) && job.formats.length ? job.formats : ["mov"];
const files = {};
if (!inspectOnly) {
  if (formats.includes("mov")) files.mov = path.join(outDir, `${stem}.mov`);
  if (formats.includes("webm")) files.webm = path.join(outDir, `${stem}.webm`);
}

// 隔离临时用户目录（零 Cookie / 零凭证 / 结束后销毁）
const sandboxUserDir = fs.mkdtempSync(path.join(os.tmpdir(), "gcw_motion_sandbox_"));
const baseOpts = exportBrowserOptions(process.platform, false);
const launchOpts = {
  ...baseOpts,
  userDataDir: sandboxUserDir,
  args: [
    ...(baseOpts.args || []),
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-sync",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--js-flags=--max-old-space-size=512",
  ],
};

const blockedRequests = [];
const consoleErrors = [];
const t0 = performance.now();
let browser = null;

try {
  browser = await puppeteer.launch(launchOpts);
  const page = await browser.newPage();
  await page.setViewport({ width, height, deviceScaleFactor: 1 });

  // 严格网络与本地文件访问拦截（仅放行初始沙箱空文档与内联 data:）
  await page.setRequestInterception(true);
  page.on("request", (req) => {
    const url = req.url();
    if (url === "about:blank" || url.startsWith("data:")) {
      req.continue();
    } else {
      blockedRequests.push({ url: url.slice(0, 200), resourceType: req.resourceType() });
      req.abort("blockedbyclient");
    }
  });
  page.on("pageerror", (err) => consoleErrors.push(String(err.message || err)));

  // 注入运行前沙箱加固：屏蔽网络与弹窗 API，禁止暴露任何高权限接口
  await page.evaluateOnNewDocument(() => {
    const deny = (name) => () => { throw new Error(`[GCW_SANDBOX_BLOCKED] ${name} is disabled in isolated motion sandbox`); };
    try { Object.defineProperty(window, "fetch", { value: deny("fetch"), configurable: false }); } catch {}
    try { Object.defineProperty(window, "XMLHttpRequest", { value: deny("XMLHttpRequest"), configurable: false }); } catch {}
    try { Object.defineProperty(window, "WebSocket", { value: deny("WebSocket"), configurable: false }); } catch {}
    try { Object.defineProperty(window, "EventSource", { value: deny("EventSource"), configurable: false }); } catch {}
    try { Object.defineProperty(window, "open", { value: deny("window.open"), configurable: false }); } catch {}
    try { Object.defineProperty(navigator, "sendBeacon", { value: deny("navigator.sendBeacon"), configurable: false }); } catch {}
    try { delete window.require; delete window.process; delete window.gcwOverlayStudio; } catch {}
  });

  // 从内存注入自包含 HTML，杜绝 file:// 上下文
  await page.setContent(htmlContent, { waitUntil: "domcontentloaded", timeout: 15000 });

  // 如分辨率与原设计画布不同，使用左上角原点等比缩放，保证代理预览与 1080p 构图 100% 像素级对齐
  await page.evaluate(({ targetW, targetH }) => {
    const stage = document.getElementById("stage") || document.body;
    const baseW = stage.offsetWidth || 1920;
    const baseH = stage.offsetHeight || 1080;
    if (baseW > 0 && baseH > 0 && (baseW !== targetW || baseH !== targetH)) {
      const scale = Math.min(targetW / baseW, targetH / baseH);
      const offsetX = (targetW - baseW * scale) / 2;
      const offsetY = (targetH - baseH * scale) / 2;
      document.documentElement.style.width = `${targetW}px`;
      document.documentElement.style.height = `${targetH}px`;
      document.body.style.width = `${targetW}px`;
      document.body.style.height = `${targetH}px`;
      document.body.style.margin = "0";
      document.body.style.overflow = "hidden";
      if (stage !== document.body) {
        stage.style.position = "fixed";
        stage.style.left = `${offsetX}px`;
        stage.style.top = `${offsetY}px`;
        stage.style.width = `${baseW}px`;
        stage.style.height = `${baseH}px`;
        stage.style.transformOrigin = "0 0";
        stage.style.transform = `scale(${scale})`;
      }
    }
  }, { targetW: width, targetH: height });

  // 提取并验证 __MOTION_SCHEMA__ 与 __MOTION_RENDER__ 契约
  const contract = await page.evaluate((overrideParams) => {
    const schema = Array.isArray(window.__MOTION_SCHEMA__) ? window.__MOTION_SCHEMA__ : [];
    if (typeof window.__MOTION_RENDER__ !== "function") {
      throw new Error("原创动效缺少必需函数 window.__MOTION_RENDER__(timeSec, params, meta)");
    }
    const defaults = {};
    for (const s of schema) defaults[s.key] = s.default;
    const merged = { ...defaults, ...(overrideParams || {}) };
    return { schema, merged };
  }, params);

  if (inspectOnly) {
    console.log(JSON.stringify({
      ok: true,
      inspectOnly: true,
      schema: contract.schema,
      mergedParams: contract.merged,
      sandbox: {
        isolatedUserDataDir: true,
        blockedRequests,
        consoleErrors,
      },
    }));
    process.exit(0);
  }

  // 流式零落盘 PNG 管道直连 FFmpeg
  const stream = createPngStream({
    files,
    fps,
    durationSec,
    totalFrames,
    onProgress: () => {},
  });

  const sampleSet = new Set(Array.isArray(job.sampleFrames) ? job.sampleFrames : [Math.floor(totalFrames * 0.65)]);
  const samplePngs = [];

  for (let frame = 0; frame < totalFrames; frame++) {
    const timeSec = frame / fps;
    await page.evaluate(
      ({ t, p, f, r, d, n }) => {
        window.__MOTION_RENDER__(t, p, {
          frame: f,
          fps: r,
          durationSec: d,
          totalFrames: n,
          progress: f / Math.max(1, n - 1),
        });
      },
      { t: timeSec, p: contract.merged, f: frame, r: fps, d: durationSec, n: totalFrames },
    );
    const pngBuf = await captureExportFrame(page, undefined, false);
    if (sampleSet.has(frame)) {
      const sp = path.join(outDir, `${stem}_frame_${String(frame).padStart(4, "0")}.png`);
      fs.writeFileSync(sp, pngBuf);
      samplePngs.push(sp);
    }
    await stream.write(pngBuf);
  }

  const outputs = await stream.finish();
  const probes = {};
  for (const [fmt, fp] of Object.entries(outputs)) {
    const pr = spawnSync(
      "ffprobe",
      ["-v", "error", "-show_entries", "format=duration,size:stream=codec_name,pix_fmt,width,height,nb_frames,r_frame_rate", "-of", "json", fp],
      { encoding: "utf8" },
    );
    probes[fmt] = pr.status === 0 ? JSON.parse(pr.stdout) : { error: pr.stderr };
  }

  const result = {
    ok: true,
    width,
    height,
    fps,
    totalFrames,
    durationSec: Number(durationSec.toFixed(6)),
    elapsedSec: Number(((performance.now() - t0) / 1000).toFixed(2)),
    schema: contract.schema,
    appliedParams: contract.merged,
    outputs,
    samplePngs,
    probes,
    sandbox: {
      isolatedUserDataDir: true,
      networkAndFileIntercepted: true,
      memoryLimitMb: 512,
      blockedRequests,
      consoleErrors,
    },
  };
  console.log(JSON.stringify(result));
} finally {
  if (browser) {
    try { await browser.close(); } catch {}
  }
  try { fs.rmSync(sandboxUserDir, { recursive: true, force: true }); } catch {}
}
