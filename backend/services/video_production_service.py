"""GCW-VIDEO-PRODUCTION-V1.0 · 任务02/03：正式视频制作工程管理、导入与可配置 FFmpeg 自动合成服务。

核心设计原则：
- 零硬编码：不绑定医疗主题、不写死 5 镜头或 33.3s，支持任意分镜数量、横竖屏及自定义动效；
- 唯一整数帧时间基准：所有剪辑时长、xfade 偏移、动效入点、音频延迟、字幕起止均由 frames / fps 派生；
- 复用现有表结构：video_projects / video_render_versions / render_jobs / app_settings(expected_rev)；
- 不可变成片版本：每次导出落盘至独立版本目录，绝不覆盖历史成片；
- 完整任务生命周期：queued -> running -> done / failed / cancelled，支持实时进度、日志、取消杀进程树及临时目录清理、失败重试。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException

from backend.config import ROOT_DIR
from backend.db import get_conn
from backend.services.custom_motion_renderer import (
    _kill_proc_tree,
    inspect_custom_motion_schema,
    render_custom_motion,
)
from backend.services.video_production_contracts import (
    ASPECT_DIMENSIONS,
    CONTRACT_SCHEMA_VERSION,
    PRODUCTION_ENGINE_VERSION,
    PROXY_DIMENSIONS,
    AssetItem,
    AssetManifest,
    AudioClip,
    MotionAsset,
    MotionParamSchemaItem,
    ProductionPlan,
    StyleProfile,
    SubtitleCue,
    Timeline,
    TimelineShot,
    canonical_json_hash,
    frames_to_ass_time,
    frames_to_ms,
    frames_to_sec,
    frames_to_srt_time,
    get_project_workspace,
    resolve_project_rel_path,
    sanitize_rel_path,
    sec_to_frames,
    sha256_file,
)

# 活跃渲染任务注册表（用于实时取消与进程树清理）
_ACTIVE_JOBS_LOCK = threading.Lock()
_ACTIVE_JOBS: dict[str, dict[str, Any]] = {}


# ==================== 基础工具：ffprobe / 缩略图 / 修订号 ====================

def probe_media_file(path: Path) -> dict[str, Any]:
    """用 ffprobe 读取本地媒体元数据。"""
    p = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames,pix_fmt,sample_rate,channels",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
    )
    if p.returncode != 0:
        return {"ok": False, "error": (p.stderr or "")[-300:]}
    data = json.loads(p.stdout or "{}")
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fmt = data.get("format") or {}
    fps_num = None
    if v.get("r_frame_rate") and "/" in str(v["r_frame_rate"]):
        try:
            n, d = str(v["r_frame_rate"]).split("/", 1)
            if float(d) > 0 and float(n) > 0:
                fps_num = int(round(float(n) / float(d)))
        except Exception:
            fps_num = None
    return {
        "ok": True,
        "width": int(v["width"]) if v.get("width") else None,
        "height": int(v["height"]) if v.get("height") else None,
        "video_codec": v.get("codec_name"),
        "pix_fmt": v.get("pix_fmt"),
        "fps": fps_num,
        "nb_frames": int(v["nb_frames"]) if str(v.get("nb_frames", "")).isdigit() else None,
        "audio_codec": a.get("codec_name"),
        "sample_rate": int(a["sample_rate"]) if str(a.get("sample_rate", "")).isdigit() else None,
        "channels": int(a["channels"]) if str(a.get("channels", "")).isdigit() else None,
        "duration_sec": float(fmt.get("duration") or 0.0),
        "size_bytes": int(fmt.get("size") or (path.stat().st_size if path.exists() else 0)),
        "bit_rate": int(fmt["bit_rate"]) if str(fmt.get("bit_rate", "")).isdigit() else None,
        "raw": data,
    }


def generate_asset_thumbnail(video_project_id: int, asset_id: str, src_path: Path, kind: str) -> Optional[str]:
    """为图片/视频/透明动效生成 320px 宽 PNG 缩略图，存入工程 thumbs/ 目录。"""
    if kind not in ("image", "video", "motion_mov"):
        return None
    ws = get_project_workspace(video_project_id)
    thumb_rel = f"thumbs/{asset_id}.png"
    thumb_abs = ws / thumb_rel
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if kind in ("video", "motion_mov"):
        cmd += ["-ss", "0.5"]
    cmd += ["-i", str(src_path), "-vf", "scale=320:-2", "-frames:v", "1", str(thumb_abs)]
    p = subprocess.run(cmd, capture_output=True, timeout=20)
    if p.returncode != 0 and kind in ("video", "motion_mov"):
        # 若视频短于 0.5s，回退第 0 秒抽帧
        p = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src_path), "-vf", "scale=320:-2", "-frames:v", "1", str(thumb_abs)],
            capture_output=True, timeout=20,
        )
    return thumb_rel if p.returncode == 0 and thumb_abs.exists() else None


def _get_project_rev(conn, vid: int) -> int:
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (f"video_proj_rev_{vid}",)).fetchone()
    return int(row["value"]) if row and str(row["value"]).isdigit() else 1


def _bump_project_rev(conn, vid: int) -> int:
    nxt = _get_project_rev(conn, vid) + 1
    conn.execute(
        "INSERT INTO app_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (f"video_proj_rev_{vid}", str(nxt)),
    )
    return nxt


def _require_project_rev(conn, vid: int, expected_rev: Optional[int]) -> int:
    cur = _get_project_rev(conn, vid)
    if expected_rev is None:
        raise HTTPException(428, "修改制作方案需要提供 expected_rev")
    if int(expected_rev) != cur:
        raise HTTPException(409, f"并发冲突：当前工程修订号为 r{cur}，请求基于 r{expected_rev}")
    return cur


def _insert_immutable_version(
    conn,
    vid: int,
    source_type: str,
    payload_dict: dict[str, Any],
    note: str,
) -> tuple[int, int, str]:
    """在 video_render_versions 写入不可变版本快照，返回 (version_id, version_no, checksum)。"""
    row = conn.execute(
        "SELECT COALESCE(MAX(version_no), 0) AS mx FROM video_render_versions WHERE video_project_id = ?",
        (vid,),
    ).fetchone()
    ver_no = int(row["mx"]) + 1
    payload_str = json.dumps(payload_dict, ensure_ascii=False, sort_keys=True)
    checksum = canonical_json_hash(payload_dict)[:16]
    cur = conn.execute(
        """INSERT INTO video_render_versions(video_project_id, version_no, schema_version, source_type, overlay_json, checksum, note)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (vid, ver_no, CONTRACT_SCHEMA_VERSION, source_type, payload_str, checksum, note[:240]),
    )
    return int(cur.lastrowid), ver_no, checksum


def _plan_file_path(vid: int) -> Path:
    return get_project_workspace(vid) / "production_plan.json"


# ==================== 工程方案读写、素材上传与导入 ====================

def get_project_production_state(vid: int) -> dict[str, Any]:
    """读取视频工程完整制作方案、素材清单、渲染任务与不可变版本历史。"""
    conn = get_conn()
    try:
        proj = conn.execute("SELECT * FROM video_projects WHERE id = ?", (vid,)).fetchone()
        if not proj:
            raise HTTPException(404, f"未找到视频工程 #{vid}")
        proj_d = dict(proj)
        proj_d["rev"] = _get_project_rev(conn, vid)

        plan_file = _plan_file_path(vid)
        plan_obj: Optional[ProductionPlan] = None
        if plan_file.exists():
            plan_obj = ProductionPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))

        jobs = [
            dict(r)
            for r in conn.execute(
                """SELECT * FROM render_jobs
                   WHERE video_project_id = ? AND mode IN ('production_proxy', 'production_final', 'custom_motion')
                   ORDER BY id DESC LIMIT 40""",
                (vid,),
            ).fetchall()
        ]
        for j in jobs:
            if j.get("ffprobe_json"):
                try:
                    j["ffprobe"] = json.loads(j["ffprobe_json"])
                except Exception:
                    j["ffprobe"] = None

        versions = [
            {
                "id": r["id"],
                "version_no": r["version_no"],
                "schema_version": r["schema_version"],
                "source_type": r["source_type"],
                "checksum": r["checksum"],
                "note": r["note"],
                "created_at": r["created_at"],
            }
            for r in conn.execute(
                """SELECT id, version_no, schema_version, source_type, checksum, note, created_at
                   FROM video_render_versions WHERE video_project_id = ?
                   ORDER BY version_no DESC LIMIT 50""",
                (vid,),
            ).fetchall()
        ]

        return {
            "ok": True,
            "project": proj_d,
            "has_plan": plan_obj is not None,
            "plan": plan_obj.model_dump() if plan_obj else None,
            "summary": plan_obj.summary_dict() if plan_obj else None,
            "jobs": jobs,
            "versions": versions,
        }
    finally:
        conn.close()


def save_production_plan(
    vid: int,
    plan: ProductionPlan,
    expected_rev: Optional[int],
    note: str = "保存视频制作方案",
) -> dict[str, Any]:
    """原子保存制作方案（强制 expected_rev 乐观锁，更新 video_projects 并写入不可变版本快照）。"""
    # 验证工程内所有相对路径不越界且引用的核心文件存在
    for asset in plan.asset_manifest.assets:
        fp = resolve_project_rel_path(vid, asset.rel_path)
        if not fp.is_file():
            raise HTTPException(400, f"素材文件缺失: {asset.asset_id} ({asset.rel_path})")

    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM video_projects WHERE id = ?", (vid,)).fetchone()
        if not row:
            conn.rollback()
            raise HTTPException(404, f"未找到视频工程 #{vid}")
        _require_project_rev(conn, vid, expected_rev)

        # 若工程已关联原创文案版本，保持关联不丢失
        if row["original_version_id"] is not None and plan.original_version_id is None:
            plan.original_version_id = int(row["original_version_id"])

        plan_dict = plan.model_dump()
        plan_file = _plan_file_path(vid)
        tmp_file = plan_file.with_suffix(".json.tmp")
        tmp_file.write_text(json.dumps(plan_dict, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_file.replace(plan_file)

        duration_ms = frames_to_ms(plan.timeline.total_frames, plan.timeline.fps)
        ver_id, ver_no, checksum = _insert_immutable_version(conn, vid, "production_plan", plan_dict, note)
        conn.execute(
            """UPDATE video_projects
               SET aspect_ratio = ?, fps = ?, duration_ms = ?, current_version_id = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (plan.timeline.aspect_ratio, plan.timeline.fps, duration_ms, ver_id, vid),
        )
        new_rev = _bump_project_rev(conn, vid)
        conn.commit()
        return {
            "ok": True,
            "rev": new_rev,
            "version_id": ver_id,
            "version_no": ver_no,
            "checksum": checksum,
            "plan": plan_dict,
            "summary": plan.summary_dict(),
        }
    except HTTPException:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        raise HTTPException(500, f"保存制作方案失败：{e}")
    finally:
        conn.close()


def register_file_into_project(
    vid: int,
    src_path: Path,
    *,
    kind: str,
    asset_id: Optional[str] = None,
    display_name: Optional[str] = None,
    platform: str = "local",
    author: str = "",
    license_str: str = "Local / Royalty-Free",
    source_url: str = "",
    note: str = "",
    fps_default: int = 30,
) -> AssetItem:
    """将本地文件安全复制进指定工程工作目录，生成稳定 asset_id、缩略图与元数据（绝不保留外部绝对路径）。"""
    if not src_path.is_file():
        raise HTTPException(400, f"源文件不存在: {src_path}")
    ws = get_project_workspace(vid)
    aid = asset_id or f"ast_{uuid.uuid4().hex[:10]}"
    safe_ext = re.sub(r"[^a-zA-Z0-9.]", "", src_path.suffix.lower()) or ".bin"
    subdir = {
        "video": "media",
        "image": "media",
        "motion_mov": "motions",
        "motion_html": "motions",
        "audio": "audio",
        "sfx": "audio",
        "subtitle": "media",
    }.get(kind, "media")
    rel_path = f"{subdir}/{aid}{safe_ext}"
    dst_path = resolve_project_rel_path(vid, rel_path)
    shutil.copy2(src_path, dst_path)

    probe = probe_media_file(dst_path) if kind in ("video", "image", "audio", "sfx", "motion_mov") else {"ok": False}
    thumb_rel = generate_asset_thumbnail(vid, aid, dst_path, kind)
    fps_val = probe.get("fps") or fps_default
    dur_frames = sec_to_frames(probe["duration_sec"], fps_val) if probe.get("ok") and probe.get("duration_sec", 0) > 0 else None

    return AssetItem(
        asset_id=aid,
        kind=kind,  # type: ignore[arg-type]
        name=display_name or src_path.name,
        rel_path=rel_path,
        thumb_rel_path=thumb_rel,
        width=probe.get("width"),
        height=probe.get("height"),
        duration_frames=dur_frames,
        fps=fps_val if kind in ("video", "motion_mov") else None,
        size_bytes=dst_path.stat().st_size,
        sha256=sha256_file(dst_path),
        platform=platform,
        author=author,
        license=license_str,
        source_url=source_url,
        note=note,
    )


def import_poc03_into_project(vid: int, expected_rev: Optional[int]) -> dict[str, Any]:
    """将 POC-03 完整真实制作方案、5 镜头媒体、Overlay 透明 MOV、原创 HTML 动效、人声、BGM 与 CC0 音效导入正式工程。"""
    poc_dir = ROOT_DIR / "docs" / "gcw_r03_poc_03" / "artifacts" / "task4_real_video"
    manifest_path = poc_dir / "material_manifest.json"
    audio_tl_path = poc_dir / "audio_timeline.json"
    timeline_path = poc_dir / "timeline_data.json"
    custom_html_src = ROOT_DIR / "docs" / "gcw_r03_poc_03" / "custom_motion_medical_flow.html"
    custom_job_path = poc_dir / "motions" / "job_task4_custom_motion.json"
    overlay_job_path = poc_dir / "motions" / "job_overlay_chapter_bar.json"

    for p in (manifest_path, audio_tl_path, timeline_path, custom_html_src):
        if not p.is_file():
            raise HTTPException(404, f"缺少 POC-03 参考资产: {p}")

    raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_audio = json.loads(audio_tl_path.read_text(encoding="utf-8"))
    raw_tl = json.loads(timeline_path.read_text(encoding="utf-8"))
    fps = 30

    assets: list[AssetItem] = []
    shots: list[TimelineShot] = []
    subtitle_cues: list[SubtitleCue] = []
    audio_clips: list[AudioClip] = []
    motions: list[MotionAsset] = []

    transitions = ["fade", "wipeleft", "fade", "smoothleft", "none"]
    trans_frames_default = sec_to_frames(0.45, fps)

    # 1. 导入 5 镜头实拍素材（全部复制到工程内，使用稳定 ID 与相对路径）
    cursor_frame = 0
    shot_start_frames: dict[int, int] = {}
    for idx, seg in enumerate(raw_audio["segments"]):
        sid = int(seg["shot_id"])
        shot_meta = raw_manifest["shots"][sid - 1]
        sel = shot_meta["selected_asset"]
        src_file = Path(sel["local_file"])
        kind = "video" if sel["kind"] == "video" else "image"
        aid = f"ast_shot_{sid:02d}"
        item = register_file_into_project(
            vid,
            src_file,
            kind=kind,
            asset_id=aid,
            display_name=f"镜头{sid}_{src_file.name}",
            platform=sel.get("platform") or "pixabay",
            author=sel.get("author") or "",
            license_str=sel.get("license") or "Pixabay Free Content License",
            source_url=sel.get("url") or "",
            note=sel.get("visual_review") or shot_meta.get("scene_name") or "",
            fps_default=fps,
        )
        assets.append(item)
        dur_f = max(30, sec_to_frames(seg["shot_duration"], fps))
        shot_start_frames[sid] = cursor_frame
        motion_mode = "auto" if kind == "video" else ("blur_bg" if sid == 5 else "ken_burns_in")
        shots.append(
            TimelineShot(
                shot_id=f"shot_{sid:02d}",
                title=shot_meta.get("scene_name") or f"镜头 {sid}",
                asset_id=aid,
                duration_frames=dur_f,
                source_in_frame=0,
                motion_mode=motion_mode,  # type: ignore[arg-type]
                transition_out=transitions[idx] if idx < len(transitions) else "fade",
                transition_frames=trans_frames_default if idx < len(raw_audio["segments"]) - 1 else 0,
                narration_text=seg["text"],
                chapter_label=seg.get("chapter") or f"章节{sid}",
            )
        )
        # 字幕条目按整数帧精确计算
        lead_f = sec_to_frames(seg.get("lead_pause", 0.3), fps)
        speech_f = max(15, sec_to_frames(seg["speech_duration"] + 0.25, fps))
        subtitle_cues.append(
            SubtitleCue(
                cue_id=f"sub_{sid:02d}",
                start_frame=cursor_frame + lead_f,
                duration_frames=min(speech_f, max(15, dur_f - lead_f)),
                text=seg["text"],
            )
        )
        cursor_frame += dur_f

    total_frames = cursor_frame

    # 2. 导入音频（中文人声旁白 + 环境 BGM + Kenney CC0 音效）
    voice_item = register_file_into_project(
        vid, Path(raw_audio["full_voice_wav"]), kind="audio", asset_id="ast_voice_main",
        display_name="中文人声旁白.wav", platform="local_sapi", license_str="Windows SAPI Local Free",
    )
    bgm_item = register_file_into_project(
        vid, Path(raw_audio["bgm_wav"]), kind="audio", asset_id="ast_bgm_ambient",
        display_name="环境铺底音乐.wav", platform="local_procedural", license_str="CC0 / Local Procedural",
    )
    assets.extend([voice_item, bgm_item])
    audio_clips.append(AudioClip(clip_id="aud_voice", track_role="voiceover", asset_id="ast_voice_main", start_frame=0, volume=1.15, purpose="主旁白"))
    audio_clips.append(AudioClip(clip_id="aud_bgm", track_role="bgm", asset_id="ast_bgm_ambient", start_frame=0, volume=0.38, loop=True, purpose="环境铺底BGM"))

    sfx_seen: dict[str, str] = {}
    for s_idx, sfx in enumerate(raw_tl["tracks"].get("A3_sfx") or [], 1):
        sfp = Path(sfx["file"])
        if not sfp.is_file():
            continue
        key = sfp.name
        if key not in sfx_seen:
            sfx_aid = f"ast_sfx_{len(sfx_seen) + 1:02d}"
            sfx_item = register_file_into_project(
                vid, sfp, kind="sfx", asset_id=sfx_aid, display_name=sfp.name,
                platform="overlay_studio_sfx", author="Kenney.nl", license_str="CC0 (Creative Commons Zero)",
            )
            assets.append(sfx_item)
            sfx_seen[key] = sfx_aid
        audio_clips.append(
            AudioClip(
                clip_id=f"sfx_{s_idx:02d}",
                track_role="sfx",
                asset_id=sfx_seen[key],
                start_frame=sec_to_frames(sfx["time_sec"], fps),
                volume=float(sfx.get("gain", 0.28)),
                purpose=sfx.get("purpose", ""),
            )
        )

    # 3. 导入既有 Overlay Studio 透明 MOV（chapter-bar）
    ov_movs = sorted((poc_dir / "motions").glob("chapter-bar*.mov"), key=lambda p: p.stat().st_mtime, reverse=True)
    if ov_movs:
        ov_item = register_file_into_project(
            vid, ov_movs[0], kind="motion_mov", asset_id="ast_overlay_chapterbar",
            display_name="Overlay_ChapterBar_透明.mov", platform="overlay_studio", license_str="Internal Overlay Studio v1.4.0",
        )
        assets.append(ov_item)
        ov_params = {}
        if overlay_job_path.is_file():
            ov_params = (json.loads(overlay_job_path.read_text(encoding="utf-8-sig"))).get("params") or {}
        motions.append(
            MotionAsset(
                motion_id="mot_overlay_chapterbar",
                name="Overlay Studio · 顶部章节导航条",
                engine="overlay_studio",
                effect_id="chapter-bar",
                pre_rendered_asset_id="ast_overlay_chapterbar",
                start_frame=0,
                duration_frames=total_frames,
                params=ov_params,
                formats=["mov"],
                enabled=True,
            )
        )

    # 4. 导入原创参数化 HTML 动效源码 + Schema + 参数
    cm_item = register_file_into_project(
        vid, custom_html_src, kind="motion_html", asset_id="ast_custom_medical_flow",
        display_name="原创三步资料核对流线动效.html", platform="gcw_ai_custom", license_str="GCW Original",
    )
    assets.append(cm_item)
    cm_schema_raw = inspect_custom_motion_schema(resolve_project_rel_path(vid, cm_item.rel_path)).get("schema") or []
    cm_schema = [MotionParamSchemaItem(**s) for s in cm_schema_raw]
    cm_params = {}
    if custom_job_path.is_file():
        cm_params = (json.loads(custom_job_path.read_text(encoding="utf-8-sig"))).get("params") or {}
    shot5_start = shot_start_frames.get(5, max(0, total_frames - 213))
    shot5_dur = max(30, total_frames - shot5_start)
    motions.append(
        MotionAsset(
            motion_id="mot_custom_medical_flow",
            name="原创动效 · 来华就医三步资料核对卡",
            engine="custom_html",
            source_rel_path=cm_item.rel_path,
            start_frame=shot5_start,
            duration_frames=shot5_dur,
            params_schema=cm_schema,
            params=cm_params,
            formats=["mov"],
            enabled=True,
        )
    )

    plan = ProductionPlan(
        plan_id=f"plan_poc03_{uuid.uuid4().hex[:8]}",
        title="外国人来中国看病前，需要准备哪些资料？",
        topic_summary="跨国来华就医行前三大核心资料科普指南（POC-03 正式工程化导入版）",
        script_text=" ".join(s["text"] for s in raw_audio["segments"]),
        style_profile=StyleProfile(
            style_id="clinical-editorial-blue",
            name="临床编辑商业科普风",
            atlas_refs=["2-5d-parallax"],
            accent_primary="#22d3ee",
            accent_secondary="#34d399",
            subtitle_font="Microsoft YaHei",
            subtitle_font_size=46,
            default_transition="fade",
            default_transition_frames=trans_frames_default,
        ),
        asset_manifest=AssetManifest(assets=assets),
        timeline=Timeline(
            fps=fps,
            aspect_ratio="16:9",
            shots=shots,
            motions=motions,
            audio_clips=audio_clips,
            subtitle_cues=subtitle_cues,
        ),
        blocked_capabilities=[
            {"capability": "云端商业神经 TTS", "status": "BLOCKED_BY_COST", "fallback": "Windows SAPI 本地中文语音"},
            {"capability": "商业 AI 生成配乐", "status": "BLOCKED_BY_COST", "fallback": "本地程序化温暖环境铺底 BGM"},
        ],
    )
    return save_production_plan(vid, plan, expected_rev, note="导入 POC-03 完整真实制作方案与媒体")


def import_generic_plan_bundle(
    vid: int,
    bundle: dict[str, Any],
    expected_rev: Optional[int],
) -> dict[str, Any]:
    """通用制作方案导入器：接收任意符合契约的方案 JSON（支持把 external_file 字段自动拷贝进工程相对路径）。"""
    fps = int(((bundle.get("timeline") or {}).get("fps")) or 30)
    raw_assets = (bundle.get("asset_manifest") or {}).get("assets") or []
    assets: list[AssetItem] = []

    for a in raw_assets:
        ext_fp = a.get("external_file")
        if ext_fp:
            item = register_file_into_project(
                vid,
                Path(ext_fp),
                kind=a["kind"],
                asset_id=a.get("asset_id"),
                display_name=a.get("name"),
                platform=a.get("platform") or "local",
                author=a.get("author") or "",
                license_str=a.get("license") or "Local / Royalty-Free",
                source_url=a.get("source_url") or "",
                note=a.get("note") or "",
                fps_default=fps,
            )
            assets.append(item)
        else:
            assets.append(AssetItem(**a))

    # 若有 custom_html 动效未填 schema，自动在沙箱提取 __MOTION_SCHEMA__
    raw_motions = (bundle.get("timeline") or {}).get("motions") or []
    motions: list[MotionAsset] = []
    asset_map = {a.asset_id: a for a in assets}
    for m in raw_motions:
        m_copy = dict(m)
        if m_copy.get("engine") == "custom_html":
            if not m_copy.get("source_rel_path") and m_copy.get("source_asset_id") in asset_map:
                m_copy["source_rel_path"] = asset_map[m_copy["source_asset_id"]].rel_path
            if m_copy.get("source_rel_path") and not m_copy.get("params_schema"):
                hp = resolve_project_rel_path(vid, m_copy["source_rel_path"])
                sc = inspect_custom_motion_schema(hp).get("schema") or []
                m_copy["params_schema"] = sc
        motions.append(MotionAsset(**m_copy))

    tl_raw = dict(bundle.get("timeline") or {})
    tl_raw["motions"] = [m.model_dump() for m in motions]

    plan = ProductionPlan(
        plan_id=bundle.get("plan_id") or f"plan_{uuid.uuid4().hex[:8]}",
        title=bundle.get("title") or "自定义视频制作方案",
        topic_summary=bundle.get("topic_summary") or "",
        original_version_id=bundle.get("original_version_id"),
        script_text=bundle.get("script_text") or "",
        style_profile=StyleProfile(**(bundle.get("style_profile") or {})),
        asset_manifest=AssetManifest(assets=assets),
        timeline=Timeline(**tl_raw),
        blocked_capabilities=bundle.get("blocked_capabilities") or [],
        notes=bundle.get("notes") or "",
    )
    return save_production_plan(vid, plan, expected_rev, note=f"导入制作方案：{plan.title}")


# ==================== 正式可配置 FFmpeg 自动合成引擎 ====================

def _update_job_db(
    job_uid: str,
    *,
    state: Optional[str] = None,
    progress: Optional[int] = None,
    message: Optional[str] = None,
    output_path: Optional[str] = None,
    ffprobe_obj: Optional[dict[str, Any]] = None,
    error_message: Optional[str] = None,
    mark_start: bool = False,
    mark_end: bool = False,
) -> None:
    conn = get_conn()
    try:
        sets: list[str] = []
        vals: list[Any] = []
        if state is not None:
            sets.append("state = ?")
            vals.append(state)
        if progress is not None:
            sets.append("progress = ?")
            vals.append(int(max(0, min(100, progress))))
        if message is not None:
            sets.append("progress_message = ?")
            vals.append(message[:400])
        if output_path is not None:
            sets.append("output_mov_path = ?")
            vals.append(output_path)
        if ffprobe_obj is not None:
            sets.append("ffprobe_json = ?")
            vals.append(json.dumps(ffprobe_obj, ensure_ascii=False))
        if error_message is not None:
            sets.append("error_message = ?")
            vals.append(error_message[:1200])
        if mark_start:
            sets.append("started_at = CURRENT_TIMESTAMP")
        if mark_end:
            sets.append("ended_at = CURRENT_TIMESTAMP")
        if sets:
            vals.append(job_uid)
            conn.execute(f"UPDATE render_jobs SET {', '.join(sets)} WHERE job_uid = ?", vals)
            conn.commit()
    finally:
        conn.close()


def _write_ass_subtitles(
    out_ass: Path,
    plan: ProductionPlan,
    width: int,
    height: int,
) -> bool:
    """根据整数帧字幕条目与目标画幅动态生成 ASS 字幕文件。"""
    fps = plan.timeline.fps
    cues = list(plan.timeline.subtitle_cues)
    if (not cues or plan.timeline.auto_sync_subtitles_from_shots) and any(s.narration_text.strip() for s in plan.timeline.shots):
        layout = plan.timeline.compute_shot_layout()
        cues = []
        for idx, (shot, lay) in enumerate(zip(plan.timeline.shots, layout), 1):
            if shot.narration_text.strip():
                cues.append(SubtitleCue(
                    cue_id=f"auto_{idx:02d}",
                    start_frame=lay["start_frame"] + min(6, lay["duration_frames"] // 10),
                    duration_frames=max(10, lay["duration_frames"] - min(12, lay["duration_frames"] // 5)),
                    text=shot.narration_text.strip(),
                ))
    if not cues:
        return False

    st = plan.style_profile
    scale_factor = height / 1080.0 if height <= width else width / 1080.0
    font_size = max(18, int(round(st.subtitle_font_size * scale_factor)))
    margin_v = max(24, int(round(height * 0.055)))
    margin_lr = max(24, int(round(width * 0.06)))
    outline_px = max(4, int(round(12 * scale_factor)))

    header = f"""[Script Info]
Title: {plan.title}
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 1
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{st.subtitle_font},{font_size},{st.subtitle_primary_color},&H0022D3EE,&H000B1426,{st.subtitle_back_color},1,0,0,0,100,100,1.2,0,3,{outline_px},0,2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for c in cues:
        t0 = frames_to_ass_time(c.start_frame, fps)
        t1 = frames_to_ass_time(c.start_frame + c.duration_frames, fps)
        safe_txt = c.text.replace("\r", "").replace("\n", "\\N")
        lines.append(f"Dialogue: 0,{t0},{t1},Main,,0,0,0,,{safe_txt}")
    out_ass.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return True


def _run_cancellable_ffmpeg(
    cmd: list[str],
    log_lines: list[str],
    label: str,
    job_ctx: dict[str, Any],
    timeout_sec: int = 300,
) -> None:
    cancel_ev: threading.Event = job_ctx["cancel_event"]
    if cancel_ev.is_set():
        raise InterruptedError("任务已被用户取消")
    t0 = time.monotonic()
    log_lines.append(f"[{time.strftime('%H:%M:%S')}] === {label} ===")
    log_lines.append("CMD: " + " ".join(cmd))

    err_log = job_ctx["tmp_dir"] / f"ff_{uuid.uuid4().hex[:8]}.log"
    with err_log.open("wb") as err_fh:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=err_fh,
        )
        job_ctx["proc"] = proc
        try:
            while proc.poll() is None:
                if cancel_ev.is_set():
                    _kill_proc_tree(proc)
                    log_lines.append(f"[{time.strftime('%H:%M:%S')}] CANCELLED {label}")
                    raise InterruptedError("渲染任务已取消")
                if time.monotonic() - t0 > timeout_sec:
                    _kill_proc_tree(proc)
                    raise TimeoutError(f"FFmpeg 步骤 {label} 超时 ({timeout_sec}s)")
                time.sleep(0.1)
            rc = proc.wait(timeout=5)
        finally:
            job_ctx["proc"] = None
    stderr = err_log.read_text(encoding="utf-8", errors="replace") if err_log.exists() else ""
    dt = round(time.monotonic() - t0, 2)
    log_lines.append(f"EXIT={rc} ELAPSED={dt}s")
    if stderr:
        log_lines.append("STDERR_TAIL:\n" + stderr[-600:])
    if rc != 0:
        raise RuntimeError(f"FFmpeg {label} 失败 (code={rc}): {stderr[-400:]}")


def _execute_production_render(
    job_uid: str,
    vid: int,
    version_id: int,
    version_no: int,
    plan: ProductionPlan,
    render_mode: str,  # 'proxy' | 'final'
    aspect_ratio: str,
    simulate_delay_sec: float = 0.0,
) -> None:
    """后台可配置 FFmpeg 完整合成管线。"""
    ws = get_project_workspace(vid)
    out_dir = ws / "renders" / f"v{version_no:03d}_{render_mode}_{job_uid[:8]}"
    tmp_dir = ws / "tmp" / f"job_{job_uid}"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    log_file = out_dir / "render.log"
    log_lines: list[str] = [
        f"GCW-VIDEO-PRODUCTION-V1.0 Render Log",
        f"job_uid={job_uid} video_project_id={vid} version=v{version_no} mode={render_mode} aspect={aspect_ratio}",
    ]

    cancel_ev = threading.Event()
    job_ctx: dict[str, Any] = {"cancel_event": cancel_ev, "proc": None, "tmp_dir": tmp_dir, "out_dir": out_dir}
    with _ACTIVE_JOBS_LOCK:
        _ACTIVE_JOBS[job_uid] = job_ctx

    # 固化本版本方案快照（不可变留档）
    (out_dir / "plan_snapshot.json").write_text(
        json.dumps(plan.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    try:
        _update_job_db(job_uid, state="running", progress=3, message="初始化合成参数与时间轴", mark_start=True)
        if simulate_delay_sec > 0:
            # 仅用于可控测试取消路径的短暂延时，每次 0.1s 检查取消信号
            deadline = time.monotonic() + simulate_delay_sec
            while time.monotonic() < deadline:
                if cancel_ev.is_set():
                    raise InterruptedError("任务在预处理阶段已取消")
                time.sleep(0.1)

        if not plan.timeline.shots:
            raise ValueError("制作方案时间轴中至少需要 1 个分镜镜头")

        fps = plan.timeline.fps
        width, height = PROXY_DIMENSIONS[aspect_ratio] if render_mode == "proxy" else ASPECT_DIMENSIONS[aspect_ratio]
        layout = plan.timeline.compute_shot_layout()
        total_frames = plan.timeline.total_frames
        total_dur_sec = frames_to_sec(total_frames, fps)
        st = plan.style_profile
        asset_map = {a.asset_id: a for a in plan.asset_manifest.assets}

        # 阶段 1：渲染/解析透明动效层（原创 HTML 动效走隔离沙箱 + 渲染缓存）
        _update_job_db(job_uid, progress=10, message="渲染与校验透明动效层")
        motion_layers: list[dict[str, Any]] = []
        motion_cache_stats: list[dict[str, Any]] = []
        for m in plan.timeline.motions:
            if not m.enabled:
                continue
            if cancel_ev.is_set():
                raise InterruptedError("渲染任务已取消")
            if m.engine == "custom_html":
                if not m.source_rel_path:
                    raise ValueError(f"原创动效 {m.motion_id} 缺少 source_rel_path")
                html_abs = resolve_project_rel_path(vid, m.source_rel_path)
                cm_res = render_custom_motion(
                    html_path=html_abs,
                    params=m.params,
                    width=width,
                    height=height,
                    fps=fps,
                    total_frames=m.duration_frames,
                    formats=["mov"],
                    schema_hint=[s.model_dump() for s in m.params_schema] if m.params_schema else None,
                    use_cache=True,
                    on_proc=lambda p: job_ctx.__setitem__("proc", p),
                    cancel_event=cancel_ev,
                )
                mov_fp = Path(cm_res["outputs"]["mov"])
                motion_layers.append({
                    "motion_id": m.motion_id,
                    "engine": "custom_html",
                    "path": mov_fp,
                    "start_frame": m.start_frame,
                    "duration_frames": m.duration_frames,
                    "needs_scale": False,
                })
                motion_cache_stats.append({
                    "motion_id": m.motion_id,
                    "cache_key": cm_res["cache_key"],
                    "cache_hit": cm_res["cache_hit"],
                    "elapsed_sec": cm_res.get("elapsed_sec"),
                })
                log_lines.append(f"CUSTOM_MOTION {m.motion_id}: cache_hit={cm_res['cache_hit']} key={cm_res['cache_key'][:12]} file={mov_fp}")
            elif m.engine == "overlay_studio":
                if m.pre_rendered_asset_id and m.pre_rendered_asset_id in asset_map:
                    ov_abs = resolve_project_rel_path(vid, asset_map[m.pre_rendered_asset_id].rel_path)
                    if ov_abs.is_file():
                        motion_layers.append({
                            "motion_id": m.motion_id,
                            "engine": "overlay_studio",
                            "path": ov_abs,
                            "start_frame": m.start_frame,
                            "duration_frames": m.duration_frames,
                            "needs_scale": True,
                        })
                        log_lines.append(f"OVERLAY_MOTION {m.motion_id}: pre_rendered={ov_abs}")

        # 阶段 2：逐镜头标准化（1..N 通用支持）
        _update_job_db(job_uid, progress=25, message=f"标准化 {len(layout)} 个分镜素材 ({width}x{height})")
        shot_files: list[Path] = []
        scrim_h = max(48, int(round(height * 0.175)))
        scrim_y = height - scrim_h
        preset = "ultrafast" if render_mode == "proxy" else "fast"
        crf_mid = "26" if render_mode == "proxy" else "19"

        for idx, (shot, lay) in enumerate(zip(plan.timeline.shots, layout)):
            asset = asset_map[shot.asset_id]
            src_abs = resolve_project_rel_path(vid, asset.rel_path)
            out_clip = tmp_dir / f"shot_{idx:03d}.mp4"
            clip_frames = lay["render_frames"]
            clip_dur = frames_to_sec(clip_frames, fps)

            grade = f"eq=contrast={st.video_contrast}:saturation={st.video_saturation}:brightness={st.video_brightness}"
            scrim = f",drawbox=x=0:y={scrim_y}:w={width}:h={scrim_h}:color=black@{st.bottom_scrim_opacity}:t=fill" if st.bottom_scrim_opacity > 0 else ""

            if asset.kind == "video":
                trim_ss = frames_to_sec(shot.source_in_frame, fps)
                extra_blur = ",gblur=sigma=5,eq=brightness=-0.12" if shot.motion_mode == "blur_bg" else ""
                vf = (
                    f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                    f"crop={width}:{height},fps={fps},format=yuv420p,{grade}{extra_blur}{scrim}"
                )
                cmd = ["ffmpeg", "-y"]
                if trim_ss > 0:
                    cmd += ["-ss", str(trim_ss)]
                cmd += [
                    "-stream_loop", "-1", "-i", str(src_abs),
                    "-t", str(clip_dur), "-an", "-vf", vf,
                    "-c:v", "libx264", "-preset", preset, "-crf", crf_mid, "-pix_fmt", "yuv420p", str(out_clip),
                ]
            else:
                # 图片素材：支持 ken_burns_in / ken_burns_out / blur_bg / static
                if shot.motion_mode == "static":
                    vf = (
                        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                        f"crop={width}:{height},fps={fps},format=yuv420p,{grade}{scrim}"
                    )
                else:
                    up_w = int(round(width * 1.25))
                    up_h = int(round(height * 1.25))
                    if shot.motion_mode == "ken_burns_out":
                        z_expr = f"max(1.0,1.12-0.12*on/{max(1, clip_frames)})"
                    else:
                        z_expr = f"min(1.12,1.0+0.12*on/{max(1, clip_frames)})"
                    extra_fx = ",gblur=sigma=5,eq=brightness=-0.14:saturation=0.86" if shot.motion_mode == "blur_bg" else f",{grade}"
                    vf = (
                        f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,crop={up_w}:{up_h},"
                        f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={clip_frames}:s={width}x{height}:fps={fps},"
                        f"format=yuv420p{extra_fx}{scrim}"
                    )
                cmd = [
                    "ffmpeg", "-y", "-loop", "1", "-i", str(src_abs),
                    "-t", str(clip_dur), "-vf", vf,
                    "-c:v", "libx264", "-preset", preset, "-crf", crf_mid, "-pix_fmt", "yuv420p", str(out_clip),
                ]

            _run_cancellable_ffmpeg(cmd, log_lines, f"shot_{idx:03d}_{shot.shot_id}", job_ctx)
            shot_files.append(out_clip)
            pct = 25 + int(30 * (idx + 1) / max(1, len(layout)))
            _update_job_db(job_uid, progress=pct, message=f"已完成镜头 {idx + 1}/{len(layout)}")

        # 阶段 3：串接底层视频 + 转场（支持 1 个或多个镜头）
        _update_job_db(job_uid, progress=60, message="执行分镜拼接与转场合成")
        base_video = tmp_dir / "base_timeline.mp4"
        fade_out_st = max(0.0, frames_to_sec(max(0, total_frames - min(15, total_frames // 4)), fps))
        fade_out_d = frames_to_sec(min(15, max(1, total_frames // 4)), fps)

        if len(shot_files) == 1:
            _run_cancellable_ffmpeg(
                [
                    "ffmpeg", "-y", "-i", str(shot_files[0]),
                    "-vf", f"fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out_st}:d={fade_out_d}",
                    "-t", str(total_dur_sec),
                    "-c:v", "libx264", "-preset", preset, "-crf", crf_mid, "-pix_fmt", "yuv420p", str(base_video),
                ],
                log_lines, "single_shot_base", job_ctx,
            )
        else:
            inputs: list[str] = []
            for sf in shot_files:
                inputs += ["-i", str(sf)]
            f_chain: list[str] = []
            prev_lbl = "[0:v]"
            for idx in range(len(shot_files) - 1):
                cur_lay = layout[idx]
                tr_name = cur_lay["transition_out"] if cur_lay["transition_out"] != "none" else "fade"
                tr_f = max(1, cur_lay["transition_frames"]) if cur_lay["transition_frames"] > 0 else 1
                tr_dur = frames_to_sec(tr_f, fps)
                off_sec = frames_to_sec(cur_lay["xfade_offset_frame"], fps)
                next_lbl = f"[x{idx + 1}]"
                f_chain.append(f"{prev_lbl}[{idx + 1}:v]xfade=transition={tr_name}:duration={tr_dur}:offset={off_sec}{next_lbl}")
                prev_lbl = next_lbl
            f_chain.append(f"{prev_lbl}fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out_st}:d={fade_out_d}[vbase]")
            _run_cancellable_ffmpeg(
                [
                    "ffmpeg", "-y", *inputs,
                    "-filter_complex", ";".join(f_chain),
                    "-map", "[vbase]", "-t", str(total_dur_sec),
                    "-c:v", "libx264", "-preset", preset, "-crf", crf_mid, "-pix_fmt", "yuv420p", str(base_video),
                ],
                log_lines, "concat_xfade_base", job_ctx,
            )

        # 阶段 4：多轨音频混音（0..N 条旁白/BGM/SFX；若无音轨自动补静音保证播放器一致）
        _update_job_db(job_uid, progress=72, message="执行多轨音频混音")
        master_audio = tmp_dir / "master_audio.wav"
        valid_audio = [ac for ac in plan.timeline.audio_clips if ac.asset_id in asset_map]
        if not valid_audio:
            _run_cancellable_ffmpeg(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={total_dur_sec}",
                    "-t", str(total_dur_sec), "-ar", "48000", "-ac", "2", str(master_audio),
                ],
                log_lines, "silent_audio_fallback", job_ctx,
            )
        else:
            a_inputs: list[str] = []
            a_filters: list[str] = []
            a_labels: list[str] = []
            for ai, ac in enumerate(valid_audio):
                a_abs = resolve_project_rel_path(vid, asset_map[ac.asset_id].rel_path)
                if ac.loop:
                    a_inputs += ["-stream_loop", "-1", "-i", str(a_abs)]
                else:
                    a_inputs += ["-i", str(a_abs)]
                ms = frames_to_ms(ac.start_frame, fps)
                trim_part = f",atrim=0:{frames_to_sec(ac.duration_frames, fps)}" if ac.duration_frames else ""
                lbl = f"[a{ai}]"
                a_filters.append(
                    f"[{ai}:a]aresample=48000,aformat=channel_layouts=stereo{trim_part},volume={ac.volume},adelay={ms}|{ms}{lbl}"
                )
                a_labels.append(lbl)
            a_fc = ";".join(a_filters) + f";{''.join(a_labels)}amix=inputs={len(a_labels)}:normalize=0,alimiter=limit=0.92,apad=whole_dur={total_dur_sec}[amix]"
            _run_cancellable_ffmpeg(
                [
                    "ffmpeg", "-y", *a_inputs,
                    "-filter_complex", a_fc, "-map", "[amix]",
                    "-t", str(total_dur_sec), "-ar", "48000", "-ac", "2", str(master_audio),
                ],
                log_lines, "mix_multitrack_audio", job_ctx,
            )

        # 阶段 5：叠加所有透明动效层 + 烧录 ASS 字幕 + 最终封装不可变 MP4
        _update_job_db(job_uid, progress=85, message="叠加透明动效、字幕与封装输出 MP4")
        ass_path = tmp_dir / "subtitles.ass"
        has_ass = _write_ass_subtitles(ass_path, plan, width, height)
        final_mp4 = out_dir / ("proxy_preview.mp4" if render_mode == "proxy" else "final_output.mp4")

        fin_inputs: list[str] = ["-i", str(base_video)]
        for ml in motion_layers:
            st_sec = frames_to_sec(ml["start_frame"], fps)
            if st_sec > 0:
                fin_inputs += ["-itsoffset", str(st_sec)]
            fin_inputs += ["-i", str(ml["path"])]
        audio_input_idx = 1 + len(motion_layers)
        fin_inputs += ["-i", str(master_audio)]

        vf_parts: list[str] = []
        cur_v = "[0:v]"
        for mi, ml in enumerate(motion_layers):
            in_idx = mi + 1
            ov_lbl = f"[ov{mi}]"
            scale_part = f",scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black@0.0" if ml.get("needs_scale") else ""
            vf_parts.append(f"[{in_idx}:v]format=yuva444p10le,unpremultiply=inplace=1{scale_part}{ov_lbl}")
            out_v = f"[vc{mi}]"
            st_sec = frames_to_sec(ml["start_frame"], fps)
            end_sec = frames_to_sec(ml["start_frame"] + ml["duration_frames"], fps)
            enable_expr = f":enable='between(t,{st_sec},{end_sec})'"
            vf_parts.append(f"{cur_v}{ov_lbl}overlay=0:0:eof_action=pass{enable_expr}{out_v}")
            cur_v = out_v

        if has_ass:
            ass_esc = str(ass_path).replace("\\", "/").replace(":", "\\:")
            vf_parts.append(f"{cur_v}ass='{ass_esc}'[vout]")
        else:
            vf_parts.append(f"{cur_v}null[vout]")

        final_crf = "25" if render_mode == "proxy" else "18"
        final_preset = "veryfast" if render_mode == "proxy" else "medium"
        audio_br = "128k" if render_mode == "proxy" else "192k"

        _run_cancellable_ffmpeg(
            [
                "ffmpeg", "-y", *fin_inputs,
                "-filter_complex", ";".join(vf_parts),
                "-map", "[vout]", "-map", f"{audio_input_idx}:a",
                "-t", str(total_dur_sec),
                "-c:v", "libx264", "-preset", final_preset, "-crf", final_crf, "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                "-c:a", "aac", "-b:a", audio_br,
                str(final_mp4),
            ],
            log_lines, f"final_compose_{render_mode}", job_ctx, timeout_sec=360,
        )

        # 阶段 6：ffprobe 校验 + 记录不可变成片相对路径
        probe_res = probe_media_file(final_mp4)
        if not probe_res.get("ok") or not final_mp4.exists() or final_mp4.stat().st_size < 4096:
            raise RuntimeError("成片 MP4 校验未通过")

        rel_output = str(final_mp4.relative_to(ws)).replace("\\", "/")
        meta_probe = {
            "width": probe_res["width"],
            "height": probe_res["height"],
            "fps": probe_res["fps"],
            "nb_frames": probe_res["nb_frames"],
            "duration_sec": probe_res["duration_sec"],
            "size_bytes": probe_res["size_bytes"],
            "video_codec": probe_res["video_codec"],
            "audio_codec": probe_res["audio_codec"],
            "sha256": sha256_file(final_mp4),
            "version_no": version_no,
            "motion_cache_stats": motion_cache_stats,
            "log_rel_path": str(log_file.relative_to(ws)).replace("\\", "/"),
        }
        log_lines.append("FINAL_PROBE: " + json.dumps(meta_probe, ensure_ascii=False))
        log_file.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        _update_job_db(
            job_uid,
            state="done",
            progress=100,
            message=f"已完成 {render_mode} 导出 ({probe_res['width']}x{probe_res['height']}, {probe_res['duration_sec']:.2f}s)",
            output_path=rel_output,
            ffprobe_obj=meta_probe,
            mark_end=True,
        )
    except InterruptedError as ie:
        log_lines.append(f"JOB_CANCELLED: {ie}")
        log_file.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        _update_job_db(job_uid, state="cancelled", message="任务已取消并清理临时文件", error_message=str(ie), mark_end=True)
    except Exception as e:
        log_lines.append(f"JOB_FAILED: {e}")
        log_file.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        _update_job_db(job_uid, state="failed", message="渲染失败", error_message=str(e), mark_end=True)
    finally:
        # 无论成功、失败或取消，一律彻底清理本次任务临时目录
        shutil.rmtree(tmp_dir, ignore_errors=True)
        with _ACTIVE_JOBS_LOCK:
            _ACTIVE_JOBS.pop(job_uid, None)


def start_production_render_job(
    vid: int,
    *,
    render_mode: str = "proxy",
    aspect_ratio_override: Optional[str] = None,
    sync: bool = False,
    simulate_delay_sec: float = 0.0,
) -> dict[str, Any]:
    """发起代理预览或 1080p 正式导出任务（自动冻结不可变版本快照）。"""
    if render_mode not in ("proxy", "final"):
        raise HTTPException(400, "mode 仅支持 proxy 或 final")
    plan_file = _plan_file_path(vid)
    if not plan_file.is_file():
        raise HTTPException(400, "当前视频工程尚未配置制作方案，请先导入或创建制作方案")

    plan = ProductionPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
    aspect = aspect_ratio_override or plan.timeline.aspect_ratio
    if aspect not in ASPECT_DIMENSIONS:
        raise HTTPException(400, f"不支持的画幅比例: {aspect}")

    job_uid = f"prod_{uuid.uuid4().hex[:12]}"
    db_mode = "production_proxy" if render_mode == "proxy" else "production_final"
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        proj = conn.execute("SELECT id FROM video_projects WHERE id = ?", (vid,)).fetchone()
        if not proj:
            conn.rollback()
            raise HTTPException(404, f"未找到视频工程 #{vid}")
        ver_id, ver_no, checksum = _insert_immutable_version(
            conn, vid, db_mode, plan.model_dump(), f"发起 {render_mode} 渲染 ({aspect}, job={job_uid})"
        )
        conn.execute(
            """INSERT INTO render_jobs(
                   job_uid, video_project_id, version_id, mode, format, aspect_ratio, fps,
                   duration_sec, engine_version, state, progress, progress_message
               ) VALUES (?, ?, ?, ?, 'mp4', ?, ?, ?, ?, 'queued', 0, '已入队等待执行')""",
            (job_uid, vid, ver_id, db_mode, aspect, plan.timeline.fps, plan.timeline.total_duration_sec, PRODUCTION_ENGINE_VERSION),
        )
        conn.commit()
    except HTTPException:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()

    if sync:
        _execute_production_render(job_uid, vid, ver_id, ver_no, plan, render_mode, aspect, simulate_delay_sec=simulate_delay_sec)
    else:
        t = threading.Thread(
            target=_execute_production_render,
            args=(job_uid, vid, ver_id, ver_no, plan, render_mode, aspect, simulate_delay_sec),
            daemon=True,
            name=f"gcw-render-{job_uid}",
        )
        t.start()

    return get_render_job_detail(job_uid)


def get_render_job_detail(job_uid: str) -> dict[str, Any]:
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM render_jobs WHERE job_uid = ?", (job_uid,)).fetchone()
        if not row:
            raise HTTPException(404, f"未找到渲染任务 {job_uid}")
        d = dict(row)
        ff = None
        if d.get("ffprobe_json"):
            try:
                ff = json.loads(d["ffprobe_json"])
            except Exception:
                ff = None
        d["ffprobe"] = ff
        return {"ok": True, "job": d}
    finally:
        conn.close()


def cancel_production_render_job(job_uid: str) -> dict[str, Any]:
    """取消正在运行的渲染任务：发中断信号、立即终止子进程树并清理临时目录。"""
    with _ACTIVE_JOBS_LOCK:
        ctx = _ACTIVE_JOBS.get(job_uid)
    if ctx:
        ctx["cancel_event"].set()
        proc = ctx.get("proc")
        if proc is not None and proc.poll() is None:
            _kill_proc_tree(proc)
        # 等待最多 3 秒让后台线程完成清理
        for _ in range(30):
            with _ACTIVE_JOBS_LOCK:
                if job_uid not in _ACTIVE_JOBS:
                    break
            time.sleep(0.1)
        tmp_dir = ctx.get("tmp_dir")
        if tmp_dir and Path(tmp_dir).exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
    else:
        # 任务在排队或异常遗留态
        conn = get_conn()
        try:
            row = conn.execute("SELECT state, video_project_id FROM render_jobs WHERE job_uid = ?", (job_uid,)).fetchone()
            if not row:
                raise HTTPException(404, f"未找到渲染任务 {job_uid}")
            if row["state"] in ("queued", "running"):
                _update_job_db(job_uid, state="cancelled", message="已取消任务", mark_end=True)
                tmp_dir = get_project_workspace(int(row["video_project_id"])) / "tmp" / f"job_{job_uid}"
                shutil.rmtree(tmp_dir, ignore_errors=True)
        finally:
            conn.close()
    return get_render_job_detail(job_uid)


def retry_production_render_job(job_uid: str, sync: bool = False) -> dict[str, Any]:
    """对失败或已取消的任务发起重试，生成全新不可变任务与版本。"""
    detail = get_render_job_detail(job_uid)["job"]
    if detail["state"] not in ("failed", "cancelled"):
        raise HTTPException(409, f"仅支持对 failed 或 cancelled 状态的任务重试，当前状态: {detail['state']}")
    render_mode = "proxy" if detail["mode"] == "production_proxy" else "final"
    return start_production_render_job(
        int(detail["video_project_id"]),
        render_mode=render_mode,
        aspect_ratio_override=detail["aspect_ratio"],
        sync=sync,
    )


def get_render_job_log(job_uid: str) -> str:
    detail = get_render_job_detail(job_uid)["job"]
    vid = int(detail["video_project_id"])
    ws = get_project_workspace(vid)
    ff = detail.get("ffprobe") or {}
    if ff.get("log_rel_path"):
        lp = resolve_project_rel_path(vid, ff["log_rel_path"])
        if lp.is_file():
            return lp.read_text(encoding="utf-8", errors="replace")
    # 兼容失败/取消任务：按 job_uid 前缀查找 renders 目录下的 render.log
    for cand in sorted((ws / "renders").glob(f"*{job_uid[:8]}/render.log"), reverse=True):
        if cand.is_file():
            return cand.read_text(encoding="utf-8", errors="replace")
    return detail.get("error_message") or detail.get("progress_message") or "暂无渲染日志"
