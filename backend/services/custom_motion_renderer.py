"""GCW-VIDEO-PRODUCTION-V1.0 · 任务04：原创动效隔离安全渲染与内容寻址缓存服务。

核心能力：
1. 静态源码安全审计：禁止访问业务数据库、Cookie、凭证、高权限 Electron/Node API 及任意网络/本机文件；
2. 参数 Schema 校验：严格按 __MOTION_SCHEMA__ 校验并规范化外部参数；
3. 隔离沙箱渲染：通过 custom_motion_runner.mjs 在独立空 userDataDir、全请求拦截、512MB V8 堆限制下逐帧渲染透明视频；
4. 资源与并发保护：并发上限 2、超时硬中止（自动杀进程树与清理临时文件）、分辨率/帧数上限保护；
5. 内容寻址缓存：缓存键 = sha256(源码 + 规范参数 + 分辨率 + 帧率 + 帧数 + 格式 + 引擎版本)，命中秒级复用。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from backend.config import ROOT_DIR
from backend.services.video_production_contracts import (
    CUSTOM_MOTION_ENGINE_VERSION,
    canonical_json_hash,
    get_motion_cache_dir,
)

RUNNER_SCRIPT = ROOT_DIR / "backend" / "services" / "custom_motion_runner.mjs"

# 并发控制与资源限额
MAX_CONCURRENT_MOTION_RENDERS = 2
MAX_MOTION_WIDTH = 3840
MAX_MOTION_HEIGHT = 2160
MAX_MOTION_FRAMES = 3600  # 120s @ 30fps
DEFAULT_MOTION_TIMEOUT_SEC = 180

_RENDER_SEMAPHORE = threading.Semaphore(MAX_CONCURRENT_MOTION_RENDERS)

# 静态高危源码拦截规则（AI 生成代码必须通过安全审计）
FORBIDDEN_SOURCE_PATTERNS: list[tuple[str, str]] = [
    (r"\brequire\s*\(", "禁止调用 Node require()"),
    (r"\bchild_process\b", "禁止引用 child_process"),
    (r"\bprocess\.env\b", "禁止访问环境变量 process.env"),
    (r"\bipcRenderer\b|\belectron\b|\bgcwOverlayStudio\b", "禁止访问高权限 Electron 接口"),
    (r"\bdocument\.cookie\b", "禁止读取 Cookie"),
    (r"\blocalStorage\b|\bsessionStorage\b|\bindexedDB\b", "禁止访问浏览器持久化存储"),
    (r"file://", "禁止直接引用 file:// 本机文件"),
    (r"\bfetch\s*\(|\bXMLHttpRequest\b|\bWebSocket\b|\bEventSource\b|\bsendBeacon\b", "禁止发起外部网络请求"),
    (r"\bwindow\.open\s*\(", "禁止弹窗或打开外部链接"),
    (r"workbench\.db|credential_vault|\.env", "禁止引用业务数据库或凭证文件"),
]


class MotionSecurityError(ValueError):
    """原创动效源码触发安全沙箱策略拦截。"""


class MotionValidationError(ValueError):
    """原创动效参数或契约校验失败。"""


def validate_custom_motion_source(html_source: str) -> dict[str, Any]:
    """静态安全审计与基础契约检查。"""
    if not html_source or len(html_source.encode("utf-8")) > 2 * 1024 * 1024:
        raise MotionValidationError("动效源码为空或超过 2MB 上限")
    violations: list[str] = []
    for pattern, reason in FORBIDDEN_SOURCE_PATTERNS:
        if re.search(pattern, html_source, flags=re.IGNORECASE):
            violations.append(reason)
    if violations:
        raise MotionSecurityError("原创动效安全审计未通过：" + "；".join(violations))
    if "__MOTION_RENDER__" not in html_source:
        raise MotionValidationError("原创动效源码必须声明确定性渲染函数 window.__MOTION_RENDER__")
    return {"safe": True, "checked_rules": len(FORBIDDEN_SOURCE_PATTERNS)}


def validate_params_against_schema(
    params: dict[str, Any],
    schema: list[dict[str, Any]],
) -> dict[str, Any]:
    """根据 __MOTION_SCHEMA__ 校验并补齐默认参数。"""
    if not isinstance(params, dict):
        raise MotionValidationError("params 必须是 JSON 对象")
    schema_map = {str(item.get("key")): item for item in schema if item.get("key")}
    merged: dict[str, Any] = {}
    for key, spec in schema_map.items():
        val = params.get(key, spec.get("default"))
        ptype = spec.get("type", "text")
        if ptype == "number":
            try:
                num = float(val)
            except Exception as exc:
                raise MotionValidationError(f"参数 {key} 必须为数字，收到: {val!r}") from exc
            if spec.get("min_value") is not None and num < float(spec["min_value"]):
                raise MotionValidationError(f"参数 {key}={num} 小于下限 {spec['min_value']}")
            if spec.get("max_value") is not None and num > float(spec["max_value"]):
                raise MotionValidationError(f"参数 {key}={num} 大于上限 {spec['max_value']}")
            merged[key] = int(num) if float(num).is_integer() else num
        elif ptype == "color":
            s = str(val or "").strip()
            if not re.match(r"^(#[0-9a-fA-F]{3,8}|rgba?\([^)]+\))$", s):
                raise MotionValidationError(f"参数 {key} 色值格式非法: {s!r}")
            merged[key] = s
        elif ptype == "select":
            opts = [str(o) for o in (spec.get("options") or [])]
            s = str(val)
            if opts and s not in opts:
                raise MotionValidationError(f"参数 {key}={s!r} 不在允许选项 {opts} 中")
            merged[key] = s
        elif ptype == "boolean":
            merged[key] = bool(val)
        else:
            s = str(val if val is not None else "")
            if len(s) > 400:
                raise MotionValidationError(f"文本参数 {key} 超过 400 字符上限")
            merged[key] = s

    # 允许保留未在 schema 列出但为基本标量的扩展参数（如向后兼容），拒绝嵌套超大对象
    for key, val in params.items():
        if key not in merged:
            if isinstance(val, (str, int, float, bool)) or val is None:
                merged[key] = val
            else:
                raise MotionValidationError(f"未声明的复杂参数 {key} 不被允许")
    return merged


def compute_motion_cache_key(
    *,
    source_sha256: str,
    params: dict[str, Any],
    width: int,
    height: int,
    fps: int,
    total_frames: int,
    formats: list[str],
    engine_version: str = CUSTOM_MOTION_ENGINE_VERSION,
) -> str:
    """确定性渲染缓存键：源码、参数、分辨率、帧率、帧数、输出格式与引擎版本全部参与哈希。"""
    payload = {
        "source_sha256": source_sha256,
        "params": params,
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "total_frames": int(total_frames),
        "formats": sorted(set(formats)),
        "engine_version": engine_version,
    }
    return canonical_json_hash(payload)


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    """跨平台终止 Node 及其派生的 Chromium/FFmpeg 子进程树，防止残留。"""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _run_node_sandbox(
    job_payload: dict[str, Any],
    timeout_sec: int = DEFAULT_MOTION_TIMEOUT_SEC,
    on_proc: Optional[Callable[[Optional[subprocess.Popen]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> dict[str, Any]:
    if not RUNNER_SCRIPT.exists():
        raise RuntimeError(f"缺少原创动效渲染器脚本: {RUNNER_SCRIPT}")
    tmp_job_dir = Path(tempfile.mkdtemp(prefix="gcw_cm_job_"))
    job_file = tmp_job_dir / "job.json"
    job_file.write_text(json.dumps(job_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 仅传最小化安全环境变量，屏蔽所有 API 密钥与敏感凭据
    safe_env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "TEMP": os.environ.get("TEMP", tempfile.gettempdir()),
        "TMP": os.environ.get("TMP", tempfile.gettempdir()),
        "USERPROFILE": os.environ.get("USERPROFILE", ""),
        "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
        "HOMEDRIVE": os.environ.get("HOMEDRIVE", ""),
        "HOMEPATH": os.environ.get("HOMEPATH", ""),
    }

    out_log = tmp_job_dir / "node_stdout.log"
    err_log = tmp_job_dir / "node_stderr.log"
    try:
        with out_log.open("wb") as out_fh, err_log.open("wb") as err_fh:
            proc = subprocess.Popen(
                ["node", str(RUNNER_SCRIPT), str(job_file)],
                stdout=out_fh,
                stderr=err_fh,
                env=safe_env,
                cwd=str(ROOT_DIR),
            )
            if on_proc:
                on_proc(proc)
            t0 = time.monotonic()
            while proc.poll() is None:
                if cancel_event and cancel_event.is_set():
                    _kill_proc_tree(proc)
                    raise InterruptedError("原创动效渲染任务已取消")
                if time.monotonic() - t0 > timeout_sec:
                    _kill_proc_tree(proc)
                    raise TimeoutError(f"原创动效渲染超过安全时限 ({timeout_sec}s)，已强制中止")
                time.sleep(0.12)
            rc = proc.wait(timeout=5)
        stdout = out_log.read_text(encoding="utf-8", errors="replace") if out_log.exists() else ""
        stderr = err_log.read_text(encoding="utf-8", errors="replace") if err_log.exists() else ""
        if rc != 0:
            raise RuntimeError(f"原创动效渲染器退出码 {rc}: {(stderr or stdout)[-600:]}")
        lines = [ln.strip() for ln in stdout.splitlines() if ln.strip().startswith("{")]
        if not lines:
            raise RuntimeError(f"原创动效渲染器未返回结构化结果: {(stdout or stderr)[-400:]}")
        return json.loads(lines[-1])
    finally:
        if on_proc:
            on_proc(None)
        shutil.rmtree(tmp_job_dir, ignore_errors=True)


def inspect_custom_motion_schema(html_path: Path) -> dict[str, Any]:
    """在隔离沙箱中读取并校验动效源码的 __MOTION_SCHEMA__。"""
    source = html_path.read_text(encoding="utf-8")
    validate_custom_motion_source(source)
    with tempfile.TemporaryDirectory(prefix="gcw_cm_inspect_") as td:
        return _run_node_sandbox(
            {"htmlFile": str(html_path), "outDir": td, "inspectOnly": True},
            timeout_sec=30,
        )


def render_custom_motion(
    *,
    html_path: Path,
    params: dict[str, Any],
    width: int,
    height: int,
    fps: int,
    total_frames: int,
    formats: Optional[list[str]] = None,
    schema_hint: Optional[list[dict[str, Any]]] = None,
    use_cache: bool = True,
    timeout_sec: int = DEFAULT_MOTION_TIMEOUT_SEC,
    on_proc: Optional[Callable[[Optional[subprocess.Popen]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> dict[str, Any]:
    """校验、安全隔离渲染并缓存原创动效透明视频（ProRes 4444 MOV / VP9 WebM）。"""
    if width <= 0 or width > MAX_MOTION_WIDTH or height <= 0 or height > MAX_MOTION_HEIGHT:
        raise MotionValidationError(f"分辨率越界: {width}x{height}（上限 {MAX_MOTION_WIDTH}x{MAX_MOTION_HEIGHT}）")
    if fps < 15 or fps > 60:
        raise MotionValidationError(f"帧率越界: {fps}（允许 15..60）")
    if total_frames <= 0 or total_frames > MAX_MOTION_FRAMES:
        raise MotionValidationError(f"动效帧数越界: {total_frames}（上限 {MAX_MOTION_FRAMES} 帧）")

    req_formats = sorted(set(formats or ["mov"]))
    for f in req_formats:
        if f not in ("mov", "webm"):
            raise MotionValidationError(f"不支持的透明动效格式: {f}")

    source_text = html_path.read_text(encoding="utf-8")
    security_report = validate_custom_motion_source(source_text)
    source_sha256 = canonical_json_hash({"html": source_text})

    # 若调用方未提供 schema，则先在沙箱提取真实 __MOTION_SCHEMA__ 做参数严格校验
    schema_list = schema_hint
    if not schema_list:
        inspected = inspect_custom_motion_schema(html_path)
        schema_list = inspected.get("schema") or []
    validated_params = validate_params_against_schema(params or {}, schema_list)

    cache_key = compute_motion_cache_key(
        source_sha256=source_sha256,
        params=validated_params,
        width=width,
        height=height,
        fps=fps,
        total_frames=total_frames,
        formats=req_formats,
        engine_version=CUSTOM_MOTION_ENGINE_VERSION,
    )

    cache_dir = get_motion_cache_dir() / cache_key
    meta_file = cache_dir / "cache_meta.json"
    if use_cache and meta_file.exists():
        try:
            cached = json.loads(meta_file.read_text(encoding="utf-8"))
            cached_outputs = cached.get("outputs") or {}
            if all(Path(cached_outputs.get(fmt, "")).is_file() for fmt in req_formats):
                return {
                    **cached,
                    "cache_hit": True,
                    "cache_key": cache_key,
                    "security": security_report,
                }
        except Exception:
            pass

    # 未命中缓存：在并发信号量保护下写入临时目录，成功后再原子切入缓存目录，避免半成品污染缓存
    acquired = _RENDER_SEMAPHORE.acquire(timeout=timeout_sec)
    if not acquired:
        raise TimeoutError("原创动效渲染队列繁忙，等待并发槽位超时")
    staging_dir = Path(tempfile.mkdtemp(prefix=f"gcw_cm_stage_{cache_key[:8]}_"))
    try:
        sample_frames = sorted({max(0, min(total_frames - 1, int(total_frames * 0.25))), max(0, min(total_frames - 1, int(total_frames * 0.7)))})
        run_res = _run_node_sandbox(
            {
                "htmlFile": str(html_path),
                "outDir": str(staging_dir),
                "outputName": "motion",
                "width": width,
                "height": height,
                "fps": fps,
                "totalFrames": total_frames,
                "formats": req_formats,
                "params": validated_params,
                "sampleFrames": sample_frames,
            },
            timeout_sec=timeout_sec,
            on_proc=on_proc,
            cancel_event=cancel_event,
        )

        # 原子转移产物至缓存目录
        cache_dir.mkdir(parents=True, exist_ok=True)
        final_outputs: dict[str, str] = {}
        for fmt, src_fp in (run_res.get("outputs") or {}).items():
            dst = cache_dir / f"motion.{fmt}"
            shutil.copy2(src_fp, dst)
            final_outputs[fmt] = str(dst)

        final_samples: list[str] = []
        for idx, sp in enumerate(run_res.get("samplePngs") or []):
            dst = cache_dir / f"sample_{idx}.png"
            shutil.copy2(sp, dst)
            final_samples.append(str(dst))

        meta = {
            "ok": True,
            "cache_key": cache_key,
            "cache_hit": False,
            "engine_version": CUSTOM_MOTION_ENGINE_VERSION,
            "source_sha256": source_sha256,
            "width": width,
            "height": height,
            "fps": fps,
            "total_frames": total_frames,
            "duration_sec": run_res.get("durationSec"),
            "elapsed_sec": run_res.get("elapsedSec"),
            "schema": run_res.get("schema") or schema_list,
            "applied_params": validated_params,
            "outputs": final_outputs,
            "sample_pngs": final_samples,
            "probes": run_res.get("probes") or {},
            "sandbox": run_res.get("sandbox") or {},
            "security": security_report,
            "cached_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
    finally:
        _RENDER_SEMAPHORE.release()
        shutil.rmtree(staging_dir, ignore_errors=True)
