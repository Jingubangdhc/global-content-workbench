# Global Content Workbench · 变更日志 (CHANGELOG.md)

## [v0.3.2-rc] - 2026-12-01（GCW-VIDEO-STUDIO-V1.0-B-FINAL）
- **保存安全与重试机制**：`VideoStudio.tsx` 改用独立 `gcw_video_active_project_id` 与 per-project `gcw_video_draft_${vid}` 缓存，保存失败阻断切换并提供「保存失败 · 重试」入口，`handleRestoreVersionToEngine` 传递 `expected_rev`；`ROUTE_DUPS=[]`、`VITE_BUILD_OK`、T01–T12 全绿。

## [v0.3.1-rc] - 2026-12-01（GCW-VIDEO-STUDIO-V1.0-B-FIX）
- **FIX-B01 / FIX-B04**：`VideoStudio.tsx` 实现 `openProject()` 自动载入草稿/清空空工程、`gcwProjectId` 绑定防串用、`openReqSeqRef` 异步隔离、切换前自动保存、未保存提示及重命名/复制/删除确认。
- **FIX-B02 / FIX-B03**：合并 `video_studio.py` 与 `api.ts` 重复 `PATCH`/`DELETE` 路由；使用真实表名 `video_render_versions`；引入 `BEGIN IMMEDIATE` + `expected_rev` 原子并发控制。
- **FIX-B06**：将 7 条永久工程验收与测试红线写入 `AGENTS.md`。

## [v0.3.0-rc] - 2026-12-01（GCW-VIDEO-STUDIO-V1.0-B）
- **统一视频工程接管（B01—B06）**：`backend/routers/video_studio.py` 与 `frontend/src/api.ts` 新增工程重命名与乐观锁草稿保存（`PATCH /api/video/projects/{vid}`，409 防覆盖）、工程复制（`POST /duplicate`）、级联删除（`DELETE`）及后续引擎预留边界（`GET /engine-contracts`）；全量 5 组验收全绿。

## [v0.2.6-rc] - 2026-12-01（GCW-VIDEO-STUDIO-V1.0-A-FIX）
- **FIX-03 / FIX-04**：`desktop/overlay_service.js` 新增 `probeOverlayIdentity()` 严格校验 Overlay Studio 真实页面身份（拒绝把其他 200 服务误判为 Overlay Studio，且不误杀外部进程）；超时与中止启动时自动 `proc.kill()` + `taskkill /T /F` 清理进程并校验存活状态。
- **FIX-01 / FIX-02 / FIX-05 / FIX-06**：完成真实 Electron 内嵌编辑器操作、同步存档与重开闭环、冷启动自动拉起与退出零残留全量验收（`all_pass: true`）。

## [v0.2.5-rc] - 2026-11-28（GCW-VIDEO-STUDIO-V1.0-A）
- **原版 Overlay Studio 托管集成**：新增 `desktop/overlay_service.js` 并接入 `desktop/main.js` / `desktop/preload.js` / `VideoStudio.tsx`，实现 GCW Electron 自动启动原版 Overlay Studio v1.4.0（`127.0.0.1:5177/overlay-engine/`，`--strictPort --open false`）、单例防重复启动、健康检查、端口冲突报错与退出时 Windows 进程树零残留清理；`engines/overlay-studio` 原版源码零改动。

## [v0.2.4-rc] - 2026-11-28（GCW-WORKSPACE-V2-FIX-03-C）
- **FIX-C01（P0）**：`topic_hub_service.py` 抽离统一 `validate_topic_evidence_scope`，生成接口与入库接口共享一致的项目/作品/评论归属校验规则，任何无效证据均完整回滚事务且无残留选题或状态历史。
- **FIX-C02（P0）**：`CommentTopicDiscoveryPane.tsx` 改用稳定唯一 `candidate_uid` 及生成/入库独立双序列号与作用域守卫；后端严格拒绝混合有效/无效评论 ID 请求。
- **FIX-C03（P1）**：`production_package_service.py` 修复 `last_test_ok` 读取层级，区分 `connected`/`untested`/`failed`/`unconfigured`；`_check_billing_policy_for_engine` 按真实 `billing_category` 判断免费与付费。
- **FIX-C04（P1）**：`FullTextBreakdownPane.tsx` 保留三层 UI，新增安全 Markdown 渲染（标题/表格/列表/引用/粗体，禁原始 HTML）、导入 Skill 用途选择、异常显式提示与小高度滚动；取消导入 Skill 12000 字符静默截断。

## [v0.2.3-rc] - 2026-11-28（GCW-WORKSPACE-V2-FIX-03-B）
- **高赞评论生成选题 500 根治**：彻底移除 `backend/routers/topic_hub.py` 中的 `import httpx`（本机 `.venv` 未安装导致 `ModuleNotFoundError` 500），改用标准库 `urllib.request` 封装 `_call_openai_compat_chat`，按 401/402/429/504/网络/JSON 异常分类返回清晰中文业务错误。
- **独立审查缺陷 A01–A08 全修复**：区分模型 `configured`/`connected`/`text_generation_capable`/`is_translation_only` 并 400 拒绝专用翻译模型；安全校验 `source_comment_id` 禁止静默替换；校验项目/作品/评论多关联归属（跨项目 403）；修复 `origin_type='content_comment_discovery'` 并单事务原子落库 `content` + `comment` 结构化证据；全文拆解超 18000 字禁止静默截断且 `BEGIN IMMEDIATE` 原子保存历史；新增 `free_only` 费用授权拦截。
- **全文拆解 UI 三层重做**：重做 `FullTextBreakdownPane.tsx` 为标题与历史按需展开 → 5 行独立纵向配置区 → 独立报告阅读区（生成后自动折叠配置区，额外分析要求默认折叠），四档字号零横向溢出。

## [v0.2.2-rc] - 2026-11-28（GCW-WORKSPACE-V2-FIX-02）
- **FIX-01 / FIX-09（P0）**：`desktop/main.js` 新增 `set-active-view` 全局单一活动视图令牌（先同步隐藏再异步暂停），`App.tsx` 改用按需首次挂载 + `hidden` 页面保活，`EmbeddedVideoWorkspace` 增加 `lastNavigatedUrlRef` 防返回页面重复加载视频；10 次往返实测 `overlapCount = 0`。
- **FIX-03 / FIX-06（P0）**：修复二创正文 `content_markdown` 与模型 `configured/ready` 契约错配，空正文严禁标成功，历史版本展示字数/正文预览并标记异常空版本；UI 统一改名「二创文案」「生成二创文案」。
- **FIX-10（P0）**：后端 `save_topic_original_draft` 使用 `BEGIN IMMEDIATE` 严格拒绝 `client_rev <= existing_rev`；前端按 `topic_id` 维护 `localStorage` 本地待保存快照，成功前绝不清 `dirtyRef`。
- **FIX-02 / FIX-05 / FIX-07**：紧凑型横向视频数据条（宽屏实测 79px）；参考文案整句点击 `seekVideo` 并防选中复制误触；SearchHub 与弹窗统一改名「加入选题库」。
- **FIX-04 / FIX-08**：取消独立「内容拆解」主标签（四类信号移入抽屉），新增文案左侧「全文拆解」Skill 子标签与「高赞评论选题发现」工作区。

## [v0.2.1-rc] - 2026-11-28（GCW-WORKSPACE-V2-FIX-01）
- **FIX-01（P0）**：`OriginalCopyStudioPane.tsx` 与 `topic_hub_service.py` 引入单调递增 `client_rev` 修订号防旧请求覆盖；切选题/切标签页/最大化/卸载/关闭前强制 flush 未保存草稿；加载期锁定编辑区；加载失败明确报错并保护已有数据；保存失败提供重试按钮；生成期间继续编辑不覆盖最新草稿。
- **FIX-02（P0）**：`VideoMetricsBar.tsx` 与 `topic_hub_service.py` 刷新视频数据前执行前后端双重身份校验（`content_id`、`platform`、`platform_item_id`），拦截跨视频错写并修复 `cr.follower_count` 列名。
- **FIX-03（P1）**：`get_content_metrics_detail` 异常爆款倍数严格排除当前 `content_id`、去重、校验发布前历史时间、最低 3 条其他作品、标注人工收录样本代表性限制、无可靠基准显示「未知」。
- **FIX-04（P1）**：`ReferenceTranscriptPane.tsx`、`EmbeddedVideoWorkspace.tsx`、`VideoMetricsBar.tsx`、`TopicHub.tsx` 补齐切视频立即清旧字幕/旧数据与全部异步请求目标标识+版本号校验。
- **FIX-05（P1）**：`EmbeddedVideoWorkspace.tsx` 引入 `boundsOpSeqRef` + `overlayHiddenRef` 根治异步 `setBounds` 在弹窗打开后重新显示播放器的竞态。
- **FIX-06**：保留旧 `GCW_WORKSPACE_V2_TEST_RESULTS.json` 原始失败记录不篡改，新增 `GCW_WORKSPACE_V2_FIX_01_TEST_RESULTS.json` 如实记录修复前后差异与未授权付费模型 `NOT TESTED`。

## [v0.2.0-rc] - 2026-11-28（GCW-WORKSPACE-V2）
- **新增**：`frontend/src/components/workspace/` 下 4 个高内聚公共工作区组件（`EmbeddedVideoWorkspace.tsx`、`VideoMetricsBar.tsx`、`ReferenceTranscriptPane.tsx`、`OriginalCopyStudioPane.tsx`）。
- **新增**：Electron `gcw-browser:seek-video` 受控 IPC；后端 `GET/PUT /api/topic-hub/topics/{topic_id}/draft`、`GET /api/topic-hub/contents/{content_id}/metrics`、`POST /api/topic-hub/contents/{content_id}/refresh-metrics`。
- **变更**：`TopicHub.tsx` 重构为 6 层固定一体化工作区，支持视频/文案高度拖拽与参考/原创宽度拖拽；`list_topics_hub` 支持 4 种时间排序（默认最新创建优先）与日期范围筛选；`App.tsx` 支持主导航一键折叠/展开、默认舒适 16px 字号、取消旧独立「文案提取工坊」菜单入口。
- **变更**：`GCW-UI-02` 升级 `design-tokens.css` 并替换全站 15 个前端文件的硬编码 `text-[10px]`/`text-[11px]` 为可随 4 档字号动态缩放的语义字号类。

## [v0.1.15-rc] - 2026-11-28（GCW-STABLE-FIX-02）
- 修复 `desktop/main.js` 中 `const url` 重复赋值触发 `TypeError` 及 `catch` 吞异常回退为 `web` 的缺陷，拆出 `desktop/video_meta_extractor.js` 与 `desktop/test_video_meta_extractor.js`。

## [v0.1.14-rc] - 2026-11-28（GCW-STABLE-AUDIT-01）
- 修复 `VideoCaptureModal.tsx` 项目切换异步竞态，无损标记历史临时哈希记录，清理远程残留 `frontend/src/App.css`。
