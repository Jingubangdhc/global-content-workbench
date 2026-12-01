/**
 * GCW-VIDEO-STUDIO-V1.0-A-FIX · Overlay Studio 独立本地托管服务管理器（FIX-03 / FIX-04）
 *
 * 职责：
 * - 最大限度保留 engines/overlay-studio 原始源码零改动；
 * - 严格验证引擎真实身份（HTTP 200 + Overlay Studio 页面特征），绝不把其他占用 5177 的服务误判为 Overlay Studio；
 * - 超时/启动中关闭/异常退出时立即清理本次托管进程并校验 taskkill 结果；
 * - 绝不终止不属于 GCW 的外部进程（managedByUs=false 时 stopOverlayStudio 不执行杀进程）。
 */
const fs = require('fs');
const http = require('http');
const path = require('path');
const { spawn, spawnSync } = require('child_process');

const OVERLAY_HOST = '127.0.0.1';
const OVERLAY_PORT = Number(process.env.GCW_OVERLAY_PORT || 5177);
const OVERLAY_BASE = '/overlay-engine/';
const OVERLAY_URL = `http://${OVERLAY_HOST}:${OVERLAY_PORT}${OVERLAY_BASE}`;
const OVERLAY_CWD = path.resolve(__dirname, '..', 'engines', 'overlay-studio', 'motion-playground');
const VITE_BIN = path.join(OVERLAY_CWD, 'node_modules', 'vite', 'bin', 'vite.js');

let childProc = null;
let managedByUs = false;
let stopping = false;
let abortedDuringStart = false;
let startingPromise = null;
let lastError = '';
let stderrTail = '';

/**
 * FIX-03: 校验 127.0.0.1:5177/overlay-engine/ 的真实身份，而非仅看 HTTP 200。
 */
function probeOverlayIdentity(timeoutMs = 1500) {
  return new Promise((resolve) => {
    const req = http.get(OVERLAY_URL, { timeout: timeoutMs }, (res) => {
      const code = res.statusCode || 0;
      if (code < 200 || code >= 400) {
        res.resume();
        resolve({ ok: false, identityMismatch: false, statusCode: code, reason: `HTTP ${code}` });
        return;
      }
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => {
        if (body.length < 8192) body += chunk;
      });
      res.on('end', () => {
        const isOverlay =
          body.includes('<title>Overlay Studio</title>') &&
          (body.includes('/src/main.tsx') || body.includes('@vite/client'));
        if (isOverlay) {
          resolve({ ok: true, identityMismatch: false, statusCode: code, reason: '' });
        } else {
          resolve({
            ok: false,
            identityMismatch: true,
            statusCode: code,
            reason: `端口 ${OVERLAY_PORT} 返回了 HTTP ${code}，但响应内容不是 Overlay Studio（疑似被其他服务占用）`,
          });
        }
      });
    });
    req.on('error', (err) => {
      resolve({ ok: false, identityMismatch: false, statusCode: 0, reason: err?.message || '连接失败' });
    });
    req.on('timeout', () => {
      req.destroy();
      resolve({ ok: false, identityMismatch: false, statusCode: 0, reason: '健康检查超时' });
    });
  });
}

async function checkHealth(timeoutMs = 1500) {
  const probe = await probeOverlayIdentity(timeoutMs);
  return probe.ok;
}

async function getStatus() {
  const probe = await probeOverlayIdentity(1000);
  if (probe.identityMismatch && !lastError) {
    lastError = probe.reason;
  }
  return {
    ok: probe.ok,
    running: probe.ok,
    identityMismatch: probe.identityMismatch,
    managedByUs,
    pid: childProc && !childProc.killed ? childProc.pid : null,
    port: OVERLAY_PORT,
    url: OVERLAY_URL,
    cwd: OVERLAY_CWD,
    lastError: probe.ok ? '' : lastError || (probe.identityMismatch ? probe.reason : ''),
  };
}

async function startOverlayStudio() {
  if (startingPromise) return startingPromise;
  startingPromise = (async () => {
    lastError = '';
    stderrTail = '';
    abortedDuringStart = false;

    // 1. 先做真实身份探针：若已有合法 Overlay Studio 在运行，直接复用（managedByUs 保持 false 不误杀外部实例）
    const preProbe = await probeOverlayIdentity(1000);
    if (preProbe.ok) {
      return getStatus();
    }
    if (preProbe.identityMismatch) {
      lastError = preProbe.reason;
      return getStatus();
    }

    if (!fs.existsSync(VITE_BIN)) {
      lastError = `未找到 Overlay Studio Vite 可执行文件：${VITE_BIN}，请先在 motion-playground 执行 npm install`;
      return getStatus();
    }

    // 2. 清理可能残留的旧托管进程句柄
    if (childProc && !childProc.killed) {
      stopOverlayStudio();
    }

    const nodeBin = process.env.GCW_NODE_BIN || 'node';
    const args = [
      VITE_BIN,
      '--host',
      OVERLAY_HOST,
      '--port',
      String(OVERLAY_PORT),
      '--strictPort',
      '--base',
      OVERLAY_BASE,
      '--open',
      'false',
    ];

    const proc = spawn(nodeBin, args, {
      cwd: OVERLAY_CWD,
      env: { ...process.env, BROWSER: 'none' },
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });
    childProc = proc;
    managedByUs = true;

    proc.stderr.on('data', (chunk) => {
      stderrTail = (stderrTail + chunk.toString('utf8')).slice(-1500);
    });
    proc.stdout.on('data', () => {});
    proc.on('error', (err) => {
      lastError = `Overlay Studio 启动进程失败：${err.message}`;
    });
    proc.on('exit', (code, signal) => {
      if (childProc === proc) {
        childProc = null;
        managedByUs = false;
      }
      if (stopping) {
        stopping = false;
        return;
      }
      if (code && code !== 0) {
        const portBusy = /Port \d+ is already in use|EADDRINUSE/i.test(stderrTail);
        lastError = portBusy
          ? `端口 ${OVERLAY_PORT} 已被其他进程占用（strictPort 模式禁止顺延），请释放端口后重试`
          : `Overlay Studio 异常退出（code=${code}, signal=${signal || 'none'}）：${stderrTail.trim().slice(-240)}`;
      }
    });

    // 3. 轮询真实身份健康检查（默认 12s，支持测试超时覆盖）
    const timeoutMs = Math.max(500, Number(process.env.GCW_OVERLAY_START_TIMEOUT_MS || 12000));
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (abortedDuringStart) {
        stopOverlayStudio();
        lastError = 'Overlay Studio 启动过程中被中止（GCW 正在关闭）';
        return getStatus();
      }
      if (!childProc || childProc.exitCode !== null) break;
      const probe = await probeOverlayIdentity(800);
      if (probe.ok) {
        return getStatus();
      }
      await new Promise((r) => setTimeout(r, 250));
    }

    // FIX-04: 启动超时后立即清理本次启动的进程，绝不留僵尸进程
    if (childProc && childProc.exitCode === null) {
      stopOverlayStudio();
    }
    if (!lastError) {
      lastError = `Overlay Studio 启动超时（${timeoutMs}ms 未响应合法身份 ${OVERLAY_URL}），已清理本次启动进程`;
    }
    return getStatus();
  })();

  try {
    return await startingPromise;
  } finally {
    startingPromise = null;
  }
}

function stopOverlayStudio() {
  abortedDuringStart = true;
  if (!managedByUs || !childProc) {
    return { ok: true, skipped: true, reason: '无托管进程（不会终止外部独立实例）' };
  }
  const proc = childProc;
  const pid = proc.pid;
  stopping = true;
  childProc = null;
  managedByUs = false;
  if (!pid) return { ok: true, skipped: true };
  try {
    try {
      proc.kill();
    } catch {}
    if (process.platform === 'win32') {
      const res = spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], {
        encoding: 'utf8',
        windowsHide: true,
      });
      const out = `${res.stdout || ''} ${res.stderr || ''}`.trim();
      const notFound = /not found|没有找到/i.test(out);
      if (res.status !== 0 && !notFound) {
        // 若 taskkill 因系统编码或子进程已退出返回非0，再尝试 Node 原生 process.kill 检测存活
        try {
          process.kill(pid, 0);
          lastError = `停止 Overlay Studio 进程 #${pid} 失败：${out}`;
          return { ok: false, pid, status: res.status, error: out };
        } catch {
          return { ok: true, pid, status: 0 };
        }
      }
      return { ok: true, pid, status: res.status };
    } else {
      process.kill(pid, 'SIGTERM');
      return { ok: true, pid };
    }
  } catch (err) {
    return { ok: false, pid, error: err?.message || String(err) };
  }
}

module.exports = {
  OVERLAY_PORT,
  OVERLAY_URL,
  probeOverlayIdentity,
  checkHealth,
  getStatus,
  startOverlayStudio,
  stopOverlayStudio,
};
