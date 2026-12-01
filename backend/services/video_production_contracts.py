"""GCW-VIDEO-PRODUCTION-V1.0 · 统一视频制作数据契约与整数帧时间基准引擎。

涵盖 7 大统一逻辑模型（复用现有 SQLite 表与工程目录存储，不强行新建冗余表）：
1. VideoProject    -> 映射 video_projects + expected_rev
2. ProductionPlan  -> 工程完整可编辑制作方案根对象
3. AssetManifest   -> 工程内稳定素材 ID 与相对路径清单（零绝对路径硬编码）
4. StyleProfile    -> 视觉风格执行参数（色彩/字体/字幕/转场）
5. Timeline        -> 唯一整数帧时间基准（所有秒数均由 frames / fps 派生）
6. MotionAsset     -> Overlay 既有动效 & 原创 HTML/SVG/Canvas 参数化动效
7. RenderJob       -> 映射 render_jobs + 不可变成片版本 video_render_versions
"""
from __future__ import annotations

import hashlib
import json
import re
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.config import DATA_DIR

CONTRACT_SCHEMA_VERSION = "gcw.video.production/1.0"
PRODUCTION_ENGINE_VERSION = "gcw-ffmpeg-prod@1.0.0"
CUSTOM_MOTION_ENGINE_VERSION = "gcw-custom-motion@1.0.0"

ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "4:3": (1440, 1080),
}

PROXY_DIMENSIONS: dict[str, tuple[int, int]] = {
    "16:9": (640, 360),
    "9:16": (360, 640),
    "4:3": (640, 480),
}

VALID_TRANSITIONS = {"none", "fade", "wipeleft", "wiperight", "smoothleft", "smoothright", "dissolve"}


# ==================== 唯一整数帧 / 有理数时间基准 ====================

def sec_to_frames(sec: float, fps: int) -> int:
    """将秒数以四舍五入转换为非负整数帧，统一全链路帧基准。"""
    if fps <= 0:
        raise ValueError(f"非法帧率 fps={fps}")
    return max(0, int(round(float(sec) * int(fps))))


def frames_to_fraction(frames: int, fps: int) -> Fraction:
    """返回精确有理数时间（秒），避免浮点累积漂移。"""
    if fps <= 0:
        raise ValueError(f"非法帧率 fps={fps}")
    return Fraction(int(frames), int(fps))


def frames_to_sec(frames: int, fps: int) -> float:
    """由整数帧派生浮点秒数（仅用于 FFmpeg CLI / 展示，严禁反向再叠加）。"""
    return float(round(frames_to_fraction(frames, fps), 6))


def frames_to_ms(frames: int, fps: int) -> int:
    """由整数帧派生精确整数毫秒（用于 FFmpeg adelay 等参数）。"""
    return int(round(frames_to_fraction(frames, fps) * 1000))


def frames_to_ass_time(frames: int, fps: int) -> str:
    """由整数帧派生 ASS 时间戳（H:MM:SS.cc）。"""
    cs = int(round(frames_to_fraction(frames, fps) * 100))
    h, cs = divmod(max(0, cs), 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def frames_to_srt_time(frames: int, fps: int) -> str:
    """由整数帧派生 SRT 时间戳（HH:MM:SS,mmm）。"""
    ms = frames_to_ms(frames, fps)
    h, ms = divmod(max(0, ms), 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# ==================== 工程目录与安全相对路径解析 ====================

def get_production_root() -> Path:
    """动态返回当前 DATA_DIR 下的正式视频制作根目录（支持测试环境隔离）。"""
    d = DATA_DIR / "video_studio" / "production"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_project_workspace(video_project_id: int) -> Path:
    """返回指定视频工程的独立媒体、动效与渲染产物工作目录。"""
    ws = get_production_root() / f"project_{int(video_project_id)}"
    for sub in ("media", "thumbs", "motions", "audio", "renders", "tmp"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    return ws


def get_motion_cache_dir() -> Path:
    """返回独立的原创动效渲染缓存目录。"""
    d = DATA_DIR / "video_studio" / "motion_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sanitize_rel_path(rel_path: str) -> str:
    """校验工程内相对路径，禁止绝对路径、盘符和上级目录穿越。"""
    raw = (rel_path or "").strip().replace("\\", "/")
    if not raw:
        raise ValueError("媒体相对路径不能为空")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"禁止硬编码绝对路径，仅允许工程内相对路径: {rel_path}")
    parts = [p for p in raw.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"非法的路径穿越引用: {rel_path}")
    return "/".join(parts)


def resolve_project_rel_path(video_project_id: int, rel_path: str) -> Path:
    """将工程内相对路径解析为受限目录内的真实路径。"""
    clean = sanitize_rel_path(rel_path)
    ws = get_project_workspace(video_project_id).resolve()
    target = (ws / clean).resolve()
    try:
        target.relative_to(ws)
    except ValueError as exc:
        raise ValueError(f"路径越界被拒绝: {rel_path}") from exc
    return target


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json_hash(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ==================== 7 大统一逻辑模型 ====================

class AssetItem(BaseModel):
    """工程内单一媒体素材条目（统一以稳定 asset_id 与工程内相对路径引用）。"""
    asset_id: str = Field(..., min_length=2, max_length=64)
    kind: Literal["video", "image", "audio", "sfx", "motion_mov", "motion_html", "subtitle"]
    name: str
    rel_path: str
    thumb_rel_path: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    duration_frames: Optional[int] = None
    fps: Optional[int] = None
    size_bytes: int = 0
    sha256: str = ""
    platform: str = "local"
    author: str = ""
    license: str = "User Provided / Local"
    source_url: str = ""
    note: str = ""

    @field_validator("rel_path")
    @classmethod
    def _check_rel_path(cls, v: str) -> str:
        return sanitize_rel_path(v)

    @field_validator("thumb_rel_path")
    @classmethod
    def _check_thumb_path(cls, v: Optional[str]) -> Optional[str]:
        return sanitize_rel_path(v) if v else None


class AssetManifest(BaseModel):
    """逻辑模型 3：工程素材清单。"""
    assets: list[AssetItem] = Field(default_factory=list)

    def get(self, asset_id: str) -> Optional[AssetItem]:
        return next((a for a in self.assets if a.asset_id == asset_id), None)


class StyleProfile(BaseModel):
    """逻辑模型 4：视觉风格与排版参数。"""
    style_id: str = "clinical-editorial-blue"
    name: str = "临床编辑商业科普风"
    atlas_refs: list[str] = Field(default_factory=list)
    accent_primary: str = "#22d3ee"
    accent_secondary: str = "#34d399"
    video_contrast: float = 1.05
    video_saturation: float = 0.96
    video_brightness: float = -0.04
    bottom_scrim_opacity: float = 0.32
    subtitle_font: str = "Microsoft YaHei"
    subtitle_font_size: int = 44
    subtitle_primary_color: str = "&H00F8FAFC"
    subtitle_back_color: str = "&H960B1426"
    default_transition: str = "fade"
    default_transition_frames: int = 12


class MotionParamSchemaItem(BaseModel):
    """原创/既有动效可编辑参数 Schema 条目。"""
    key: str
    label: str
    type: Literal["text", "color", "number", "select", "boolean"] = "text"
    default: Any = ""
    options: list[str] = Field(default_factory=list)
    min_value: Optional[float] = None
    max_value: Optional[float] = None


class MotionAsset(BaseModel):
    """逻辑模型 6：透明动效资产（支持 Overlay Studio 既有卡 & AI 原创 HTML/SVG/Canvas 动效）。"""
    motion_id: str
    name: str
    engine: Literal["overlay_studio", "custom_html"]
    start_frame: int = Field(0, ge=0)
    duration_frames: int = Field(..., gt=0)
    # overlay_studio 字段
    effect_id: Optional[str] = None
    pre_rendered_asset_id: Optional[str] = None
    # custom_html 字段（指向 AssetManifest 中 kind='motion_html' 的源码或工程内相对路径）
    source_rel_path: Optional[str] = None
    params_schema: list[MotionParamSchemaItem] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)
    formats: list[Literal["mov", "webm"]] = Field(default_factory=lambda: ["mov"])
    enabled: bool = True

    @field_validator("source_rel_path")
    @classmethod
    def _check_source_rel(cls, v: Optional[str]) -> Optional[str]:
        return sanitize_rel_path(v) if v else None


class TimelineShot(BaseModel):
    """时间轴底层分镜片段（唯一整数帧时长，严禁独立秒数字段覆盖）。"""
    shot_id: str
    title: str
    asset_id: str
    duration_frames: int = Field(..., gt=0, le=36000)
    source_in_frame: int = Field(0, ge=0)
    motion_mode: Literal["auto", "ken_burns_in", "ken_burns_out", "static", "blur_bg"] = "auto"
    transition_out: str = "fade"
    transition_frames: int = Field(12, ge=0, le=90)
    narration_text: str = ""
    chapter_label: str = ""
    trim_note: str = ""

    @field_validator("transition_out")
    @classmethod
    def _check_transition(cls, v: str) -> str:
        return v if v in VALID_TRANSITIONS else "fade"


class AudioClip(BaseModel):
    """时间轴音轨片段（旁白 / BGM / 音效）。"""
    clip_id: str
    track_role: Literal["voiceover", "bgm", "sfx"]
    asset_id: str
    start_frame: int = Field(0, ge=0)
    duration_frames: Optional[int] = Field(None, gt=0)
    volume: float = Field(1.0, ge=0.0, le=3.0)
    loop: bool = False
    purpose: str = ""


class SubtitleCue(BaseModel):
    """时间轴字幕条目（整数帧起止）。"""
    cue_id: str
    start_frame: int = Field(..., ge=0)
    duration_frames: int = Field(..., gt=0)
    text: str


class Timeline(BaseModel):
    """逻辑模型 5：统一整数帧时间轴。"""
    fps: int = Field(30, ge=15, le=60)
    aspect_ratio: Literal["16:9", "9:16", "4:3"] = "16:9"
    shots: list[TimelineShot] = Field(default_factory=list)
    motions: list[MotionAsset] = Field(default_factory=list)
    audio_clips: list[AudioClip] = Field(default_factory=list)
    subtitle_cues: list[SubtitleCue] = Field(default_factory=list)
    auto_sync_subtitles_from_shots: bool = False

    def compute_shot_layout(self) -> list[dict[str, Any]]:
        """严格按整数帧计算每个镜头的起止帧与转场重叠偏移，彻底杜绝秒/帧漂移。"""
        layout: list[dict[str, Any]] = []
        cursor = 0
        for idx, shot in enumerate(self.shots):
            is_last = idx == len(self.shots) - 1
            trans_frames = 0 if is_last or shot.transition_out == "none" else min(shot.transition_frames, max(0, shot.duration_frames // 3))
            # 为下一镜头转场预留的重叠帧：保证总时间轴连续且每镜头有效展示时长严格等于 duration_frames
            render_frames = shot.duration_frames + trans_frames
            start_frame = cursor
            end_frame = cursor + shot.duration_frames
            layout.append({
                "index": idx,
                "shot_id": shot.shot_id,
                "title": shot.title,
                "asset_id": shot.asset_id,
                "start_frame": start_frame,
                "end_frame": end_frame,
                "duration_frames": shot.duration_frames,
                "render_frames": render_frames,
                "transition_out": "none" if is_last else shot.transition_out,
                "transition_frames": trans_frames,
                "xfade_offset_frame": end_frame,
                "start_sec": frames_to_sec(start_frame, self.fps),
                "end_sec": frames_to_sec(end_frame, self.fps),
                "duration_sec": frames_to_sec(shot.duration_frames, self.fps),
            })
            cursor = end_frame
        return layout

    @property
    def total_frames(self) -> int:
        return sum(s.duration_frames for s in self.shots)

    @property
    def total_duration_sec(self) -> float:
        return frames_to_sec(self.total_frames, self.fps)


class ProductionPlan(BaseModel):
    """逻辑模型 2：GCW 统一视频制作方案（与 VideoProject 1:1 关联）。"""
    schema_version: str = CONTRACT_SCHEMA_VERSION
    plan_id: str
    title: str
    topic_summary: str = ""
    original_version_id: Optional[int] = None
    script_text: str = ""
    style_profile: StyleProfile = Field(default_factory=StyleProfile)
    asset_manifest: AssetManifest = Field(default_factory=AssetManifest)
    timeline: Timeline = Field(default_factory=Timeline)
    blocked_capabilities: list[dict[str, str]] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _validate_references(self) -> "ProductionPlan":
        asset_ids = {a.asset_id for a in self.asset_manifest.assets}
        for s in self.timeline.shots:
            if s.asset_id not in asset_ids:
                raise ValueError(f"分镜 {s.shot_id} 引用了不存在的素材 ID: {s.asset_id}")
        for ac in self.timeline.audio_clips:
            if ac.asset_id not in asset_ids:
                raise ValueError(f"音轨 {ac.clip_id} 引用了不存在的素材 ID: {ac.asset_id}")
        for m in self.timeline.motions:
            if m.engine == "overlay_studio" and m.pre_rendered_asset_id:
                if m.pre_rendered_asset_id not in asset_ids:
                    raise ValueError(f"动效 {m.motion_id} 引用了不存在的预渲染素材 ID: {m.pre_rendered_asset_id}")
        return self

    def summary_dict(self) -> dict[str, Any]:
        w, h = ASPECT_DIMENSIONS[self.timeline.aspect_ratio]
        return {
            "schema_version": self.schema_version,
            "plan_id": self.plan_id,
            "title": self.title,
            "fps": self.timeline.fps,
            "aspect_ratio": self.timeline.aspect_ratio,
            "resolution": f"{w}x{h}",
            "shot_count": len(self.timeline.shots),
            "motion_count": len(self.timeline.motions),
            "audio_clip_count": len(self.timeline.audio_clips),
            "subtitle_cue_count": len(self.timeline.subtitle_cues),
            "total_frames": self.timeline.total_frames,
            "total_duration_sec": self.timeline.total_duration_sec,
            "shot_layout": self.timeline.compute_shot_layout(),
        }


class VideoProjectEnvelope(BaseModel):
    """逻辑模型 1：VideoProject 对外契约视图（映射现有 video_projects + rev）。"""
    id: int
    project_id: Optional[int] = None
    topic_id: Optional[int] = None
    original_version_id: Optional[int] = None
    title: str
    aspect_ratio: str = "16:9"
    fps: int = 30
    duration_ms: int = 0
    rev: int = 1
    status: str = "draft"
    has_production_plan: bool = False


class RenderJobEnvelope(BaseModel):
    """逻辑模型 7：RenderJob 对外契约视图（映射现有 render_jobs）。"""
    job_uid: str
    video_project_id: int
    version_id: Optional[int] = None
    mode: str
    format: str
    aspect_ratio: str
    fps: int
    duration_sec: float
    engine_version: str
    state: str
    progress: int
    progress_message: str = ""
    output_path: Optional[str] = None
    ffprobe: Optional[dict[str, Any]] = None
    error_message: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    created_at: Optional[str] = None
