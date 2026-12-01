"""SQLite 数据库建表、WAL 优化、每日自动备份与两份 Excel 种子 JSON 幂等灌库。"""
import datetime
import json
import shutil
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

from backend.config import BACKUP_DIR, DB_PATH, SEED_DIR

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    target_country TEXT DEFAULT 'United States',
    target_audience TEXT,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    category TEXT,
    subcategory TEXT,
    keyword TEXT NOT NULL,
    audience TEXT,
    formula_note TEXT,
    verify_warning TEXT,
    last_searched_at TEXT,
    UNIQUE(project_id, keyword)
);

CREATE TABLE IF NOT EXISTS creators (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    platform_creator_id TEXT NOT NULL,
    name TEXT,
    handle TEXT,
    profile_url TEXT,
    follower_count INTEGER,
    baseline_median_views REAL,
    baseline_updated_at TEXT,
    bio_text TEXT,
    detected_monetization_json TEXT,
    strengths_note TEXT,
    estimated_monthly_rev_note TEXT,
    is_starred INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(platform, platform_creator_id)
);

CREATE TABLE IF NOT EXISTS contents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    keyword_id INTEGER REFERENCES keywords(id),
    creator_id INTEGER REFERENCES creators(id),
    platform TEXT NOT NULL,
    platform_item_id TEXT NOT NULL,
    content_type TEXT,
    title TEXT,
    url TEXT NOT NULL,
    thumbnail_url TEXT,
    published_at TEXT,
    duration_sec INTEGER,
    view_count INTEGER,
    like_count INTEGER,
    comment_count INTEGER,
    views_to_followers REAL,
    outlier_score REAL,
    collect_reason TEXT,
    detected_links_json TEXT,
    status TEXT DEFAULT 'inbox',
    collected_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(platform, platform_item_id)
);

CREATE TABLE IF NOT EXISTS transcripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_id INTEGER NOT NULL UNIQUE REFERENCES contents(id) ON DELETE CASCADE,
    extract_method TEXT,
    language TEXT,
    raw_text TEXT,
    segments_json TEXT,
    translated_zh TEXT,
    hook_analysis TEXT,
    script_template_type TEXT,
    my_draft_text TEXT,
    extract_error TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_code TEXT UNIQUE,
    name TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    domain TEXT,
    access_scope TEXT,
    fee_tier TEXT,
    fee_detail TEXT,
    pricing_evidence_url TEXT,
    my_status TEXT DEFAULT 'untested',
    my_monthly_cost REAL,
    my_expire_date TEXT,
    is_pinned INTEGER DEFAULT 0,
    my_note TEXT
);

CREATE TABLE IF NOT EXISTS tool_capabilities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_id INTEGER NOT NULL REFERENCES tools(id) ON DELETE CASCADE,
    source_record_id TEXT,
    major_group TEXT,
    category TEXT,
    region TEXT,
    target_platform TEXT,
    data_nature TEXT,
    metrics_desc TEXT,
    operation_path TEXT,
    limitation_warning TEXT,
    priority TEXT
);

CREATE TABLE IF NOT EXISTS revenue_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    creator_id INTEGER REFERENCES creators(id),
    niche TEXT NOT NULL,
    monetization_type TEXT NOT NULL,
    platform TEXT NOT NULL,
    content_format TEXT,
    audience_region TEXT,
    metric_name TEXT,
    amount_min REAL,
    amount_max REAL,
    currency TEXT DEFAULT 'USD',
    period_desc TEXT,
    evidence_level TEXT NOT NULL,
    source_url TEXT,
    note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS script_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    template_type TEXT UNIQUE,
    hook_strategy TEXT,
    sample_hook TEXT,
    structure_desc TEXT,
    visual_evidence TEXT,
    ending_idea TEXT,
    cta TEXT,
    precaution TEXT
);

CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_id INTEGER REFERENCES contents(id) ON DELETE SET NULL,
    quote_text TEXT NOT NULL,
    category TEXT DEFAULT '金句',
    timestamp_sec REAL,
    source_url TEXT,
    note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS media_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_id INTEGER NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    asset_type TEXT DEFAULT 'image',
    title TEXT,
    thumb_url TEXT,
    asset_url TEXT NOT NULL,
    source_page_url TEXT,
    author TEXT,
    license TEXT,
    commercial_ok TEXT DEFAULT '需核实',
    segment_note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_id INTEGER NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    platform_comment_id TEXT,
    author TEXT,
    text TEXT NOT NULL,
    like_count INTEGER DEFAULT 0,
    is_question INTEGER DEFAULT 0,
    is_pain_point INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(content_id, platform_comment_id)
);

-- ==================== G1: 智能视频制作（A01–A16）增量表 ====================
CREATE TABLE IF NOT EXISTS video_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    topic_id INTEGER,
    content_id INTEGER REFERENCES contents(id) ON DELETE SET NULL,
    transcript_id INTEGER REFERENCES transcripts(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    aspect_ratio TEXT DEFAULT '16:9',
    fps REAL DEFAULT 30,
    duration_ms INTEGER DEFAULT 0,
    theme TEXT DEFAULT 'dark',
    reference_video_path TEXT,
    srt_text TEXT,
    srt_json TEXT,
    current_version_id INTEGER,
    draft_overlay_json TEXT,
    lint_summary_json TEXT,
    status TEXT DEFAULT 'draft',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS video_render_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_project_id INTEGER NOT NULL REFERENCES video_projects(id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL,
    schema_version TEXT DEFAULT '1.0',
    source_type TEXT DEFAULT 'manual_edit',
    overlay_json TEXT NOT NULL,
    checksum TEXT NOT NULL,
    note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(video_project_id, version_no)
);

CREATE TABLE IF NOT EXISTS render_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_uid TEXT NOT NULL UNIQUE,
    video_project_id INTEGER NOT NULL REFERENCES video_projects(id) ON DELETE CASCADE,
    version_id INTEGER REFERENCES video_render_versions(id) ON DELETE SET NULL,
    mode TEXT DEFAULT 'timeline',
    effect_id TEXT,
    format TEXT DEFAULT 'mov',
    aspect_ratio TEXT DEFAULT '16:9',
    fps REAL DEFAULT 30,
    duration_sec REAL DEFAULT 6,
    engine_version TEXT DEFAULT 'overlay-studio@1.4.0',
    state TEXT DEFAULT 'queued',
    progress INTEGER DEFAULT 0,
    progress_message TEXT,
    output_mov_path TEXT,
    output_webm_path TEXT,
    ffprobe_json TEXT,
    error_message TEXT,
    started_at TEXT,
    ended_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS editor_feedback_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    video_project_id INTEGER REFERENCES video_projects(id) ON DELETE SET NULL,
    original_version_id INTEGER,
    edited_version_id INTEGER,
    diff_json TEXT NOT NULL,
    proposed_rule TEXT NOT NULL,
    rule_category TEXT DEFAULT 'style',
    status TEXT DEFAULT 'pending',
    approved_by TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS video_custom_sfx (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    name TEXT NOT NULL,
    filename TEXT NOT NULL,
    local_rel_path TEXT NOT NULL,
    file_hash TEXT,
    license_note TEXT NOT NULL,
    source_note TEXT,
    duration_ms INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS integration_audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module TEXT NOT NULL,
    event_type TEXT NOT NULL,
    entity_type TEXT,
    entity_id TEXT,
    status TEXT,
    summary TEXT,
    payload_json TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== G2: 多平台发布中心（B01–B11）增量表 ====================
CREATE TABLE IF NOT EXISTS platform_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    platform TEXT NOT NULL,
    external_uid TEXT NOT NULL,
    display_name TEXT NOT NULL,
    local_profile_ref TEXT,
    authorization_state TEXT DEFAULT 'unverified',
    last_checked_at TEXT,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(platform, external_uid)
);

CREATE TABLE IF NOT EXISTS publish_packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id),
    topic_id INTEGER,
    video_project_id INTEGER REFERENCES video_projects(id) ON DELETE SET NULL,
    render_job_id INTEGER REFERENCES render_jobs(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    video_file_path TEXT,
    covers_json TEXT DEFAULT '{}',
    drafts_json TEXT DEFAULT '{}',
    rules_version TEXT DEFAULT 'gcw-rules-2026.11',
    schedule_timezone TEXT DEFAULT 'Asia/Shanghai',
    validation_json TEXT,
    content_hash TEXT,
    status TEXT DEFAULT 'draft',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS publish_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER NOT NULL REFERENCES publish_packages(id) ON DELETE CASCADE,
    account_id INTEGER REFERENCES platform_accounts(id) ON DELETE SET NULL,
    platform TEXT NOT NULL,
    version_no INTEGER DEFAULT 1,
    idempotency_key TEXT NOT NULL UNIQUE,
    state TEXT DEFAULT 'draft',
    approval_scope TEXT DEFAULT 'fill_only',
    scheduled_at TEXT,
    actual_published_at TEXT,
    external_item_id TEXT,
    published_url TEXT,
    last_error TEXT,
    logs_json TEXT DEFAULT '[]',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== R1: 统一动效注册中心增量表（可执行资产与参考资料严格分离） ====================
CREATE TABLE IF NOT EXISTS motion_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id TEXT NOT NULL UNIQUE,
    version TEXT NOT NULL DEFAULT '1.0.0',
    name TEXT NOT NULL,
    engine_type TEXT NOT NULL,            -- overlay_native | motion_lab_builtin | motion_lab_dsl | motion_lab_sandbox_js
    group_id TEXT NOT NULL DEFAULT 'G01', -- 对应 28 组分类 G01..G28
    skeleton_spec_json TEXT NOT NULL DEFAULT '{}',
    params_schema_json TEXT NOT NULL DEFAULT '{}',
    narrative_purposes_json TEXT NOT NULL DEFAULT '[]',
    default_content_json TEXT NOT NULL DEFAULT '{}',
    default_skin_json TEXT NOT NULL DEFAULT '{}',
    sound_cues_json TEXT NOT NULL DEFAULT '[]',
    timeline_behavior_json TEXT NOT NULL DEFAULT '{}',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    source_type TEXT NOT NULL DEFAULT 'manual', -- overlay_v1.4 | lab_builtin | ai_config_combo | ai_dsl_original | reference_reverse
    license_note TEXT NOT NULL DEFAULT 'Internal',
    status TEXT NOT NULL DEFAULT 'draft', -- draft | sandbox_passed | approved | deprecated
    is_executable INTEGER NOT NULL DEFAULT 1,
    usage_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS motion_asset_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id TEXT NOT NULL REFERENCES motion_assets(asset_id) ON DELETE CASCADE,
    version TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    checksum TEXT NOT NULL,
    change_note TEXT,
    gate_report_json TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(asset_id, version)
);

CREATE TABLE IF NOT EXISTS motion_dev_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_uid TEXT NOT NULL UNIQUE,
    video_project_id INTEGER REFERENCES video_projects(id) ON DELETE SET NULL,
    group_id TEXT DEFAULT 'G05',
    title TEXT NOT NULL,
    requirement_prompt TEXT NOT NULL,
    suggested_structure_json TEXT DEFAULT '{}',
    time_range_json TEXT DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open',  -- open | in_progress | verified | closed
    linked_asset_id TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== R5: 统一个人风格 DNA 增量表（审批/版本/项目覆盖/锁定/回滚） ====================
CREATE TABLE IF NOT EXISTS style_dna_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL DEFAULT 'global', -- global | project
    project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'draft', -- draft | approved | locked | archived
    theme TEXT NOT NULL DEFAULT 'dark',
    motion_intensity REAL NOT NULL DEFAULT 1.0,
    radius_scale REAL NOT NULL DEFAULT 1.0,
    accent_primary TEXT NOT NULL DEFAULT '#3b82f6',
    pacing_density TEXT NOT NULL DEFAULT 'balanced', -- dense | balanced | minimal
    approved_rules_json TEXT NOT NULL DEFAULT '[]',
    palette_json TEXT NOT NULL DEFAULT '[]',
    note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS style_dna_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL DEFAULT 'global',
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    event_source TEXT NOT NULL,           -- lab_feedback | editor_diff | reference_pick | asset_usage
    action TEXT NOT NULL,                 -- like | dislike | diff_rule | select | use
    payload_json TEXT NOT NULL DEFAULT '{}',
    approval_status TEXT NOT NULL DEFAULT 'pending', -- pending | approved | rejected
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== KOUBO-SKILL-P2: AI 智能剪辑任务、不可变成片版本与 ChatCut 工程锁 ====================
CREATE TABLE IF NOT EXISTS ai_video_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL UNIQUE,
    idempotency_key TEXT,
    video_project_id INTEGER REFERENCES video_projects(id) ON DELETE SET NULL,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    agent_id TEXT NOT NULL DEFAULT 'antigravity-native',
    engine_id TEXT NOT NULL DEFAULT 'chatcut_desktop',
    skill_id TEXT NOT NULL DEFAULT 'premium-talk-edit',
    skill_version TEXT NOT NULL DEFAULT '0.2.0',
    execution_mode TEXT NOT NULL DEFAULT 'mode_a_external_agent',
    input_manifest_json TEXT NOT NULL DEFAULT '{}',
    visual_plan_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'WaitingForAgent',
    output_manifest_json TEXT NOT NULL DEFAULT '{}',
    external_project_id TEXT,
    external_project_path TEXT,
    output_video_path TEXT,
    quality_report_json TEXT,
    cost_report_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT DEFAULT '',
    claim_lock_json TEXT,
    execution_log_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ai_video_job_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES ai_video_jobs(job_id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL,
    parent_version_no INTEGER,
    edit_scope TEXT NOT NULL DEFAULT 'full', -- full | segment
    segment_range_json TEXT NOT NULL DEFAULT '{}',
    visual_plan_json TEXT NOT NULL DEFAULT '{}',
    external_project_id TEXT,
    output_video_path TEXT NOT NULL,
    ffprobe_json TEXT NOT NULL DEFAULT '{}',
    quality_report_json TEXT,
    checksum TEXT NOT NULL,
    note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(job_id, version_no)
);

CREATE TABLE IF NOT EXISTS chatcut_project_locks (
    external_project_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    locked_at TEXT NOT NULL,
    expires_at REAL NOT NULL
);

-- ==================== SEARCH-PHASE-1: 通用关键词研究任务与候选词矩阵增量表 ====================
CREATE TABLE IF NOT EXISTS research_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_uid TEXT NOT NULL UNIQUE,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    seed_keyword TEXT NOT NULL,
    entity_type TEXT DEFAULT '',
    research_goal TEXT DEFAULT '',
    depth_mode TEXT NOT NULL DEFAULT 'quick', -- quick(10-20) | standard(30-60) | deep(100-200)
    target_region TEXT DEFAULT '',
    target_language TEXT DEFAULT '',
    filters_json TEXT NOT NULL DEFAULT '{}',
    selected_platforms_json TEXT NOT NULL DEFAULT '[]',
    budget_json TEXT NOT NULL DEFAULT '{}',
    selected_dimensions_json TEXT NOT NULL DEFAULT '[]',
    llm_meta_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'created', -- created | expanding | ready | failed | cancelled
    error_message TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS keyword_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES research_tasks(id) ON DELETE CASCADE,
    legacy_keyword_id INTEGER REFERENCES keywords(id) ON DELETE SET NULL,
    query_text TEXT NOT NULL,
    language TEXT DEFAULT 'zh',
    dimension TEXT NOT NULL DEFAULT '通用',
    expansion_type TEXT DEFAULT 'ai', -- synonym | hypernym | hyponym | related | question | contrast | temporal | cross_lang | user | seed
    intent TEXT DEFAULT '',
    platform_hint TEXT DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'ai', -- seed | ai | market | user
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    discovery_reason TEXT DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 50,
    is_selected INTEGER NOT NULL DEFAULT 1,
    exec_status TEXT NOT NULL DEFAULT 'pending', -- pending | searching | done | failed | skipped
    result_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(task_id, query_text)
);

-- ==================== SEARCH-PHASE-2: 批量真实搜索调度、多项目作品关联与指标快照增量表 ====================
CREATE TABLE IF NOT EXISTS search_batch_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_uid TEXT NOT NULL UNIQUE,
    task_id INTEGER REFERENCES research_tasks(id) ON DELETE SET NULL,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    selected_platforms_json TEXT NOT NULL DEFAULT '[]',
    budget_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued', -- queued | running | paused | completed | partial_failed | cancelled | failed
    total_queries INTEGER NOT NULL DEFAULT 0,
    completed_queries INTEGER NOT NULL DEFAULT 0,
    failed_queries INTEGER NOT NULL DEFAULT 0,
    skipped_queries INTEGER NOT NULL DEFAULT 0,
    total_results INTEGER NOT NULL DEFAULT 0,
    request_count INTEGER NOT NULL DEFAULT 0,
    cost_report_json TEXT NOT NULL DEFAULT '{}',
    execution_log_json TEXT NOT NULL DEFAULT '[]',
    error_message TEXT DEFAULT '',
    started_at TEXT,
    ended_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS search_query_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES search_batch_runs(id) ON DELETE CASCADE,
    task_id INTEGER REFERENCES research_tasks(id) ON DELETE SET NULL,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    candidate_id INTEGER REFERENCES keyword_candidates(id) ON DELETE SET NULL,
    keyword_text TEXT NOT NULL,
    platform TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | running | completed | failed | unconfigured | needs_auth | manual_only | cancelled
    request_count INTEGER NOT NULL DEFAULT 0,
    result_count INTEGER NOT NULL DEFAULT 0,
    data_source TEXT DEFAULT '',
    error_message TEXT DEFAULT '',
    started_at TEXT,
    ended_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(batch_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS project_content_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    content_id INTEGER NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    task_id INTEGER REFERENCES research_tasks(id) ON DELETE SET NULL,
    batch_id INTEGER REFERENCES search_batch_runs(id) ON DELETE SET NULL,
    query_run_id INTEGER REFERENCES search_query_runs(id) ON DELETE SET NULL,
    candidate_id INTEGER REFERENCES keyword_candidates(id) ON DELETE SET NULL,
    keyword_text TEXT DEFAULT '',
    platform TEXT NOT NULL,
    rank_no INTEGER,
    data_source TEXT DEFAULT '',
    availability_status TEXT DEFAULT 'ok',
    discovered_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(project_id, content_id, query_run_id)
);

CREATE TABLE IF NOT EXISTS content_metric_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_id INTEGER NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    views INTEGER,
    likes INTEGER,
    comments INTEGER,
    favorites INTEGER,
    shares INTEGER,
    followers INTEGER,
    outlier_score REAL,
    baseline_sample_n INTEGER,
    data_source TEXT DEFAULT '',
    availability_status TEXT DEFAULT 'partial',
    collected_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== SEARCH-PHASE-3: 市场验证、主题聚类、反向词与统一选题证据表（兼容 Phase 4 TopicHub） ====================
CREATE TABLE IF NOT EXISTS market_validations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES search_batch_runs(id) ON DELETE SET NULL,
    task_id INTEGER REFERENCES research_tasks(id) ON DELETE SET NULL,
    topic_id INTEGER,
    rule_version TEXT NOT NULL DEFAULT 'gcw-mv-v1.0',
    sample_count INTEGER NOT NULL DEFAULT 0,
    unique_creators_count INTEGER NOT NULL DEFAULT 0,
    platforms_json TEXT NOT NULL DEFAULT '[]',
    validation_grade TEXT NOT NULL DEFAULT 'U', -- U | B | A | S
    evidence_coverage_pct REAL NOT NULL DEFAULT 0.0,
    eight_dims_json TEXT NOT NULL DEFAULT '{}',
    four_signals_json TEXT NOT NULL DEFAULT '{}',
    experimental_market_score REAL,
    production_fit_json TEXT NOT NULL DEFAULT '{}',
    recommendation TEXT NOT NULL DEFAULT '暂时搁置', -- 优先制作 | 重点储备 | 原创试验 | 暂时搁置
    missing_evidence_json TEXT NOT NULL DEFAULT '[]',
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    conclusion TEXT DEFAULT '',
    llm_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS topic_clusters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES search_batch_runs(id) ON DELETE SET NULL,
    cluster_title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '热门内容方向',
    summary TEXT DEFAULT '',
    source_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    comment_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    llm_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reverse_keywords (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES search_batch_runs(id) ON DELETE SET NULL,
    task_id INTEGER REFERENCES research_tasks(id) ON DELETE SET NULL,
    parent_keyword TEXT DEFAULT '',
    keyword TEXT NOT NULL,
    discovery_type TEXT NOT NULL DEFAULT 'market_discovery', -- market_discovery | ai_inspiration
    source_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    discovery_reason TEXT DEFAULT '',
    research_dimension TEXT DEFAULT '',
    suggested_platforms_json TEXT NOT NULL DEFAULT '[]',
    missing_evidence_json TEXT NOT NULL DEFAULT '[]',
    validation_status TEXT NOT NULL DEFAULT 'unverified', -- unverified | validating | verified | insufficient
    round_no INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    batch_id INTEGER REFERENCES search_batch_runs(id) ON DELETE SET NULL,
    task_id INTEGER REFERENCES research_tasks(id) ON DELETE SET NULL,
    topic_title TEXT NOT NULL,
    research_question TEXT DEFAULT '',
    angle TEXT DEFAULT '',
    origin_type TEXT NOT NULL DEFAULT 'B_market_derived', -- A_original_matched | B_market_derived | C_ai_or_human_inspiration
    discovery_reason TEXT DEFAULT '',
    source_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    suggested_queries_json TEXT NOT NULL DEFAULT '[]',
    missing_evidence_json TEXT NOT NULL DEFAULT '[]',
    validation_status TEXT NOT NULL DEFAULT 'unverified', -- unverified | insufficient | validating | B | A | S
    production_status TEXT NOT NULL DEFAULT '新发现', -- 新发现 | 待验证 | 证据不足 | 已验证 | 已收藏 | 待制作 | 制作中 | 已发布 | 已搁置
    is_favorite INTEGER NOT NULL DEFAULT 0,
    recommendation TEXT DEFAULT '待评估',
    user_override_recommendation TEXT DEFAULT '',
    production_fit_json TEXT NOT NULL DEFAULT '{}',
    second_round_batch_id INTEGER REFERENCES search_batch_runs(id) ON DELETE SET NULL,
    round_no INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS topic_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    evidence_type TEXT NOT NULL, -- content | comment | validation | snapshot
    ref_id INTEGER NOT NULL,
    ref_url TEXT DEFAULT '',
    snippet TEXT DEFAULT '',
    provenance TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(topic_id, evidence_type, ref_id)
);

CREATE TABLE IF NOT EXISTS topic_relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    parent_topic_id INTEGER REFERENCES topics(id) ON DELETE CASCADE,
    child_topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL DEFAULT 'derived', -- derived | second_round | similar | merged
    parent_keyword TEXT DEFAULT '',
    source_evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    reason TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== SEARCH-PHASE-4: 选题状态历史与无损合并审计表（复用 topics，绝不建第二套选题库） ====================
CREATE TABLE IF NOT EXISTS topic_status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL, -- production_status | validation_status | is_favorite | fact_check_status | script_ready | merged
    old_value TEXT DEFAULT '',
    new_value TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    changed_by TEXT NOT NULL DEFAULT 'user',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS topic_merge_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    target_topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    source_topic_id INTEGER NOT NULL,
    source_snapshot_json TEXT NOT NULL DEFAULT '{}',
    merged_evidence_count INTEGER NOT NULL DEFAULT 0,
    merged_keywords_json TEXT NOT NULL DEFAULT '[]',
    reason TEXT DEFAULT '',
    is_restored INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== SEARCH-PHASE-5: 原创文案多版本与标准化创作资料包导出表 ====================
CREATE TABLE IF NOT EXISTS topic_script_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL DEFAULT 1,
    version_kind TEXT NOT NULL DEFAULT 'user_final', -- reference_transcript | ai_structure | user_viewpoint | ai_draft | user_final
    title TEXT DEFAULT '',
    skill_name TEXT DEFAULT 'manual',
    content_markdown TEXT NOT NULL DEFAULT '',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    facts_vs_opinions_json TEXT NOT NULL DEFAULT '{}',
    llm_meta_json TEXT NOT NULL DEFAULT '{}',
    is_final INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT 'user',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- GCW-UAT-R4-D: 文案工坊独立原创文案版本表（支持多篇参考文案 + 自定义 Skill + 多模型切换，绝不覆盖原始参考文案）
CREATE TABLE IF NOT EXISTS studio_original_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL DEFAULT 1,
    primary_content_id INTEGER REFERENCES contents(id) ON DELETE SET NULL,
    topic_id INTEGER REFERENCES topics(id) ON DELETE SET NULL,
    version_no INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL DEFAULT '',
    skill_id TEXT NOT NULL DEFAULT 'manual',
    skill_name TEXT NOT NULL DEFAULT '',
    engine_id TEXT NOT NULL DEFAULT '',
    model_id TEXT NOT NULL DEFAULT '',
    reference_content_ids_json TEXT NOT NULL DEFAULT '[]',
    extra_requirements TEXT NOT NULL DEFAULT '',
    content_markdown TEXT NOT NULL DEFAULT '',
    source_refs_json TEXT NOT NULL DEFAULT '[]',
    facts_vs_opinions_json TEXT NOT NULL DEFAULT '{}',
    llm_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS production_packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_uid TEXT NOT NULL UNIQUE,
    package_version INTEGER NOT NULL DEFAULT 1,
    schema_version TEXT NOT NULL DEFAULT 'gcw-pkg-v1.0',
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    script_version_id INTEGER REFERENCES topic_script_versions(id) ON DELETE SET NULL,
    export_dir TEXT NOT NULL DEFAULT '',
    md_path TEXT NOT NULL DEFAULT '',
    zip_path TEXT NOT NULL DEFAULT '',
    manifest_path TEXT NOT NULL DEFAULT '',
    sha256_zip TEXT DEFAULT '',
    completeness_report_json TEXT NOT NULL DEFAULT '{}',
    evidence_snapshot_json TEXT NOT NULL DEFAULT '{}',
    missing_materials_json TEXT NOT NULL DEFAULT '[]',
    manifest_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- ==================== GCW-UAT-FIX-02: 无限级研究维度树、候选选题假设、人工证据与最小操作日志 ====================
CREATE TABLE IF NOT EXISTS research_tree_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    root_topic TEXT NOT NULL DEFAULT '',
    parent_id INTEGER REFERENCES research_tree_nodes(id) ON DELETE CASCADE,
    level INTEGER NOT NULL DEFAULT 0, -- 0=原始主题, 1=一级维度, 2=二级维度, 3+=多级子维度
    name TEXT NOT NULL,
    node_type TEXT NOT NULL DEFAULT 'dimension', -- root | dimension
    origin TEXT NOT NULL DEFAULT 'ai', -- ai | user
    is_selected INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS research_candidate_topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    root_node_id INTEGER REFERENCES research_tree_nodes(id) ON DELETE SET NULL,
    selected_node_ids_json TEXT NOT NULL DEFAULT '[]',
    selected_path_labels_json TEXT NOT NULL DEFAULT '[]',
    title TEXT NOT NULL,
    angle TEXT DEFAULT '',
    research_hypothesis TEXT DEFAULT '',
    search_queries_zh_json TEXT NOT NULL DEFAULT '[]',
    search_queries_en_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending', -- pending | researching | confirmed | eliminated
    confirmed_topic_id INTEGER REFERENCES topics(id) ON DELETE SET NULL,
    user_notes TEXT DEFAULT '',
    judge_reason TEXT DEFAULT '',
    llm_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS manual_research_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    candidate_topic_id INTEGER REFERENCES research_candidate_topics(id) ON DELETE CASCADE,
    confirmed_topic_id INTEGER REFERENCES topics(id) ON DELETE SET NULL,
    content_id INTEGER REFERENCES contents(id) ON DELETE SET NULL,
    evidence_type TEXT NOT NULL DEFAULT 'video', -- video | article | comment_text | data_snapshot | screenshot
    url TEXT DEFAULT '',
    title TEXT DEFAULT '',
    author TEXT DEFAULT '',
    platform TEXT DEFAULT 'web',
    published_at TEXT DEFAULT '',
    view_count INTEGER,
    like_count INTEGER,
    comment_count INTEGER,
    share_count INTEGER,
    favorite_count INTEGER,
    follower_count INTEGER,
    selected_text TEXT DEFAULT '',
    screenshot_path TEXT DEFAULT '',
    search_keyword TEXT DEFAULT '',
    user_note TEXT DEFAULT '',
    data_source TEXT DEFAULT 'manual_sidepanel',
    capture_method TEXT DEFAULT 'manual_form', -- page_assist_confirmed | manual_form | visible_tab_screenshot
    recorded_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS research_action_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    candidate_topic_id INTEGER REFERENCES research_candidate_topics(id) ON DELETE SET NULL,
    action_type TEXT NOT NULL, -- dimension_select | candidate_generate | platform_open | query_edit | evidence_capture | candidate_edit | candidate_judge | topic_confirm
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def normalize_url(url: str) -> tuple[str, str]:
    """规范化网址并提取主域名，用于合并同类工具主卡。"""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return u, ""
    p = urlparse(u)
    host = p.netloc.lower().lstrip("www.")
    norm = f"{p.scheme}://{p.netloc.lower()}{p.path.rstrip('/')}"
    if p.query:
        norm += f"?{p.query}"
    return norm, host


def map_access_scope(raw: str) -> str:
    s = (raw or "").strip()
    if "自有" in s:
        return "own_only"
    if "部分公开" in s or "授权合作" in s:
        return "partial"
    if "公开竞品" in s:
        return "competitor"
    if "间接" in s:
        return "indirect"
    return "unknown"


def map_fee_tier(raw: str, raw_orig: str = "") -> str:
    s = f"{raw} {raw_orig}"
    if "付费为主" in s:
        return "paid"
    if "限额免费" in s or "套餐" in s or "需资格" in s:
        return "freemium"
    if "免费核心" in s:
        return "free"
    return "unknown"


# 同名工具跨表收费分层说明（解决 S 表限额免费 vs M 表付费为主的冲突）
LAYERED_FEE_HINTS = {
    "fastmoss.com": ("paid", "基础榜单浏览：🟡 注册限免｜带货视频 GMV/销量明细与导出：🔴 付费会员"),
    "kalodata.com": ("paid", "7天体验试用｜TikTok Shop 带货视频 GMV/达人/选品：🔴 付费为主"),
    "dy.feigua.cn": ("paid", "基础榜单：🟡 注册限免｜抖音短视频/直播带货 GMV 明细：🔴 付费为主"),
    "feigua.cn": ("paid", "基础榜单：🟡 注册限免｜综合短视频/直播电商明细：🔴 付费为主"),
    "chanmama.com": ("paid", "基础榜单：🟡 注册限免｜抖音短视频/直播带货 GMV 明细：🔴 付费为主"),
    "huitun.com": ("paid", "基础达人榜：🟡 注册限免｜带货 GMV/直播明细：🔴 付费为主"),
    "qian-gua.com": ("paid", "官方提供会员版本与试用｜小红书爆款笔记/直播带货：🔴 付费为主"),
    "youwant.cn": ("paid", "视频号基础概览：🟡 限免｜视频号直播带货 GMV 估算：🔴 付费为主"),
    "xingtu.cn": ("freemium", "🟡 官方星图撮合后台：需达人或广告主/品牌资格登录查看刊例报价"),
    "pgy.xiaohongshu.com": ("freemium", "🟡 官方蒲公英后台：需达人或品牌账号登录查看商业报价"),
    "huahuo.bilibili.com": ("freemium", "🟡 官方B站花火后台：需UP主或品牌账号登录查看合作报价"),
    "kling.kuaishou.com": ("freemium", "🟡 官方快手磁力聚星：需对应角色登录查看达人商业报价"),
}

# 跨表补齐映射：把内容库里明确能看同行收益的工具关联到对应商业变现赛道
CROSS_TABLE_SUPPLEMENTS = [
    ("https://ks.feigua.cn", "飞瓜快手", "短视频带货", "国内", "快手", "第三方估算", "快手达人短视频带货、商品销量与增长估算", "短视频/达人榜", "第三方估算，需套餐解锁明细", "A 核心"),
    ("https://www.qian-gua.com", "千瓜数据", "短视频带货", "国内", "小红书", "第三方估算", "小红书商业带货笔记、商品种草与达人表现", "商品/品牌/笔记搜索", "第三方估算，会员收费", "A 核心"),
    ("https://playboard.co", "Playboard", "直播打赏", "海外", "YouTube", "公开代理指标", "YouTube Super Chat 打赏榜、频道全球排名", "Super Chat Rankings", "基于公开打赏估算，不含私下商单", "A 核心"),
    ("https://www.viewstats.com", "Viewstats", "流量分成/RPM", "海外", "YouTube", "第三方估算", "频道月播放量趋势、Outlier 异常爆款与估算收益", "搜索频道 @handle → Channelytics", "第三方模型估算，非真实后台 RPM", "A 核心"),
    ("https://www.noxinfluencer.com", "NoxInfluencer", "流量分成/RPM", "海外", "YouTube", "第三方估算", "YouTube/海外网红播放估算、频道广告收益区间", "搜索频道名", "粗略区间估算，仅供参考", "B 按需"),
    ("https://substack.com/discover", "Substack Discover", "知识付费/订阅", "海外", "Substack", "公开代理指标", "各细分赛道头部付费 Newsletter 榜单与订阅规模", "Discover → 选分类 → Rising / Top Paid", "仅展示公开排行，不含净到手", "A 核心"),
    ("https://inboxreads.co", "InboxReads", "知识付费/订阅", "海外", "Substack", "公开代理指标", "细分领域 Newsletter 发现与订阅者估算", "按领域筛选", "估算指标", "B 按需"),
    ("https://reletter.com", "Reletter", "知识付费/订阅", "海外", "Substack", "第三方估算", "Newsletter 搜索、作者发刊频率与受众研究", "搜索关键词或作者", "付费为主", "B 按需"),
]


def backup_database_daily() -> None:
    """每日首次启动自动备份 SQLite，最多保留近 14 份。"""
    if not DB_PATH.exists():
        return
    today = datetime.date.today().strftime("%Y%m%d")
    dst = BACKUP_DIR / f"workbench_{today}.db"
    if not dst.exists():
        try:
            shutil.copy2(DB_PATH, dst)
        except Exception:
            pass
    backups = sorted(BACKUP_DIR.glob("workbench_*.db"), reverse=True)
    for old in backups[14:]:
        try:
            old.unlink()
        except Exception:
            pass


def init_db() -> dict:
    """初始化表结构并幂等导入种子数据。"""
    conn = get_conn()
    conn.executescript(SCHEMA_SQL)

    video_columns = {row["name"] for row in conn.execute("PRAGMA table_info(video_projects)")}
    if "original_version_id" not in video_columns:
        conn.execute(
            "ALTER TABLE video_projects ADD COLUMN original_version_id INTEGER "
            "REFERENCES studio_original_versions(id) ON DELETE RESTRICT"
        )

    # 幂等迁移：为老库 transcripts / comments 表追加新字段
    tr_cols = {r["name"] for r in conn.execute("PRAGMA table_info(transcripts)").fetchall()}
    if "heatmap_json" not in tr_cols:
        conn.execute("ALTER TABLE transcripts ADD COLUMN heatmap_json TEXT")
    if "breakdown_json" not in tr_cols:
        conn.execute("ALTER TABLE transcripts ADD COLUMN breakdown_json TEXT")
    cm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(comments)").fetchall()}
    if "translated_zh" not in cm_cols:
        conn.execute("ALTER TABLE comments ADD COLUMN translated_zh TEXT")

    # GCW-UAT-FIX-02 幂等迁移：为 contents 增加人工文案收录标记，严格隔离研究证据与文案工坊
    cnt_cols = {r["name"] for r in conn.execute("PRAGMA table_info(contents)").fetchall()}
    if "manual_transcript_collected" not in cnt_cols:
        conn.execute("ALTER TABLE contents ADD COLUMN manual_transcript_collected INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE contents SET manual_transcript_collected = 1 WHERE id IN (SELECT DISTINCT content_id FROM transcripts)")

    # SEARCH-PHASE-4 幂等迁移：为已有 topics 表补齐完整选题档案字段（零数据覆盖）
    tp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(topics)").fetchall()}
    for col_name, col_def in [
        ("target_audience", "TEXT DEFAULT ''"),
        ("tags_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("keywords_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("task_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("fact_check_status", "TEXT NOT NULL DEFAULT '待核实'"),
        ("differentiation_notes", "TEXT DEFAULT ''"),
        ("user_notes", "TEXT DEFAULT ''"),
        ("script_ready", "INTEGER NOT NULL DEFAULT 0"),
        ("merged_into_topic_id", "INTEGER"),
        ("validation_rule_version", "TEXT DEFAULT 'gcw-mv-v1.0'"),
        ("validation_reason", "TEXT DEFAULT ''"),
        ("evidence_coverage_pct", "REAL DEFAULT 0.0"),
        ("four_signals_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("is_archived", "INTEGER NOT NULL DEFAULT 0"),
    ]:
        if col_name not in tp_cols:
            conn.execute(f"ALTER TABLE topics ADD COLUMN {col_name} {col_def}")

    ma_cols = {r["name"] for r in conn.execute("PRAGMA table_info(media_assets)").fetchall()}
    for col_name, col_type in [
        ("project_id", "INTEGER"),
        ("local_rel_path", "TEXT"),
        ("file_hash", "TEXT"),
        ("mime_type", "TEXT"),
        ("duration_ms", "INTEGER"),
        ("provenance_json", "TEXT"),
    ]:
        if col_name not in ma_cols:
            conn.execute(f"ALTER TABLE media_assets ADD COLUMN {col_name} {col_type}")

    # GCW-ASSET-01 幂等迁移：复用 contents 与 topic_evidence 补齐一键视频收录字段（缺失严格为 NULL，零旧数据覆盖）
    c_cols_ext = {r["name"] for r in conn.execute("PRAGMA table_info(contents)").fetchall()}
    for col_name, col_def in [
        ("favorite_count", "INTEGER"),
        ("share_count", "INTEGER"),
        ("author_name", "TEXT"),
        ("author_url", "TEXT"),
        ("author_follower_count", "INTEGER"),
        ("engagement_rate", "REAL"),
        ("data_source", "TEXT"),
        ("search_keyword", "TEXT"),
        ("research_tags_json", "TEXT DEFAULT '[]'"),
        ("manual_captured_at", "TEXT"),
        ("original_share_url", "TEXT DEFAULT ''"),
        ("url_edit_history_json", "TEXT DEFAULT '[]'"),
    ]:
        if col_name not in c_cols_ext:
            conn.execute(f"ALTER TABLE contents ADD COLUMN {col_name} {col_def}")

    te_cols = {r["name"] for r in conn.execute("PRAGMA table_info(topic_evidence)").fetchall()}
    for col_name, col_def in [
        ("research_tags_json", "TEXT DEFAULT '[]'"),
        ("capture_reason", "TEXT DEFAULT ''"),
        ("manual_captured_at", "TEXT"),
    ]:
        if col_name not in te_cols:
            conn.execute(f"ALTER TABLE topic_evidence ADD COLUMN {col_name} {col_def}")

    # GCW-TRANS-01 幂等迁移：补齐 transcripts 时间覆盖/翻译元数据，并建立逐段双语译文与用量日志表
    # GCW-UAT-R4-B 幂等迁移：为 research_candidate_topics 增加锁定标记 is_locked
    rc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(research_candidate_topics)").fetchall()}
    if rc_cols and "is_locked" not in rc_cols:
        conn.execute("ALTER TABLE research_candidate_topics ADD COLUMN is_locked INTEGER NOT NULL DEFAULT 0")

    tr_cols_ext = {r["name"] for r in conn.execute("PRAGMA table_info(transcripts)").fetchall()}
    for col_name, col_def in [
        ("video_duration_sec", "REAL"),
        ("subtitle_coverage_start", "REAL"),
        ("subtitle_coverage_end", "REAL"),
        ("translation_engine", "TEXT"),
        ("translation_model", "TEXT"),
        ("translation_source_hash", "TEXT"),
    ]:
        if col_name not in tr_cols_ext:
            conn.execute(f"ALTER TABLE transcripts ADD COLUMN {col_name} {col_def}")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS subtitle_translations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content_id INTEGER NOT NULL REFERENCES contents(id) ON DELETE CASCADE,
            segment_idx INTEGER NOT NULL,
            source_text TEXT NOT NULL,
            translated_text TEXT DEFAULT '',
            start_sec REAL NOT NULL,
            end_sec REAL,
            end_source TEXT DEFAULT 'unknown',
            source_lang TEXT DEFAULT '',
            target_lang TEXT NOT NULL DEFAULT 'zh-CN',
            engine_id TEXT DEFAULT '',
            model_id TEXT DEFAULT '',
            source_hash TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            is_manual_edited INTEGER NOT NULL DEFAULT 0,
            translated_at TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(content_id, segment_idx, target_lang)
        );
        CREATE INDEX IF NOT EXISTS idx_sub_trans_content_lang
            ON subtitle_translations(content_id, target_lang, segment_idx);

        CREATE TABLE IF NOT EXISTS translation_usage_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content_id INTEGER REFERENCES contents(id) ON DELETE SET NULL,
            engine_id TEXT NOT NULL,
            model_id TEXT DEFAULT '',
            billing_mode TEXT DEFAULT 'free_only',
            operation_type TEXT NOT NULL DEFAULT 'translate_segments',
            source_chars INTEGER DEFAULT 0,
            target_chars INTEGER DEFAULT 0,
            prompt_tokens INTEGER DEFAULT 0,
            completion_tokens INTEGER DEFAULT 0,
            total_tokens INTEGER DEFAULT 0,
            estimated_cost_cny REAL DEFAULT 0.0,
            cache_hit INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'ok',
            error_message TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_trans_usage_created
            ON translation_usage_logs(created_at);
        """
    )

    # 默认设置（含 Feature Flags：默认关闭，经用户逐门批准后开启）
    defaults = {
        "cookie_browser": "none",  # none / chrome / edge
        "low_follower_threshold": "50000",
        "theme": "terminal_dark",
        "feature_video_studio": "1",
        "feature_publish_hub": "1",
        "feature_performance_hub": "0",
        "feature_obsidian_check": "0",
        "translation_auto_translate": "0",
        "translation_billing_mode": "free_only",
        "translation_monthly_char_limit": "500000",
        "translation_monthly_budget_cny": "20",
        "translation_default_target_lang": "zh-CN",
    }
    for k, v in defaults.items():
        conn.execute("INSERT OR IGNORE INTO app_settings(key, value) VALUES (?, ?)", (k, v))
    # G2 已获用户批准，确保老库升级后开启 PublishHub 开关
    conn.execute("UPDATE app_settings SET value = '1' WHERE key = 'feature_publish_hub'")

    # 默认项目
    conn.execute(
        "INSERT OR IGNORE INTO projects(name, target_country, target_audience, notes) VALUES (?, ?, ?, ?)",
        ("跨境医疗（海外）", "United States", "美国/英国英文受众、赴华医疗与旅行者", "对应 HuaHui 海外内容研究 SOP"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO projects(name, target_country, target_audience, notes) VALUES (?, ?, ?, ?)",
        ("商业认知与变现", "Global", "全球创作者、短视频带货与独立站观察", "研究各赛道高变现模式与案例"),
    )
    proj_id = conn.execute("SELECT id FROM projects WHERE name = '跨境医疗（海外）'").fetchone()["id"]

    # 1. 导入 SOP 22 条种子关键词
    kw_file = SEED_DIR / "sop_db" / "03_关键词检索.json"
    if kw_file.exists() and conn.execute("SELECT COUNT(*) FROM keywords").fetchone()[0] == 0:
        for r in json.loads(kw_file.read_text(encoding="utf-8")):
            kw = (r.get("英语搜索词（可改）") or "").strip()
            if not kw:
                continue
            conn.execute(
                """INSERT OR IGNORE INTO keywords
                   (project_id, category, subcategory, keyword, audience, formula_note, verify_warning)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    proj_id,
                    r.get("内容赛道", ""),
                    r.get("子类", ""),
                    kw,
                    r.get("潜在观众", ""),
                    r.get("你国内公式对应", ""),
                    r.get("特别核实", ""),
                ),
            )

    # 2. 导入 SOP 5 种脚本结构模板
    tpl_file = SEED_DIR / "sop_db" / "10_脚本结构.json"
    if tpl_file.exists() and conn.execute("SELECT COUNT(*) FROM script_templates").fetchone()[0] == 0:
        for r in json.loads(tpl_file.read_text(encoding="utf-8")):
            t = (r.get("结构类型") or "").strip()
            if not t:
                continue
            conn.execute(
                """INSERT OR IGNORE INTO script_templates
                   (template_type, hook_strategy, sample_hook, structure_desc, visual_evidence, ending_idea, cta, precaution)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    t,
                    r.get("开头策略", ""),
                    r.get("英语Hook（可修改）", ""),
                    r.get("长视频结构", ""),
                    r.get("该准备什么画面/证据", ""),
                    r.get("收尾金句思路", ""),
                    r.get("行动引导", ""),
                    r.get("必须防范", ""),
                ),
            )

    # 3. 导入全部 264 条数据总汇 + 跨表补齐
    res_file = SEED_DIR / "resource_db" / "数据总汇.json"
    if res_file.exists() and conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0] == 0:
        rows = json.loads(res_file.read_text(encoding="utf-8"))
        url_to_tool_id: dict[str, int] = {}

        for r in rows:
            raw_url = (r.get("网站地址") or "").strip()
            if not raw_url.startswith("http"):
                continue
            norm_url, host = normalize_url(raw_url)
            scope = map_access_scope(r.get("可查对象", ""))
            fee = map_fee_tier(r.get("收费类型", ""), r.get("原始收费说明", ""))
            fee_detail = (r.get("操作路径/访问条件") or "").strip()

            # 同名工具分层覆盖
            if host in LAYERED_FEE_HINTS:
                fee, fee_detail = LAYERED_FEE_HINTS[host]

            tool_id = url_to_tool_id.get(norm_url)
            if not tool_id:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO tools
                       (tool_code, name, url, domain, access_scope, fee_tier, fee_detail, pricing_evidence_url)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        r.get("来源ID", "") or f"T_{len(url_to_tool_id)+1}",
                        (r.get("工具名称") or host).strip(),
                        norm_url,
                        host,
                        scope,
                        fee,
                        fee_detail,
                        (r.get("证据网址") or norm_url).strip(),
                    ),
                )
                row_t = conn.execute("SELECT id, access_scope, fee_tier FROM tools WHERE url = ?", (norm_url,)).fetchone()
                tool_id = row_t["id"]
                url_to_tool_id[norm_url] = tool_id
            else:
                # 合并冲突时：只要存在“公开竞品/部分公开/间接研究”，则不被 own_only 覆盖；收费取最严
                existing = conn.execute("SELECT access_scope, fee_tier FROM tools WHERE id = ?", (tool_id,)).fetchone()
                if existing["access_scope"] == "own_only" and scope != "own_only":
                    conn.execute("UPDATE tools SET access_scope = ? WHERE id = ?", (scope, tool_id))
                if host not in LAYERED_FEE_HINTS and existing["fee_tier"] != "paid" and fee == "paid":
                    conn.execute("UPDATE tools SET fee_tier = 'paid' WHERE id = ?", (tool_id,))

            # 避免同一工具在同平台同类别重复插入（如星图/蒲公英/花火在 S/M 表重复）
            dup = conn.execute(
                """SELECT id FROM tool_capabilities
                   WHERE tool_id = ? AND category = ? AND target_platform = ?""",
                (tool_id, r.get("数据类别", ""), r.get("目标平台", "")),
            ).fetchone()
            if not dup:
                conn.execute(
                    """INSERT INTO tool_capabilities
                       (tool_id, source_record_id, major_group, category, region, target_platform,
                        data_nature, metrics_desc, operation_path, limitation_warning, priority)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        tool_id,
                        r.get("来源ID", ""),
                        r.get("数据大类", ""),
                        r.get("数据类别", ""),
                        r.get("地区", ""),
                        r.get("目标平台", ""),
                        r.get("数据性质", ""),
                        r.get("可查数据/功能", ""),
                        r.get("操作路径/访问条件", ""),
                        r.get("限制及注意事项", ""),
                        r.get("使用优先级", ""),
                    ),
                )

        # 写入跨表补齐的竞品收益映射
        for u, name, cat, region, plat, nature, metrics, path, warn, prio in CROSS_TABLE_SUPPLEMENTS:
            norm_url, host = normalize_url(u)
            row_t = conn.execute("SELECT id FROM tools WHERE url = ?", (norm_url,)).fetchone()
            if not row_t:
                continue
            tid = row_t["id"]
            dup = conn.execute(
                "SELECT id FROM tool_capabilities WHERE tool_id = ? AND category = ? AND target_platform = ?",
                (tid, cat, plat),
            ).fetchone()
            if not dup:
                conn.execute(
                    """INSERT INTO tool_capabilities
                       (tool_id, source_record_id, major_group, category, region, target_platform,
                        data_nature, metrics_desc, operation_path, limitation_warning, priority)
                       VALUES (?, ?, '商业变现', ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (tid, f"SUP_{tid}", cat, region, plat, nature, metrics, path, warn, prio),
                )

    conn.commit()
    stats = {
        "projects": conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
        "keywords": conn.execute("SELECT COUNT(*) FROM keywords").fetchone()[0],
        "tools": conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0],
        "capabilities": conn.execute("SELECT COUNT(*) FROM tool_capabilities").fetchone()[0],
        "templates": conn.execute("SELECT COUNT(*) FROM script_templates").fetchone()[0],
    }
    conn.close()
    backup_database_daily()
    return stats
