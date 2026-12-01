"""GCW-VIDEO-PRODUCTION-V1.0 · 正式视频制作 REST API 路由（独立挂载 /api/video/production）。"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from backend.services.custom_motion_renderer import (
    MotionSecurityError,
    MotionValidationError,
    inspect_custom_motion_schema,
    render_custom_motion,
)
from backend.services.video_production_contracts import (
    ASPECT_DIMENSIONS,
    ProductionPlan,
    resolve_project_rel_path,
)
from backend.services.video_production_service import (
    cancel_production_render_job,
    get_project_production_state,
    get_render_job_detail,
    get_render_job_log,
    import_generic_plan_bundle,
    import_poc03_into_project,
    register_file_into_project,
    retry_production_render_job,
    save_production_plan,
    start_production_render_job,
)

router = APIRouter(prefix="/api/video/production", tags=["VideoProduction-V1.0"])


class SavePlanBody(BaseModel):
    plan: dict[str, Any]
    expected_rev: int
    note: str = "更新视频制作方案"


class ImportPoc03Body(BaseModel):
    expected_rev: int


class ImportPlanBody(BaseModel):
    bundle: dict[str, Any]
    expected_rev: int


class StartRenderBody(BaseModel):
    mode: str = "proxy"  # proxy | final
    aspect_ratio: Optional[str] = None
    sync: bool = False
    simulate_delay_sec: float = 0.0


class RenderSingleMotionBody(BaseModel):
    motion_id: str
    params: Optional[dict[str, Any]] = None
    formats: Optional[list[str]] = None
    width: Optional[int] = None
    height: Optional[int] = None
    use_cache: bool = True


@router.get("/projects/{vid}/plan")
def api_get_production_plan(vid: int):
    """读取视频工程制作方案、素材清单、时间轴、历史渲染任务与不可变版本。"""
    return get_project_production_state(vid)


@router.put("/projects/{vid}/plan")
def api_save_production_plan(vid: int, body: SavePlanBody):
    """保存制作方案（强制 expected_rev 乐观锁并发保护）。"""
    try:
        plan_obj = ProductionPlan.model_validate(body.plan)
    except Exception as exc:
        raise HTTPException(400, f"制作方案数据契约校验失败：{exc}") from exc
    return save_production_plan(vid, plan_obj, body.expected_rev, note=body.note)


@router.post("/projects/{vid}/import-poc03")
def api_import_poc03_plan(vid: int, body: ImportPoc03Body):
    """将 POC-03 完整真实制作方案与全部媒体复制到工程内并生成正式方案。"""
    return import_poc03_into_project(vid, body.expected_rev)


@router.post("/projects/{vid}/import-plan")
def api_import_generic_plan(vid: int, body: ImportPlanBody):
    """导入任意符合契约的视频制作方案 JSON。"""
    try:
        return import_generic_plan_bundle(vid, body.bundle, body.expected_rev)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"导入制作方案失败：{exc}") from exc


@router.post("/projects/{vid}/assets/upload")
async def api_upload_production_asset(
    vid: int,
    file: UploadFile = File(...),
    kind: str = Form("image"),
    asset_id: Optional[str] = Form(None),
    note: str = Form(""),
):
    """上传真实本地图片/视频/音频/原创动效 HTML 到工程隔离目录（不依赖外部绝对路径）。"""
    if kind not in ("video", "image", "audio", "sfx", "motion_mov", "motion_html"):
        raise HTTPException(400, f"不支持的素材类型: {kind}")
    suffix = Path(file.filename or "upload.bin").suffix or ".bin"
    tmp_dir = Path(tempfile.mkdtemp(prefix="gcw_prod_up_"))
    try:
        tmp_fp = tmp_dir / f"upload{suffix}"
        with tmp_fp.open("wb") as out_f:
            while True:
                chunk = await file.read(262144)
                if not chunk:
                    break
                out_f.write(chunk)
        item = register_file_into_project(
            vid,
            tmp_fp,
            kind=kind,
            asset_id=asset_id or None,
            display_name=file.filename or tmp_fp.name,
            platform="user_upload",
            license_str="User Uploaded",
            note=note,
        )
        schema = None
        if kind == "motion_html":
            try:
                schema = inspect_custom_motion_schema(resolve_project_rel_path(vid, item.rel_path)).get("schema")
            except (MotionSecurityError, MotionValidationError) as exc:
                resolve_project_rel_path(vid, item.rel_path).unlink(missing_ok=True)
                raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "asset": item.model_dump(), "motion_schema": schema}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@router.get("/projects/{vid}/assets/{asset_id}/file")
def api_get_production_asset_file(vid: int, asset_id: str):
    """安全访问工程内媒体文件。"""
    state = get_project_production_state(vid)
    plan = state.get("plan")
    if not plan:
        raise HTTPException(404, "工程尚未配置制作方案")
    asset = next((a for a in (plan.get("asset_manifest") or {}).get("assets", []) if a["asset_id"] == asset_id), None)
    if not asset:
        raise HTTPException(404, f"未找到素材 {asset_id}")
    fp = resolve_project_rel_path(vid, asset["rel_path"])
    if not fp.is_file():
        raise HTTPException(404, "素材文件不存在")
    return FileResponse(fp)


@router.get("/projects/{vid}/assets/{asset_id}/thumb")
def api_get_production_asset_thumb(vid: int, asset_id: str):
    """安全读取工程内媒体缩略图。"""
    state = get_project_production_state(vid)
    plan = state.get("plan")
    if not plan:
        raise HTTPException(404, "工程尚未配置制作方案")
    asset = next((a for a in (plan.get("asset_manifest") or {}).get("assets", []) if a["asset_id"] == asset_id), None)
    if not asset:
        raise HTTPException(404, f"未找到素材 {asset_id}")
    rel = asset.get("thumb_rel_path") or (asset["rel_path"] if asset.get("kind") == "image" else None)
    if not rel:
        raise HTTPException(404, "该素材暂无缩略图")
    fp = resolve_project_rel_path(vid, rel)
    if not fp.is_file():
        raise HTTPException(404, "缩略图文件不存在")
    return FileResponse(fp)


@router.post("/projects/{vid}/motions/render")
def api_render_single_custom_motion(vid: int, body: RenderSingleMotionBody):
    """单独渲染工程中指定原创动效（支持参数覆盖、Schema 校验与内容寻址缓存）。"""
    state = get_project_production_state(vid)
    if not state.get("has_plan"):
        raise HTTPException(400, "工程尚未配置制作方案")
    plan = ProductionPlan.model_validate(state["plan"])
    motion = next((m for m in plan.timeline.motions if m.motion_id == body.motion_id), None)
    if not motion:
        raise HTTPException(404, f"未找到动效 {body.motion_id}")
    if motion.engine != "custom_html" or not motion.source_rel_path:
        raise HTTPException(400, "该接口仅用于原创 HTML 动效独立渲染")

    w, h = ASPECT_DIMENSIONS[plan.timeline.aspect_ratio]
    req_w = body.width or w
    req_h = body.height or h
    try:
        res = render_custom_motion(
            html_path=resolve_project_rel_path(vid, motion.source_rel_path),
            params=body.params if body.params is not None else motion.params,
            width=req_w,
            height=req_h,
            fps=plan.timeline.fps,
            total_frames=motion.duration_frames,
            formats=body.formats or list(motion.formats),
            schema_hint=[s.model_dump() for s in motion.params_schema] if motion.params_schema else None,
            use_cache=body.use_cache,
        )
        return {"ok": True, "result": res}
    except (MotionSecurityError, MotionValidationError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, f"原创动效渲染失败：{exc}") from exc


@router.post("/projects/{vid}/render")
def api_start_production_render(vid: int, body: StartRenderBody):
    """发起代理预览或 1080p 正式导出任务。"""
    return start_production_render_job(
        vid,
        render_mode=body.mode,
        aspect_ratio_override=body.aspect_ratio,
        sync=body.sync,
        simulate_delay_sec=body.simulate_delay_sec,
    )


@router.get("/jobs/{job_uid}")
def api_get_production_job(job_uid: str):
    """查询渲染任务实时状态、进度与 ffprobe 校验结果。"""
    return get_render_job_detail(job_uid)


@router.post("/jobs/{job_uid}/cancel")
def api_cancel_production_job(job_uid: str):
    """取消运行中的渲染任务并清理临时目录。"""
    return cancel_production_render_job(job_uid)


@router.post("/jobs/{job_uid}/retry")
def api_retry_production_job(job_uid: str, sync: bool = Query(False)):
    """重试失败或已取消的渲染任务。"""
    return retry_production_render_job(job_uid, sync=sync)


@router.get("/jobs/{job_uid}/video")
def api_stream_production_job_video(job_uid: str):
    """流式播放指定任务生成的真实代理预览或 1080p 不可变成片 MP4。"""
    job = get_render_job_detail(job_uid)["job"]
    rel = job.get("output_mov_path")
    if not rel:
        raise HTTPException(404, "该任务尚未生成可播放成片")
    fp = resolve_project_rel_path(int(job["video_project_id"]), rel)
    if not fp.is_file():
        raise HTTPException(404, "成片文件不存在")
    return FileResponse(fp, media_type="video/mp4", filename=fp.name)


@router.get("/jobs/{job_uid}/log", response_class=PlainTextResponse)
def api_get_production_job_log(job_uid: str):
    """读取完整渲染日志文本。"""
    return get_render_job_log(job_uid)
