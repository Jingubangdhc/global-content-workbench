# GCW-VIDEO-PRODUCTION-V1.0｜标准交付卡（`v0.4.0-rc`）

- **候选版本号**：`v0.4.0-rc`
- **基线版本与恢复点**：基线 `v0.3.3-rc`（`2fdf7c4890b1e63eca824fa7468669bb7d00d48e`）；修改前本地恢复点标签 `gcw-video-prod-v10-pre`
- **数据库与工程热备**：
  - 数据库热备：`data/backups/workbench_v0.3.3_rc_pre_prod_v10_20261201.db`（独立临时恢复 `PRAGMA integrity_check = ok`）
  - 视频工程备份：`data/backups/video_studio_pre_prod_v10_20261201`（30/30 文件一致）
  - 正式业务数据库只读核验：`data/workbench.db` 测试前后 SHA256 均为 `6027bdc0367ddf5ba1060c93dfe01bcd2d994d7fdfa36f455dbbdc5c551acc01`（0 字节变动）

---

## 一、本轮核心新增与修改文件清单

- `backend/config.py`：支持 `GCW_DATA_DIR` / `GCW_DB_PATH` 隔离覆盖（默认路径不变）
- `backend/services/video_production_contracts.py`：7 大统一数据契约与唯一整数帧/有理数时间基准
- `backend/services/custom_motion_runner.mjs` & `backend/services/custom_motion_renderer.py`：隔离安全原创动效独立渲染与内容寻址缓存服务（零修改原版 Overlay Studio 源码）
- `backend/services/video_production_service.py`：可配置 FFmpeg 自动合成服务、工程导入（含 POC-03 一键导入与通用方案导入）、取消清理、失败重试与不可变成片版本
- `backend/routers/video_production.py` & `backend/main.py`：挂载 14 条 `/api/video/production/*` 正式 REST 接口（全站 224 条 OpenAPI 路径 0 重复）
- `frontend/src/api.ts`、`frontend/src/components/VideoProductionPanel.tsx`、`frontend/src/pages/VideoStudio.tsx`：在现有 VideoStudio 内接入「🎞 视频制作」正式入口（代理预览、自适应画幅 `<video>`、分镜缩略图与素材替换、原创动效参数编辑、1080p 导出、渲染日志与历史不可变版本）

---

## 二、隔离环境 T01–T10 全量真实成片验收结果（`10/10 PASS`）

原始结果 JSON：`docs/gcw_video_production_v10/GCW_VIDEO_PRODUCTION_V10_TEST_RESULTS.json`

| 编号 | 验收项 | 结论 | 真实实测数据与证据 |
|---|---|---|---|
| **T01** | 导入 POC-03 真实工程并重新生成成片 | **PASS** | `T01_poc03_rebuilt_1080p.mp4`（`1920×1080 30fps`, `33.30s`, `21,018,767` bytes, H.264+AAC），13 个素材 100% 为工程相对路径（零绝对路径硬编码） |
| **T02** | 修改镜头时长并验证导出变化 | **PASS** | 乐观锁错误 rev 返回 `409`；镜头 1(-5s) + 镜头 2(+2s) 后实测导出时长精确从 `33.3s` 变为 `30.3s` |
| **T03** | 替换实际媒体素材 | **PASS** | 上传新实拍素材替换镜头 2，替换前后 8.0s 关键帧平均像素差 **`93.555 / 255`** |
| **T04** | 修改原创动效文字及颜色重渲染 | **PASS** | 改写暖橙主题与新标题，缓存正确失效重算，双格式 ProRes MOV + VP9 WebM 输出通过，27.2s 关键帧像素差 **`46.124 / 255`**（肉眼核验居中对齐与新文字生效） |
| **T05** | 代理预览与正式导出构图及时间轴一致 | **PASS** | `640×360` 代理与 `1920×1080` 正式成片时长差 `0.0s`（均 999 帧 / `33.3s`），30.2s 同帧平均像素差 **`6.314 / 255`** |
| **T06** | 同一工程重复渲染与缓存 | **PASS** | 二次渲染动效 `cache_hit: true`；产出全新不可变版本 `v4`（`renders/v004_proxy_...`），旧版 `v3` 完好保留 |
| **T07** | 任务取消、失败重试、文件清理与安全隔离 | **PASS** | 取消后状态 `cancelled` 且临时目录 `tmp/job_*` 100% 清理；重试任务成功 `done`；5 项恶意源码/非法参数安全规则全部 HTTP `400` 阻断 |
| **T08** | 第二套不同主题/3镜头/9:16竖屏成片 | **PASS** | `T08_second_plan_vertical_9_16.mp4`（`1080×1920 30fps`, `12.0s`, `4,409,047` bytes，原创竖屏标题动效），证实合成服务零硬编码 |
| **T09** | 真实退出重启 GCW 与真实前端 UI 恢复 | **PASS** | 隔离后端由 PID `36324` 完整终止并重启为 PID `1724`；Puppeteer 打开真实 GCW 前端恢复 5 镜头/5 缩略图/8 渲染记录/12 方案快照，`<video>` 成功加载播放（0 横向溢出），截图 `T09_ui_restored_production.png` |
| **T10** | 正式业务数据库隔离与现有功能无回归 | **PASS** | 正式 `data/workbench.db` 前后 SHA256 100% 一致；5 项核心既有接口全 `200`；`tsc -b && vite build` 零错误 |

---

## 三、两条不同制作方案真实成片（本机可播成品位置）

1. **横屏 16:9 科普成片（5 镜头 · 33.3s · 1920×1080）**：`docs/gcw_video_production_v10/artifacts/T01_poc03_rebuilt_1080p.mp4`（`21.02 MB`）
2. **竖屏 9:16 资讯成片（3 镜头 · 12.0s · 1080×1920）**：`docs/gcw_video_production_v10/artifacts/T08_second_plan_vertical_9_16.mp4`（`4.41 MB`）
3. **可重新编辑工程方案 JSON**：`exported_plan_medical_v10.json`、`exported_plan_vertical_v10.json`
4. **安全同步说明**：大体积 `.mp4` 成片保留在本机归档目录，不提交大二进制污染 Git 历史；全部安全源码、契约文档、关键帧/UI 截图与测试 JSON 已同步至远程审查分支 `review/gcw-uat-r4`。
