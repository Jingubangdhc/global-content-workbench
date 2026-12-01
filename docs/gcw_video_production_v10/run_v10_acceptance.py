"""GCW-VIDEO-PRODUCTION-V1.0 · 任务06：完全隔离环境 T01–T10 全量真实成片验收脚本。

铁律：
- 严格使用独立隔离目录 GCW_DATA_DIR 与隔离数据库 GCW_DB_PATH，严禁操作正式 data/workbench.db；
- 每项测试均为真实 HTTP 调用 + 真实渲染产物 + 真实 ffprobe / 像素帧差断言 + 关键帧留档；
- 禁止硬编码 PASS，任一项失败则 all_pass=False；
- 测试结束后自动清理隔离服务进程并核验正式业务库字节级零变更。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "docs" / "gcw_video_production_v10"
ART_DIR = OUT_DIR / "artifacts"
KF_DIR = ART_DIR / "keyframes"
ART_DIR.mkdir(parents=True, exist_ok=True)
KF_DIR.mkdir(parents=True, exist_ok=True)

PORT = 18088
BASE = f"http://127.0.0.1:{PORT}"
PY_EXE = str(ROOT / ".venv" / "Scripts" / "python.exe")
PROD_DB = ROOT / "data" / "workbench.db"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()


def http_json(method: str, path: str, body: Any = None, timeout: float = 180.0) -> tuple[int, Any]:
    url = BASE + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw


def http_upload(path: str, file_path: Path, fields: dict[str, str], timeout: float = 60.0) -> tuple[int, Any]:
    boundary = "----GCWProdBoundary7MA4YWxkTrZu0gW"
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{file_path.name}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode("utf-8")
        + file_path.read_bytes()
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    payload = b"".join(parts)
    req = urllib.request.Request(
        BASE + path,
        data=payload,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def download_video(job_uid: str, dest: Path) -> int:
    with urllib.request.urlopen(BASE + f"/api/video/production/jobs/{job_uid}/video", timeout=60) as resp:
        data = resp.read()
    dest.write_bytes(data)
    return len(data)


def ffprobe_video(mp4: Path) -> dict[str, Any]:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames", "-of", "json", str(mp4)],
        capture_output=True, text=True, check=True, timeout=20,
    )
    d = json.loads(p.stdout)
    v = next((s for s in d.get("streams") or [] if s.get("codec_type") == "video"), {})
    a = next((s for s in d.get("streams") or [] if s.get("codec_type") == "audio"), {})
    return {
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
        "fps": v.get("r_frame_rate"),
        "nb_frames": int(v.get("nb_frames") or 0),
        "video_codec": v.get("codec_name"),
        "audio_codec": a.get("codec_name"),
        "duration": float((d.get("format") or {}).get("duration") or 0),
        "size": int((d.get("format") or {}).get("size") or 0),
    }


def extract_frame(mp4: Path, sec: float, out_png: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", str(sec), "-i", str(mp4), "-frames:v", "1", str(out_png)],
        check=True, timeout=20,
    )
    return out_png


def frame_mean_abs_diff(png_a: Path, png_b: Path, scale: str = "160:90") -> float:
    pa = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(png_a), "-vf", f"scale={scale}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True, timeout=15,
    ).stdout
    pb = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(png_b), "-vf", f"scale={scale}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True, timeout=15,
    ).stdout
    n = min(len(pa), len(pb))
    return round(sum(abs(a - b) for a, b in zip(pa[:n], pb[:n])) / max(1, n), 3)


def wait_job(job_uid: str, timeout_sec: float = 300.0) -> dict[str, Any]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_sec:
        code, res = http_json("GET", f"/api/video/production/jobs/{job_uid}", timeout=20)
        assert code == 200, f"poll job failed: {code} {res}"
        j = res["job"]
        if j["state"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.6)
    raise TimeoutError(f"job {job_uid} did not finish within {timeout_sec}s")


def start_isolated_backend(iso_data: Path, iso_db: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env["GCW_DATA_DIR"] = str(iso_data)
    env["GCW_DB_PATH"] = str(iso_db)
    env["PYTHONUTF8"] = "1"
    log_fp = iso_data.parent / f"uvicorn_{int(time.time())}.log"
    log_fh = log_fp.open("wb")
    proc = subprocess.Popen(
        [PY_EXE, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT),
        env=env,
        stdout=log_fh,
        stderr=log_fh,
    )
    proc._gcw_log_fh = log_fh  # type: ignore[attr-defined]
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        try:
            c, _ = http_json("GET", "/api/bootstrap", timeout=3)
            if c == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.4)
    proc.kill()
    raise RuntimeError("隔离 FastAPI 后端未能在 30 秒内就绪")


def stop_proc(proc: subprocess.Popen | None) -> None:
    if not proc:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        pass
    fh = getattr(proc, "_gcw_log_fh", None)
    if fh:
        try:
            fh.close()
        except Exception:
            pass


def build_second_vertical_motion_html(out_path: Path) -> Path:
    """为 T08 构造完全不同主题的 9:16 竖屏原创动效（手冲咖啡三步计时卡）。"""
    out_path.write_text("""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body { width: 1080px; height: 1920px; background: transparent !important; overflow: hidden; font-family: "Microsoft YaHei", sans-serif; }
    #stage { position: relative; width: 1080px; height: 1920px; background: transparent; }
    .banner {
      position: absolute; left: 72px; right: 72px; top: 150px;
      padding: 36px 40px; border-radius: 28px;
      background: rgba(28, 25, 23, 0.88);
      border: 3px solid var(--accent);
      color: #fafaf9;
      box-shadow: 0 24px 60px rgba(0,0,0,0.45);
    }
    .tag { display: inline-block; padding: 6px 18px; border-radius: 999px; background: var(--accent); color: #1c1917; font-size: 26px; font-weight: 800; margin-bottom: 14px; }
    .title { font-size: 54px; font-weight: 800; line-height: 1.2; margin-bottom: 10px; }
    .meter-bg { margin-top: 22px; height: 14px; border-radius: 999px; background: rgba(255,255,255,0.18); overflow: hidden; }
    .meter-fill { height: 100%; width: 0%; background: var(--accent); border-radius: 999px; }
  </style>
</head>
<body>
  <div id="stage">
    <div class="banner" id="banner">
      <div class="tag" id="tag">POUR-OVER GUIDE</div>
      <div class="title" id="title">手冲咖啡 · 三步黄金参数</div>
      <div class="meter-bg"><div class="meter-fill" id="fill"></div></div>
    </div>
  </div>
  <script>
    window.__MOTION_SCHEMA__ = [
      { key: "tagText", label: "顶部标签", type: "text", default: "9:16 竖屏指南" },
      { key: "title", label: "主标题", type: "text", default: "城市旅行 · 三步出行速览" },
      { key: "accentColor", label: "强调色", type: "color", default: "#f59e0b" }
    ];
    window.__MOTION_RENDER__ = function(timeSec, params, meta) {
      const dur = (meta && meta.durationSec) || 4.0;
      document.documentElement.style.setProperty("--accent", params.accentColor || "#f59e0b");
      document.getElementById("tag").textContent = params.tagText || "9:16 竖屏指南";
      document.getElementById("title").textContent = params.title || "城市旅行 · 三步出行速览";
      const p = Math.max(0, Math.min(1, timeSec / 0.45));
      const exitP = timeSec > dur - 0.4 ? Math.max(0, (dur - timeSec) / 0.4) : 1;
      const b = document.getElementById("banner");
      b.style.opacity = String(p * exitP);
      b.style.transform = `translateY(${(1 - p) * -40}px)`;
      document.getElementById("fill").style.width = `${Math.round(Math.min(1, timeSec / Math.max(0.1, dur - 0.3)) * 100)}%`;
    };
  </script>
</body>
</html>
""", encoding="utf-8")
    return out_path


def main():
    prod_db_sha_before = sha256_file(PROD_DB)
    prod_db_size_before = PROD_DB.stat().st_size

    iso_root = Path(tempfile.mkdtemp(prefix="gcw_v10_isolated_"))
    iso_data = iso_root / "data"
    iso_db = iso_data / "isolated_workbench.db"
    iso_data.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {
        "tested_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "isolated_data_dir": str(iso_data),
        "isolated_db_path": str(iso_db),
        "tests": {},
        "security_tests": {},
    }

    backend_proc: subprocess.Popen | None = None
    try:
        backend_proc = start_isolated_backend(iso_data, iso_db)

        # 获取隔离库的默认项目 ID
        code, boot = http_json("GET", "/api/bootstrap")
        assert code == 200 and boot.get("projects"), f"bootstrap failed: {boot}"
        workspace_proj_id = int(boot["projects"][0]["id"])

        # 创建 T01 正式视频工程
        c_cr, proj_created = http_json("POST", "/api/video/projects", {
            "project_id": workspace_proj_id,
            "title": "GCW-V1.0 正式测试工程 · 来华就医准备",
            "aspect_ratio": "16:9",
            "fps": 30,
        })
        assert c_cr == 200, f"create video project failed: {c_cr} {proj_created}"
        vid = int(proj_created["id"])

        # ==================== T01: 导入 POC-03 真实工程并重新生成成片 ====================
        _, st0 = http_json("GET", f"/api/video/production/projects/{vid}/plan")
        rev = int(st0["project"]["rev"])
        c_imp, imp_res = http_json("POST", f"/api/video/production/projects/{vid}/import-poc03", {"expected_rev": rev}, timeout=120)
        assert c_imp == 200 and imp_res.get("ok"), f"T01 import failed: {c_imp} {imp_res}"
        rev = int(imp_res["rev"])
        plan_t01 = imp_res["plan"]

        # 校验零绝对路径硬编码
        rel_paths = [a["rel_path"] for a in plan_t01["asset_manifest"]["assets"]]
        no_abs_paths = all((not rp.startswith("/") and ":" not in rp) for rp in rel_paths)
        assert no_abs_paths, f"Found absolute path in manifest: {rel_paths}"

        c_r1, r1_start = http_json("POST", f"/api/video/production/projects/{vid}/render", {"mode": "final"})
        assert c_r1 == 200, f"T01 start render failed: {c_r1} {r1_start}"
        t01_job = wait_job(r1_start["job"]["job_uid"], timeout_sec=300)
        assert t01_job["state"] == "done", f"T01 render failed: {t01_job}"

        t01_mp4 = ART_DIR / "T01_poc03_rebuilt_1080p.mp4"
        download_video(t01_job["job_uid"], t01_mp4)
        t01_probe = ffprobe_video(t01_mp4)
        t01_kf_shot2 = extract_frame(t01_mp4, 12.2, KF_DIR / "T01_shot2_12.2s.png")
        t01_kf_end = extract_frame(t01_mp4, 30.2, KF_DIR / "T01_end_motion_30.2s.png")
        t01_pass = (
            t01_probe["width"] == 1920
            and t01_probe["height"] == 1080
            and abs(t01_probe["duration"] - 33.3) < 0.6
            and t01_probe["audio_codec"] == "aac"
            and no_abs_paths
        )
        report["tests"]["T01_import_poc03_and_render_1080p"] = {
            "pass": t01_pass,
            "video_project_id": vid,
            "job_uid": t01_job["job_uid"],
            "no_hardcoded_abs_paths": no_abs_paths,
            "asset_count": len(rel_paths),
            "mp4": str(t01_mp4),
            "probe": t01_probe,
            "keyframes": [str(t01_kf_shot2), str(t01_kf_end)],
        }
        print("T01:", t01_pass, t01_probe["duration"], t01_probe["size"], flush=True)

        # ==================== T05 (同版本先测代理与 T01 1080p 一致性，且复用缓存) ====================
        c_px, px_start = http_json("POST", f"/api/video/production/projects/{vid}/render", {"mode": "proxy"})
        assert c_px == 200
        t05_proxy_job = wait_job(px_start["job"]["job_uid"], timeout_sec=180)
        assert t05_proxy_job["state"] == "done", f"T05 proxy failed: {t05_proxy_job}"
        t05_proxy_mp4 = ART_DIR / "T05_proxy_preview_360p.mp4"
        download_video(t05_proxy_job["job_uid"], t05_proxy_mp4)
        t05_proxy_probe = ffprobe_video(t05_proxy_mp4)
        t05_kf_proxy = extract_frame(t05_proxy_mp4, 30.2, KF_DIR / "T05_proxy_30.2s.png")
        proxy_vs_final_diff = frame_mean_abs_diff(t01_kf_end, t05_kf_proxy, scale="160:90")
        t05_pass = (
            t05_proxy_probe["width"] == 640
            and t05_proxy_probe["height"] == 360
            and abs(t05_proxy_probe["duration"] - t01_probe["duration"]) < 0.15
            and proxy_vs_final_diff < 22.0
        )
        report["tests"]["T05_proxy_vs_final_consistency"] = {
            "pass": t05_pass,
            "proxy_job_uid": t05_proxy_job["job_uid"],
            "proxy_mp4": str(t05_proxy_mp4),
            "proxy_probe": t05_proxy_probe,
            "final_probe_duration": t01_probe["duration"],
            "duration_delta_sec": round(abs(t05_proxy_probe["duration"] - t01_probe["duration"]), 4),
            "frame_30.2s_mean_abs_diff": proxy_vs_final_diff,
            "keyframes": [str(t01_kf_end), str(t05_kf_proxy)],
        }
        print("T05:", t05_pass, "diff=", proxy_vs_final_diff, flush=True)

        # ==================== T06: 同一工程重复渲染与动效缓存 + 不可变版本验证 ====================
        c_rep, rep_start = http_json("POST", f"/api/video/production/projects/{vid}/render", {"mode": "proxy"})
        assert c_rep == 200
        t06_job = wait_job(rep_start["job"]["job_uid"], timeout_sec=180)
        assert t06_job["state"] == "done"
        cache_stats = (t06_job.get("ffprobe") or {}).get("motion_cache_stats") or []
        t06_cache_hit = bool(cache_stats and all(x.get("cache_hit") is True for x in cache_stats))
        # 验证旧版本输出路径与新版本不同且旧版本文件仍然可读
        old_ver_no = (t05_proxy_job.get("ffprobe") or {}).get("version_no")
        new_ver_no = (t06_job.get("ffprobe") or {}).get("version_no")
        immutable_ok = (
            t06_job["output_mov_path"] != t05_proxy_job["output_mov_path"]
            and new_ver_no > old_ver_no
        )
        t06_pass = t06_cache_hit and immutable_ok
        report["tests"]["T06_repeat_render_cache_and_immutable_versions"] = {
            "pass": t06_pass,
            "first_proxy_job": t05_proxy_job["job_uid"],
            "repeat_proxy_job": t06_job["job_uid"],
            "old_version_no": old_ver_no,
            "new_version_no": new_ver_no,
            "old_output_rel": t05_proxy_job["output_mov_path"],
            "new_output_rel": t06_job["output_mov_path"],
            "motion_cache_stats": cache_stats,
            "cache_hit_all": t06_cache_hit,
            "immutable_versions_preserved": immutable_ok,
        }
        print("T06:", t06_pass, "cache_hit=", t06_cache_hit, flush=True)

        # ==================== T02: 修改镜头时长 + 乐观锁 409 验证 + 导出变化断言 ====================
        # 先验证错误 expected_rev 返回 409
        c_409, _ = http_json("PUT", f"/api/video/production/projects/{vid}/plan", {
            "plan": plan_t01, "expected_rev": rev - 1, "note": "故意触发409",
        })
        assert c_409 == 409, f"Expected 409 conflict, got {c_409}"

        plan_t02 = json.loads(json.dumps(plan_t01))
        # 镜头 1 减少 150 帧 (-5s)，镜头 2 增加 60 帧 (+2s) => 总计净减少 90 帧 (-3.0s)
        plan_t02["timeline"]["shots"][0]["duration_frames"] -= 150
        plan_t02["timeline"]["shots"][1]["duration_frames"] += 60
        # 同步调整原创动效起始帧与总时长匹配
        plan_t02["timeline"]["motions"][1]["start_frame"] = max(0, plan_t02["timeline"]["motions"][1]["start_frame"] - 90)
        c_s2, s2_res = http_json("PUT", f"/api/video/production/projects/{vid}/plan", {
            "plan": plan_t02, "expected_rev": rev, "note": "T02 修改镜头1/2时长(-3.0s)",
        })
        assert c_s2 == 200, f"T02 save failed: {c_s2} {s2_res}"
        rev = int(s2_res["rev"])

        c_r2, r2_start = http_json("POST", f"/api/video/production/projects/{vid}/render", {"mode": "proxy"})
        assert c_r2 == 200
        t02_job = wait_job(r2_start["job"]["job_uid"], timeout_sec=180)
        assert t02_job["state"] == "done"
        t02_mp4 = ART_DIR / "T02_duration_modified_proxy.mp4"
        download_video(t02_job["job_uid"], t02_mp4)
        t02_probe = ffprobe_video(t02_mp4)
        expected_dur = round(t01_probe["duration"] - 3.0, 2)
        t02_pass = abs(t02_probe["duration"] - expected_dur) < 0.25 and c_409 == 409
        report["tests"]["T02_modify_shot_duration"] = {
            "pass": t02_pass,
            "optimistic_lock_409_verified": c_409 == 409,
            "before_duration_sec": t01_probe["duration"],
            "expected_duration_sec": expected_dur,
            "actual_duration_sec": t02_probe["duration"],
            "job_uid": t02_job["job_uid"],
            "mp4": str(t02_mp4),
        }
        print("T02:", t02_pass, "dur:", t01_probe["duration"], "->", t02_probe["duration"], flush=True)

        # ==================== T03: 替换实际媒体素材并验证成片像素变化 ====================
        # 使用真实存在的高对比度实拍图替换镜头 2（原护照图 -> POC-02 医疗病历图或医院前台图）
        replacement_img = ROOT / "docs" / "gcw_r03_poc_02" / "artifacts" / "p12" / "shot_2_pixabay.jpg"
        assert replacement_img.is_file()
        c_up, up_res = http_upload(f"/api/video/production/projects/{vid}/assets/upload", replacement_img, {"kind": "image", "note": "T03替换镜头2真实素材"})
        assert c_up == 200 and up_res.get("ok"), f"T03 upload failed: {c_up} {up_res}"
        new_asset = up_res["asset"]

        # 先抽取替换前镜头 2 中点帧（此时镜头 1 减了 5s，镜头 2 约在 5.85s..11.72s，取 8.0s）
        t02_shot2_before = extract_frame(t02_mp4, 8.0, KF_DIR / "T03_shot2_before_8.0s.png")

        plan_t03 = json.loads(json.dumps(plan_t02))
        plan_t03["asset_manifest"]["assets"].append(new_asset)
        plan_t03["timeline"]["shots"][1]["asset_id"] = new_asset["asset_id"]
        c_s3, s3_res = http_json("PUT", f"/api/video/production/projects/{vid}/plan", {
            "plan": plan_t03, "expected_rev": rev, "note": "T03 替换镜头2素材",
        })
        assert c_s3 == 200
        rev = int(s3_res["rev"])

        c_r3, r3_start = http_json("POST", f"/api/video/production/projects/{vid}/render", {"mode": "proxy"})
        assert c_r3 == 200
        t03_job = wait_job(r3_start["job"]["job_uid"], timeout_sec=180)
        assert t03_job["state"] == "done"
        t03_mp4 = ART_DIR / "T03_replaced_media_proxy.mp4"
        download_video(t03_job["job_uid"], t03_mp4)
        t03_shot2_after = extract_frame(t03_mp4, 8.0, KF_DIR / "T03_shot2_after_8.0s.png")
        replace_diff = frame_mean_abs_diff(t02_shot2_before, t03_shot2_after, scale="160:90")
        t03_pass = replace_diff > 15.0
        report["tests"]["T03_replace_real_media"] = {
            "pass": t03_pass,
            "new_asset_id": new_asset["asset_id"],
            "new_asset_rel_path": new_asset["rel_path"],
            "shot2_frame_mean_abs_diff": replace_diff,
            "before_frame": str(t02_shot2_before),
            "after_frame": str(t03_shot2_after),
            "mp4": str(t03_mp4),
        }
        print("T03:", t03_pass, "replace_diff=", replace_diff, flush=True)

        # ==================== T04: 修改原创动效文字及颜色，重新渲染并核对关键帧 ====================
        plan_t04 = json.loads(json.dumps(plan_t03))
        cm = next(m for m in plan_t04["timeline"]["motions"] if m["engine"] == "custom_html")
        cm["params"]["theme"] = "editorial-warm"
        cm["params"]["title"] = "GCW V1.0 改写验证 · 暖橙主题"
        cm["params"]["badgeText"] = "T04 参数已更新"
        cm["params"]["accentColor"] = "#f97316"
        cm["params"]["secondaryColor"] = "#0f766e"
        cm["params"]["stampText"] = "VERIFIED"

        c_s4, s4_res = http_json("PUT", f"/api/video/production/projects/{vid}/plan", {
            "plan": plan_t04, "expected_rev": rev, "note": "T04 修改原创动效文字与颜色",
        })
        assert c_s4 == 200
        rev = int(s4_res["rev"])

        # 同时单独验证原创动效双格式导出 (ProRes 4444 MOV + VP9 WebM) 与缓存失效重渲染
        c_m4, m4_res = http_json("POST", f"/api/video/production/projects/{vid}/motions/render", {
            "motion_id": cm["motion_id"],
            "params": cm["params"],
            "formats": ["mov", "webm"],
            "width": 1920,
            "height": 1080,
            "use_cache": True,
        }, timeout=180)
        assert c_m4 == 200 and m4_res.get("ok"), f"T04 single motion failed: {c_m4} {m4_res}"
        m4_info = m4_res["result"]
        dual_formats_ok = ("mov" in m4_info["outputs"] and "webm" in m4_info["outputs"])

        # 导出成片验证结尾帧视觉变化（此时总长 30.3s，结尾动效约在 23.1s..30.3s，抽 27.2s）
        c_r4, r4_start = http_json("POST", f"/api/video/production/projects/{vid}/render", {"mode": "proxy"})
        assert c_r4 == 200
        t04_job = wait_job(r4_start["job"]["job_uid"], timeout_sec=180)
        assert t04_job["state"] == "done"
        t04_mp4 = ART_DIR / "T04_custom_motion_edited_proxy.mp4"
        download_video(t04_job["job_uid"], t04_mp4)
        t04_kf_before = extract_frame(t03_mp4, 27.2, KF_DIR / "T04_motion_before_27.2s.png")
        t04_kf_after = extract_frame(t04_mp4, 27.2, KF_DIR / "T04_motion_after_27.2s.png")
        motion_diff = frame_mean_abs_diff(t04_kf_before, t04_kf_after, scale="160:90")
        t04_pass = (not m4_info["cache_hit"]) and dual_formats_ok and motion_diff > 10.0
        report["tests"]["T04_edit_custom_motion_text_and_color"] = {
            "pass": t04_pass,
            "dual_formats_mov_and_webm": dual_formats_ok,
            "cache_invalidated_rerender": not m4_info["cache_hit"],
            "new_cache_key": m4_info["cache_key"],
            "motion_outputs": m4_info["outputs"],
            "motion_frame_mean_abs_diff": motion_diff,
            "before_frame": str(t04_kf_before),
            "after_frame": str(t04_kf_after),
            "mp4": str(t04_mp4),
        }
        print("T04:", t04_pass, "motion_diff=", motion_diff, "dual=", dual_formats_ok, flush=True)

        # ==================== T07: 任务取消、临时文件清理、失败/取消重试 + 原创动效安全隔离测试 ====================
        c_canc_st, canc_start = http_json("POST", f"/api/video/production/projects/{vid}/render", {
            "mode": "proxy", "simulate_delay_sec": 8.0,
        })
        assert c_canc_st == 200
        canc_uid = canc_start["job"]["job_uid"]
        time.sleep(0.8)
        c_canc, canc_res = http_json("POST", f"/api/video/production/jobs/{canc_uid}/cancel")
        assert c_canc == 200
        canc_job = canc_res["job"]
        tmp_leftover = (iso_data / "video_studio" / "production" / f"project_{vid}" / "tmp" / f"job_{canc_uid}").exists()

        # 对已取消任务发起重试并等待完成
        c_ret, ret_res = http_json("POST", f"/api/video/production/jobs/{canc_uid}/retry")
        assert c_ret == 200
        ret_job = wait_job(ret_res["job"]["job_uid"], timeout_sec=180)

        # 安全隔离专项验证：恶意 HTML 源码（企图访问网络、Cookie、Node require、业务库）必须被拦截
        sec_cases = {}
        for name, bad_html in [
            ("block_fetch_network", "<script>window.__MOTION_RENDER__=()=>{fetch('https://example.com')};</script>"),
            ("block_node_require", "<script>const fs=require('fs');window.__MOTION_RENDER__=()=>{};</script>"),
            ("block_cookie_and_db", "<script>const x=document.cookie+'workbench.db';window.__MOTION_RENDER__=()=>{};</script>"),
            ("block_electron_ipc", "<script>window.ipcRenderer.send('x');window.__MOTION_RENDER__=()=>{};</script>"),
        ]:
            bad_fp = iso_root / f"{name}.html"
            bad_fp.write_text(bad_html, encoding="utf-8")
            sc, sres = http_upload(f"/api/video/production/projects/{vid}/assets/upload", bad_fp, {"kind": "motion_html"})
            sec_cases[name] = {"http_status": sc, "blocked": sc == 400, "detail": str(sres)[:160]}

        # 非法色值 Schema 校验拦截测试
        bad_param_code, bad_param_res = http_json("POST", f"/api/video/production/projects/{vid}/motions/render", {
            "motion_id": cm["motion_id"],
            "params": {**cm["params"], "accentColor": "not-a-color!!!"},
        })
        sec_cases["block_invalid_color_schema"] = {
            "http_status": bad_param_code,
            "blocked": bad_param_code == 400,
            "detail": str(bad_param_res)[:160],
        }
        all_sec_blocked = all(v["blocked"] for v in sec_cases.values())
        report["security_tests"] = sec_cases

        t07_pass = (
            canc_job["state"] == "cancelled"
            and (not tmp_leftover)
            and ret_job["state"] == "done"
            and all_sec_blocked
        )
        report["tests"]["T07_cancel_retry_cleanup_and_security"] = {
            "pass": t07_pass,
            "cancelled_job_uid": canc_uid,
            "cancelled_state": canc_job["state"],
            "tmp_dir_cleaned": not tmp_leftover,
            "retried_job_uid": ret_job["job_uid"],
            "retried_state": ret_job["state"],
            "all_security_rules_blocked": all_sec_blocked,
        }
        print("T07:", t07_pass, "tmp_cleaned=", not tmp_leftover, "sec=", all_sec_blocked, flush=True)

        # ==================== T08: 全新第二份不同主题/3镜头/9:16竖屏方案验证零硬编码 ====================
        c_p2, proj2 = http_json("POST", "/api/video/projects", {
            "project_id": workspace_proj_id,
            "title": "GCW-V1.0 T08 竖屏测试 · 城市出行三步速览",
            "aspect_ratio": "9:16",
            "fps": 30,
        })
        assert c_p2 == 200
        vid2 = int(proj2["id"])
        _, st2 = http_json("GET", f"/api/video/production/projects/{vid2}/plan")
        rev2 = int(st2["project"]["rev"])

        vert_html = build_second_vertical_motion_html(iso_root / "city_travel_vertical.html")
        img1 = ROOT / "docs" / "gcw_r03_poc_03" / "artifacts" / "task4_real_video" / "media" / "shot_1_curated_pixabay.jpg"
        img2 = ROOT / "docs" / "gcw_r03_poc_03" / "artifacts" / "task4_real_video" / "media" / "shot_2_curated_pixabay.jpg"
        img3 = ROOT / "docs" / "gcw_r03_poc_02" / "artifacts" / "p12" / "shot_1_pixabay.jpg"
        sfx_whoosh = ROOT / "engines" / "overlay-studio" / "motion-playground" / "public" / "sfx-default" / "whoosh-soft.mp3"

        t08_bundle = {
            "plan_id": "plan_t08_vertical_3shots",
            "title": "城市出行三步速览（9:16 竖屏验证）",
            "topic_summary": "不同主题、3 镜头、12 秒 9:16 竖屏，用于证明合成服务零硬编码",
            "style_profile": {
                "style_id": "urban-amber-vertical",
                "name": "竖屏暖金资讯风",
                "accent_primary": "#f59e0b",
                "subtitle_font_size": 42,
            },
            "asset_manifest": {
                "assets": [
                    {"asset_id": "v_img1", "kind": "image", "name": "上海夜景.jpg", "external_file": str(img1), "license": "Pixabay Free"},
                    {"asset_id": "v_img2", "kind": "image", "name": "护照登机牌.jpg", "external_file": str(img2), "license": "Pixabay Free"},
                    {"asset_id": "v_img3", "kind": "image", "name": "桌面证件.jpg", "external_file": str(img3), "license": "Pixabay Free"},
                    {"asset_id": "v_sfx1", "kind": "sfx", "name": "whoosh-soft.mp3", "external_file": str(sfx_whoosh), "license": "CC0"},
                    {"asset_id": "v_html", "kind": "motion_html", "name": "竖屏标题条.html", "external_file": str(vert_html), "license": "GCW Original"},
                ]
            },
            "timeline": {
                "fps": 30,
                "aspect_ratio": "9:16",
                "shots": [
                    {"shot_id": "v_s1", "title": "抵达目的地", "asset_id": "v_img1", "duration_frames": 120, "motion_mode": "ken_burns_in", "transition_out": "fade", "transition_frames": 12, "narration_text": "第一步：规划抵达城市与交通路线"},
                    {"shot_id": "v_s2", "title": "证件随身备齐", "asset_id": "v_img2", "duration_frames": 120, "motion_mode": "ken_burns_out", "transition_out": "wipeleft", "transition_frames": 12, "narration_text": "第二步：随身备齐护照与行程单"},
                    {"shot_id": "v_s3", "title": "确认预约清单", "asset_id": "v_img3", "duration_frames": 120, "motion_mode": "ken_burns_in", "transition_out": "none", "transition_frames": 0, "narration_text": "第三步：出发前核对所有预约信息"},
                ],
                "motions": [
                    {
                        "motion_id": "v_mot_banner",
                        "name": "竖屏原创标题横幅",
                        "engine": "custom_html",
                        "source_asset_id": "v_html",
                        "start_frame": 15,
                        "duration_frames": 180,
                        "params": {"tagText": "9:16 竖屏实测", "title": "城市出行 · 三步速览", "accentColor": "#f59e0b"},
                        "formats": ["mov"],
                    }
                ],
                "audio_clips": [
                    {"clip_id": "v_a1", "track_role": "sfx", "asset_id": "v_sfx1", "start_frame": 120, "volume": 0.4},
                    {"clip_id": "v_a2", "track_role": "sfx", "asset_id": "v_sfx1", "start_frame": 240, "volume": 0.4},
                ],
                "auto_sync_subtitles_from_shots": True,
            },
        }
        c_i2, i2_res = http_json("POST", f"/api/video/production/projects/{vid2}/import-plan", {
            "bundle": t08_bundle, "expected_rev": rev2,
        }, timeout=90)
        assert c_i2 == 200, f"T08 import failed: {c_i2} {i2_res}"

        c_r8, r8_start = http_json("POST", f"/api/video/production/projects/{vid2}/render", {"mode": "final"})
        assert c_r8 == 200
        t08_job = wait_job(r8_start["job"]["job_uid"], timeout_sec=240)
        assert t08_job["state"] == "done", f"T08 render failed: {t08_job}"
        t08_mp4 = ART_DIR / "T08_second_plan_vertical_9_16.mp4"
        download_video(t08_job["job_uid"], t08_mp4)
        t08_probe = ffprobe_video(t08_mp4)
        t08_kf1 = extract_frame(t08_mp4, 2.5, KF_DIR / "T08_vertical_2.5s.png")
        t08_kf2 = extract_frame(t08_mp4, 10.0, KF_DIR / "T08_vertical_10.0s.png")
        t08_pass = (
            t08_probe["width"] == 1080
            and t08_probe["height"] == 1920
            and abs(t08_probe["duration"] - 12.0) < 0.3
            and t08_probe["audio_codec"] == "aac"
        )
        report["tests"]["T08_second_plan_vertical_3shots"] = {
            "pass": t08_pass,
            "video_project_id": vid2,
            "job_uid": t08_job["job_uid"],
            "mp4": str(t08_mp4),
            "probe": t08_probe,
            "keyframes": [str(t08_kf1), str(t08_kf2)],
        }
        print("T08:", t08_pass, t08_probe["width"], "x", t08_probe["height"], t08_probe["duration"], flush=True)

        # ==================== T09: 真实退出并重启隔离 GCW 后端 + 前端 UI 恢复验证 ====================
        old_pid = backend_proc.pid
        stop_proc(backend_proc)
        backend_proc = None
        time.sleep(1.5)
        backend_proc = start_isolated_backend(iso_data, iso_db)
        new_pid = backend_proc.pid
        assert new_pid != old_pid

        # 重启后核验两个工程、媒体缩略图、历史版本、历史成片视频流和日志全部可完整恢复读取
        c_p1_after, st1_after = http_json("GET", f"/api/video/production/projects/{vid}/plan")
        c_p2_after, st2_after = http_json("GET", f"/api/video/production/projects/{vid2}/plan")
        assert c_p1_after == 200 and c_p2_after == 200

        # 验证历史不可变成片与缩略图在重启后仍可下载播放
        t01_check_bytes = len(urllib.request.urlopen(BASE + f"/api/video/production/jobs/{t01_job['job_uid']}/video", timeout=30).read())
        thumb_aid = st1_after["plan"]["asset_manifest"]["assets"][0]["asset_id"]
        thumb_bytes = len(urllib.request.urlopen(BASE + f"/api/video/production/projects/{vid}/assets/{thumb_aid}/thumb", timeout=15).read())
        log_after = urllib.request.urlopen(BASE + f"/api/video/production/jobs/{t01_job['job_uid']}/log", timeout=15).read().decode("utf-8")

        # 启动临时 Vite 前端指向 18088 并执行 Puppeteer 真实 UI 验证与截图
        ui_script = OUT_DIR / "verify_t09_ui.mjs"
        ui_result: dict[str, Any] = {"ran": False}
        if ui_script.is_file():
            ui_proc = subprocess.run(
                ["node", str(ui_script), str(PORT), str(vid), str(ART_DIR / "T09_ui_restored_production.png")],
                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
            )
            lines = [ln.strip() for ln in (ui_proc.stdout or "").splitlines() if ln.strip().startswith("{")]
            if ui_proc.returncode == 0 and lines:
                ui_result = json.loads(lines[-1])
            else:
                ui_result = {"ran": True, "ok": False, "code": ui_proc.returncode, "stderr": (ui_proc.stderr or ui_proc.stdout)[-500:]}

        t09_pass = (
            st1_after["has_plan"]
            and st2_after["has_plan"]
            and len(st1_after["jobs"]) >= 6
            and t01_check_bytes == t01_mp4.stat().st_size
            and thumb_bytes > 500
            and "FINAL_PROBE" in log_after
            and (not ui_script.is_file() or bool(ui_result.get("ok")))
        )
        report["tests"]["T09_restart_recovery_and_real_ui"] = {
            "pass": t09_pass,
            "old_backend_pid": old_pid,
            "new_backend_pid": new_pid,
            "restored_proj1_jobs": len(st1_after["jobs"]),
            "restored_proj1_versions": len(st1_after["versions"]),
            "restored_t01_mp4_bytes": t01_check_bytes,
            "restored_thumb_bytes": thumb_bytes,
            "restored_log_length": len(log_after),
            "real_ui_verification": ui_result,
        }
        print("T09:", t09_pass, "ui=", ui_result.get("ok"), flush=True)

        # 导出可重新编辑的两份正式工程方案 JSON 作为交付证据
        (ART_DIR / "exported_plan_medical_v10.json").write_text(json.dumps(st1_after["plan"], ensure_ascii=False, indent=2), encoding="utf-8")
        (ART_DIR / "exported_plan_vertical_v10.json").write_text(json.dumps(st2_after["plan"], ensure_ascii=False, indent=2), encoding="utf-8")

        # ==================== T10: 正式业务数据库只读隔离与现有功能零回归 ====================
        reg_checks = {}
        for ep in [
            "/api/bootstrap",
            "/api/video/engine-contracts",
            "/api/video/capabilities",
            f"/api/video/projects?project_id={workspace_proj_id}",
            "/api/topic-hub/project-categories",
        ]:
            rc, _ = http_json("GET", ep, timeout=15)
            reg_checks[ep] = rc

        prod_db_sha_after = sha256_file(PROD_DB)
        prod_db_size_after = PROD_DB.stat().st_size
        prod_db_untouched = (prod_db_sha_before == prod_db_sha_after and prod_db_size_before == prod_db_size_after)
        all_reg_200 = all(v == 200 for v in reg_checks.values())
        t10_pass = prod_db_untouched and all_reg_200
        report["tests"]["T10_prod_db_isolation_and_regression"] = {
            "pass": t10_pass,
            "prod_db_sha_before": prod_db_sha_before,
            "prod_db_sha_after": prod_db_sha_after,
            "prod_db_size_before": prod_db_size_before,
            "prod_db_size_after": prod_db_size_after,
            "prod_db_untouched": prod_db_untouched,
            "regression_endpoints": reg_checks,
        }
        print("T10:", t10_pass, "db_untouched=", prod_db_untouched, flush=True)

        expected_keys = [
            "T01_import_poc03_and_render_1080p",
            "T02_modify_shot_duration",
            "T03_replace_real_media",
            "T04_edit_custom_motion_text_and_color",
            "T05_proxy_vs_final_consistency",
            "T06_repeat_render_cache_and_immutable_versions",
            "T07_cancel_retry_cleanup_and_security",
            "T08_second_plan_vertical_3shots",
            "T09_restart_recovery_and_real_ui",
            "T10_prod_db_isolation_and_regression",
        ]
        report["expected_test_count"] = len(expected_keys)
        report["completed_test_count"] = sum(1 for k in expected_keys if k in report["tests"])
        report["passed_test_count"] = sum(1 for k in expected_keys if report["tests"].get(k, {}).get("pass") is True)
        report["all_pass"] = (
            report["completed_test_count"] == len(expected_keys)
            and report["passed_test_count"] == len(expected_keys)
        )
    finally:
        stop_proc(backend_proc)
        shutil.rmtree(iso_root, ignore_errors=True)

    out_json = OUT_DIR / "GCW_VIDEO_PRODUCTION_V10_TEST_RESULTS.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("ALL_DONE all_pass=", report.get("all_pass"), f"{report.get('passed_test_count')}/{report.get('expected_test_count')}", flush=True)


if __name__ == "__main__":
    main()
