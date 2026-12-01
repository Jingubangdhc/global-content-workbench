# GCW-VIDEO-PRODUCTION-V1.0｜数据结构、渲染契约与原创动效安全隔离说明

- **版本**：`v0.4.0-rc`（基于 `v0.3.3-rc` 基线，恢复点 `gcw-video-prod-v10-pre`）
- **Schema 版本**：`gcw.video.production/1.0`
- **引擎版本**：`gcw-ffmpeg-prod@1.0.0` / `gcw-custom-motion@1.0.0`

---

## 一、7 大统一逻辑数据契约（复用现有表结构）

定义位于 `backend/services/video_production_contracts.py`：

| # | 逻辑模型 | 存储与复用映射 | 核心契约约束 |
|---|---|---|---|
| 1 | `VideoProject` | 复用 `video_projects` + `app_settings(video_proj_rev_<vid>)` | 保留 `topic_id`、`original_version_id` 文案关联与 `BEGIN IMMEDIATE + expected_rev` 乐观锁（冲突返回 HTTP 409） |
| 2 | `ProductionPlan` | `data/video_studio/production/project_<vid>/production_plan.json` + 每次保存/渲染写入 `video_render_versions` 不可变快照 | 强制引用完整性校验：所有分镜/音频引用的 `asset_id` 必须存在于 `AssetManifest` |
| 3 | `AssetManifest` | 嵌入 `ProductionPlan.asset_manifest`；物理文件隔离存放在 `project_<vid>/{media,thumbs,motions,audio}/` | 稳定 `asset_id` + 仅允许工程内相对路径（`sanitize_rel_path` 拒绝盘符、绝对路径与 `..` 路径穿越） |
| 4 | `StyleProfile` | 嵌入 `ProductionPlan.style_profile` | 包含 `atlas_refs`、调色参数、底条暗度、ASS 字幕字体/字号/配色、默认转场 |
| 5 | `Timeline` | 嵌入 `ProductionPlan.timeline` | **唯一整数帧时间基准**：`fps` + 整数 `start_frame` / `duration_frames` / `transition_frames`；所有秒数/毫秒/ASS 时间戳一律经有理数 `Fraction(frames, fps)` 派生，禁止秒与帧独立累加 |
| 6 | `MotionAsset` | 嵌入 `ProductionPlan.timeline.motions` | 支持 `overlay_studio`（既有 Overlay 透明 MOV）与 `custom_html`（AI 原创 HTML/SVG/Canvas 参数化动效）两类 |
| 7 | `RenderJob` | 复用 `render_jobs` + 不可变输出目录 `project_<vid>/renders/v<no>_<mode>_<uid>/` | 记录 `mode`（`production_proxy`/`production_final`）、进度、日志相对路径、`ffprobe` 校验和与缓存统计；每次导出写入独立目录，绝不覆盖旧版本 |

---

## 二、FFmpeg 可配置自动合成契约

实现位于 `backend/services/video_production_service.py` 与路由 `backend/routers/video_production.py`（14 条 `/api/video/production/*` 路由，全站 224 条 OpenAPI 路径 0 重复）：

- **零硬编码**：支持 1~N 个任意分镜、横屏 `16:9`（`1920×1080` / 代理 `640×360`）、竖屏 `9:16`（`1080×1920` / 代理 `360×640`）与 `4:3`（`1440×1080`）。
- **完整管线**：透明动效渲染与缓存 → 逐镜头裁剪/缩放/Ken Burns 运镜/虚化暗底 → 整数帧偏移 `xfade` 转场（单镜头自动直通）→ 0~N 条多轨音频（旁白/BGM/SFX，无音轨自动补静音）→ 多层透明动效 `unpremultiply` 叠加 → 自适应画幅 ASS 硬字幕 → `ffprobe` 校验落库。
- **稳定性保障**：所有 FFmpeg / Node 子进程输出均写入独立临时日志文件句柄（彻底根治 Windows 4KB 管道缓冲区死锁）；取消任务时通过 `taskkill /T /F` 立即终止进程树并清理 `tmp/job_<uid>` 临时目录；支持对 `failed`/`cancelled` 任务一键重试。

---

## 三、原创动效独立渲染与安全隔离验证

实现位于 `backend/services/custom_motion_renderer.py` 与 `backend/services/custom_motion_runner.mjs`（零修改原版 Overlay Studio 源码，直接复用其内置 `puppeteer` 与 `export-codecs.mjs`/`png-stream.mjs`）：

### 3.1 参数契约与内容寻址缓存
- 源码自声明 `window.__MOTION_SCHEMA__` 与确定性逐帧函数 `window.__MOTION_RENDER__(timeSec, params, meta)`；
- 渲染前严格按 Schema 校验文本长度、色值格式、数字范围与枚举项；
- 缓存键 `cache_key = sha256(source_sha256 + canonical_params + width + height + fps + total_frames + formats + engine_version)`，支持 ProRes 4444 MOV 与 VP9 WebM 双格式透明输出。

### 3.2 四重隔离与资源限额机制
1. **静态高危审计（10 条规则）**：拒绝 `require(`、`child_process`、`process.env`、`ipcRenderer`/`electron`/`gcwOverlayStudio`、`document.cookie`、`localStorage`/`sessionStorage`/`indexedDB`、`file://`、`fetch`/`XMLHttpRequest`/`WebSocket`/`EventSource`/`sendBeacon`、`window.open`、以及 `workbench.db`/`credential_vault`/`.env` 引用；
2. **独立空临时 `userDataDir`**：每次渲染新建空沙箱目录（无任何正式 Cookie/历史/凭证），进程退出立即递归删除；
3. **运行时全拦截与 API 冻结**：通过 `page.setContent(html)` 内存注入（零 `file://` 上下文），启用 `page.setRequestInterception(true)` 拦截一切外部网络与本机文件请求，并运行前禁用网络/弹窗 API 与最小化环境变量（不注入任何 API 密钥）；
4. **资源与并发限额**：V8 堆内存限制 `512MB`（`--js-flags=--max-old-space-size=512`）、并发信号量上限 `2`、分辨率上限 `3840×2160`、单动效上限 `3600` 帧、默认硬超时 `180s`（超时自动杀进程树并清理临时目录）。

### 3.3 实测安全拦截结果（见 `GCW_VIDEO_PRODUCTION_V10_TEST_RESULTS.json`）
- `block_fetch_network`：HTTP `400` 已拦截
- `block_node_require`：HTTP `400` 已拦截
- `block_cookie_and_db`：HTTP `400` 已拦截
- `block_electron_ipc`：HTTP `400` 已拦截
- `block_invalid_color_schema`：HTTP `400` 已拦截
