import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileJson,
  Film,
  History,
  Layers,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Save,
  Sliders,
  Sparkles,
  Square,
  Terminal,
  Upload,
} from 'lucide-react';
import { api } from '../api';

interface Props {
  videoProject: any;
  onRevUpdated: (newRev: number) => void;
  onToast: (msg: string) => void;
}

/**
 * GCW-VIDEO-PRODUCTION-V1.0 · 正式视频制作面板（接入现有 VideoStudio）
 *
 * 原则：
 * - 第一阶段采用真实代理视频预览（低分辨率 MP4）+ 1080p 不可变成片导出，绝不冒充零延迟多轨实时编辑器；
 * - 统一整数帧时间基准（所有镜头时长与轨段均以整数帧为主键，秒数由 frames / fps 派生）；
 * - 预览画幅按可用空间自适应（横屏 16:9 / 竖屏 9:16 均不裁切不溢出），沿用 GCW 字号规范。
 */
export default function VideoProductionPanel({ videoProject, onRevUpdated, onToast }: Props) {
  const vid: number | undefined = videoProject?.id;

  const [loading, setLoading] = useState(false);
  const [plan, setPlan] = useState<any>(null);
  const [jobs, setJobs] = useState<any[]>([]);
  const [versions, setVersions] = useState<any[]>([]);
  const [planDirty, setPlanDirty] = useState(false);
  const [busyAction, setBusyAction] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  // 右侧子页签：动效参数 | 渲染任务与版本 | 渲染日志
  const [rightTab, setRightTab] = useState<'motions' | 'history' | 'log'>('motions');
  const [activeJobUid, setActiveJobUid] = useState<string>('');
  const [playingJobUid, setPlayingJobUid] = useState<string>('');
  const [logText, setLogText] = useState<string>('');
  const [logJobUid, setLogJobUid] = useState<string>('');
  const [motionRenderInfo, setMotionRenderInfo] = useState<Record<string, any>>({});

  const jsonFileInputRef = useRef<HTMLInputElement>(null);
  const replaceInputRef = useRef<HTMLInputElement>(null);
  const replaceTargetShotRef = useRef<string>('');

  const loadState = async (targetVid?: number) => {
    const id = targetVid ?? vid;
    if (!id) {
      setPlan(null);
      setJobs([]);
      setVersions([]);
      return;
    }
    setLoading(true);
    setErrorMsg('');
    try {
      const data = await api.videoProdGetPlan(id);
      setPlan(data.plan || null);
      setJobs(data.jobs || []);
      setVersions(data.versions || []);
      setPlanDirty(false);
      if (Number.isInteger(data.project?.rev)) {
        onRevUpdated(data.project.rev);
      }
      // 默认选中最新已完成的可播放任务（优先代理或正式成片）
      const doneJob = (data.jobs || []).find((j: any) => j.state === 'done' && j.output_mov_path);
      if (doneJob) {
        setPlayingJobUid((prev) => prev || doneJob.job_uid);
      } else {
        setPlayingJobUid('');
      }
      const running = (data.jobs || []).find((j: any) => j.state === 'queued' || j.state === 'running');
      setActiveJobUid(running ? running.job_uid : '');
    } catch (e: any) {
      setErrorMsg(e?.message || '读取制作方案失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setPlayingJobUid('');
    setActiveJobUid('');
    setLogText('');
    setMotionRenderInfo({});
    void loadState(vid);
  }, [vid]);

  // 轮询运行中渲染任务
  useEffect(() => {
    if (!activeJobUid) return;
    let disposed = false;
    const timer = setInterval(async () => {
      try {
        const res = await api.videoProdGetJob(activeJobUid);
        if (disposed) return;
        const job = res.job;
        setJobs((prev) => {
          const idx = prev.findIndex((item) => item.job_uid === job.job_uid);
          if (idx >= 0) {
            const copy = [...prev];
            copy[idx] = job;
            return copy;
          }
          return [job, ...prev];
        });
        if (job.state === 'done' || job.state === 'failed' || job.state === 'cancelled') {
          setActiveJobUid('');
          if (job.state === 'done') {
            setPlayingJobUid(job.job_uid);
            onToast(`渲染完成：${job.mode === 'production_proxy' ? '代理预览' : '1080p 正式成片'}`);
          } else if (job.state === 'failed') {
            onToast(`渲染失败：${job.error_message || '请查看渲染日志'}`);
          } else {
            onToast('渲染任务已取消并清理临时文件');
          }
          void loadState(vid);
        }
      } catch {
        /* 保持下轮重试 */
      }
    }, 900);
    return () => {
      disposed = true;
      clearInterval(timer);
    };
  }, [activeJobUid, vid]);

  // 计算整数帧时间轴布局（前端展示与后端完全一致的整数帧逻辑）
  const timelineStats = useMemo(() => {
    const fps: number = Number(plan?.timeline?.fps || 30);
    const shots: any[] = plan?.timeline?.shots || [];
    let cursor = 0;
    const rows = shots.map((s: any, idx: number) => {
      const df = Math.max(1, Math.round(Number(s.duration_frames || 30)));
      const start = cursor;
      const end = cursor + df;
      cursor = end;
      return { ...s, index: idx, start_frame: start, end_frame: end, duration_frames: df };
    });
    return {
      fps,
      rows,
      totalFrames: cursor,
      totalSec: Number((cursor / fps).toFixed(2)),
    };
  }, [plan]);

  const assetMap = useMemo(() => {
    const map: Record<string, any> = {};
    for (const a of plan?.asset_manifest?.assets || []) {
      map[a.asset_id] = a;
    }
    return map;
  }, [plan]);

  const activeJobObj = useMemo(
    () => jobs.find((j) => j.job_uid === activeJobUid) || null,
    [jobs, activeJobUid],
  );

  const playingJobObj = useMemo(
    () => jobs.find((j) => j.job_uid === playingJobUid) || null,
    [jobs, playingJobUid],
  );

  const handleImportPoc03 = async () => {
    if (!vid) return;
    setBusyAction('import_poc03');
    setErrorMsg('');
    try {
      const res = await api.videoProdImportPoc03(vid, videoProject.rev);
      onRevUpdated(res.rev);
      setPlan(res.plan);
      setPlanDirty(false);
      onToast(`已导入 POC-03 完整真实方案（版本 v${res.version_no}）`);
      await loadState(vid);
    } catch (e: any) {
      setErrorMsg(e?.message || '导入 POC-03 方案失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleImportJsonFile = async (file: File) => {
    if (!vid) return;
    setBusyAction('import_json');
    setErrorMsg('');
    try {
      const raw = JSON.parse(await file.text());
      const res = await api.videoProdImportPlan(vid, raw, videoProject.rev);
      onRevUpdated(res.rev);
      setPlan(res.plan);
      setPlanDirty(false);
      onToast(`已导入制作方案「${res.plan?.title || file.name}」`);
      await loadState(vid);
    } catch (e: any) {
      setErrorMsg(e?.message || '导入制作方案 JSON 失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleSavePlan = async (note = '人工编辑保存制作方案'): Promise<boolean> => {
    if (!vid || !plan) return false;
    setBusyAction('save');
    setErrorMsg('');
    try {
      const res = await api.videoProdSavePlan(vid, plan, videoProject.rev, note);
      onRevUpdated(res.rev);
      setPlan(res.plan);
      setPlanDirty(false);
      onToast(`方案已保存（r${res.rev} · v${res.version_no}）`);
      const refreshed = await api.videoProdGetPlan(vid);
      setVersions(refreshed.versions || []);
      return true;
    } catch (e: any) {
      setErrorMsg(e?.message || '保存制作方案失败');
      return false;
    } finally {
      setBusyAction('');
    }
  };

  const updateShot = (shotId: string, patch: Record<string, any>) => {
    setPlan((prev: any) => {
      if (!prev) return prev;
      return {
        ...prev,
        timeline: {
          ...prev.timeline,
          shots: (prev.timeline.shots || []).map((s: any) => (s.shot_id === shotId ? { ...s, ...patch } : s)),
        },
      };
    });
    setPlanDirty(true);
  };

  const updateMotionParam = (motionId: string, key: string, value: any) => {
    setPlan((prev: any) => {
      if (!prev) return prev;
      return {
        ...prev,
        timeline: {
          ...prev.timeline,
          motions: (prev.timeline.motions || []).map((m: any) =>
            m.motion_id === motionId ? { ...m, params: { ...(m.params || {}), [key]: value } } : m,
          ),
        },
      };
    });
    setPlanDirty(true);
  };

  const updateMotionField = (motionId: string, patch: Record<string, any>) => {
    setPlan((prev: any) => {
      if (!prev) return prev;
      return {
        ...prev,
        timeline: {
          ...prev.timeline,
          motions: (prev.timeline.motions || []).map((m: any) =>
            m.motion_id === motionId ? { ...m, ...patch } : m,
          ),
        },
      };
    });
    setPlanDirty(true);
  };

  const handleReplaceAssetUpload = async (file: File) => {
    const targetShotId = replaceTargetShotRef.current;
    if (!vid || !plan || !targetShotId) return;
    setBusyAction(`replace_${targetShotId}`);
    setErrorMsg('');
    try {
      const isVideo = file.type.startsWith('video/') || /\.(mp4|mov|webm|mkv)$/i.test(file.name);
      const uploaded = await api.videoProdUploadAsset(vid, file, isVideo ? 'video' : 'image', `替换镜头 ${targetShotId}`);
      const newAsset = uploaded.asset;
      setPlan((prev: any) => {
        if (!prev) return prev;
        const assets = [...(prev.asset_manifest?.assets || []), newAsset];
        const shots = (prev.timeline?.shots || []).map((s: any) =>
          s.shot_id === targetShotId
            ? { ...s, asset_id: newAsset.asset_id, motion_mode: isVideo ? 'auto' : s.motion_mode }
            : s,
        );
        return {
          ...prev,
          asset_manifest: { ...prev.asset_manifest, assets },
          timeline: { ...prev.timeline, shots },
        };
      });
      setPlanDirty(true);
      onToast(`已将镜头 ${targetShotId} 素材替换为「${newAsset.name}」，请点击保存生效`);
    } catch (e: any) {
      setErrorMsg(e?.message || '替换素材上传失败');
    } finally {
      setBusyAction('');
      replaceTargetShotRef.current = '';
    }
  };

  const handleRenderSingleMotion = async (motion: any) => {
    if (!vid) return;
    setBusyAction(`motion_${motion.motion_id}`);
    setErrorMsg('');
    try {
      if (planDirty) {
        const savedOk = await handleSavePlan(`保存动效参数：${motion.name}`);
        if (!savedOk) return;
      }
      const res = await api.videoProdRenderMotion(vid, {
        motion_id: motion.motion_id,
        params: motion.params,
        formats: motion.formats || ['mov'],
        use_cache: true,
      });
      setMotionRenderInfo((prev) => ({ ...prev, [motion.motion_id]: res.result }));
      onToast(
        res.result?.cache_hit
          ? `动效命中缓存（${String(res.result.cache_key).slice(0, 10)}）`
          : `原创动效重渲染完成（耗时 ${res.result?.elapsed_sec ?? '—'}s）`,
      );
    } catch (e: any) {
      setErrorMsg(e?.message || '独立渲染原创动效失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleStartRender = async (mode: 'proxy' | 'final') => {
    if (!vid || !plan) return;
    setBusyAction(`render_${mode}`);
    setErrorMsg('');
    try {
      if (planDirty) {
        const savedOk = await handleSavePlan(`渲染前自动保存 (${mode})`);
        if (!savedOk) return;
      }
      const res = await api.videoProdStartRender(vid, {
        mode,
        aspect_ratio: plan.timeline?.aspect_ratio || '16:9',
      });
      const job = res.job;
      setJobs((prev) => [job, ...prev]);
      setActiveJobUid(job.job_uid);
      onToast(mode === 'proxy' ? '已启动真实代理预览渲染...' : '已启动 1080p 正式成片导出...');
    } catch (e: any) {
      setErrorMsg(e?.message || '发起渲染失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleCancelJob = async (jobUid: string) => {
    try {
      const res = await api.videoProdCancelJob(jobUid);
      setJobs((prev) => prev.map((j) => (j.job_uid === jobUid ? res.job : j)));
      setActiveJobUid('');
      onToast('已取消渲染任务并清理临时文件');
    } catch (e: any) {
      setErrorMsg(e?.message || '取消任务失败');
    }
  };

  const handleRetryJob = async (jobUid: string) => {
    try {
      const res = await api.videoProdRetryJob(jobUid);
      setJobs((prev) => [res.job, ...prev]);
      setActiveJobUid(res.job.job_uid);
      onToast('已创建重试渲染任务');
    } catch (e: any) {
      setErrorMsg(e?.message || '重试任务失败');
    }
  };

  const handleOpenLog = async (jobUid: string) => {
    setLogJobUid(jobUid);
    setRightTab('log');
    setLogText('正在读取渲染日志...');
    try {
      const text = await api.videoProdGetJobLog(jobUid);
      setLogText(text || '（日志为空）');
    } catch (e: any) {
      setLogText(`读取失败：${e?.message || e}`);
    }
  };

  if (!vid) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center gap-3 text-slate-400 p-8">
        <Film className="w-10 h-10 text-slate-600" />
        <div className="text-sm text-slate-300">请先在顶部选择或新建一个视频工程</div>
        <div className="gcw-text-meta text-slate-500">支持导入 POC-03 完整真实方案或任意符合契约的制作方案 JSON</div>
      </div>
    );
  }

  return (
    <div className="flex-1 flex flex-col min-h-0 overflow-hidden bg-[#0b1120] text-slate-100">
      {/* 隐藏文件选择器 */}
      <input
        ref={jsonFileInputRef}
        type="file"
        accept=".json,application/json"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void handleImportJsonFile(f);
          e.target.value = '';
        }}
      />
      <input
        ref={replaceInputRef}
        type="file"
        accept="image/*,video/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void handleReplaceAssetUpload(f);
          e.target.value = '';
        }}
      />

      {/* 顶部真实操作工具条 */}
      <div className="shrink-0 px-3.5 py-2 border-b border-slate-800 bg-[#0f172a] flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <button
            onClick={handleImportPoc03}
            disabled={Boolean(busyAction)}
            data-testid="btn-import-poc03"
            className="px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium flex items-center gap-1.5 disabled:opacity-50"
          >
            {busyAction === 'import_poc03' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            导入 POC-03 真实方案
          </button>
          <button
            onClick={() => jsonFileInputRef.current?.click()}
            disabled={Boolean(busyAction)}
            className="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs flex items-center gap-1.5 disabled:opacity-50"
          >
            <FileJson className="w-3.5 h-3.5 text-cyan-400" />
            导入方案 JSON
          </button>
          {plan && (
            <>
              <select
                value={plan.timeline?.aspect_ratio || '16:9'}
                onChange={(e) => {
                  setPlan((prev: any) => ({
                    ...prev,
                    timeline: { ...prev.timeline, aspect_ratio: e.target.value },
                  }));
                  setPlanDirty(true);
                }}
                aria-label="输出画幅"
                className="bg-slate-950 border border-slate-700 rounded-lg px-2 py-1 text-xs text-slate-200"
              >
                <option value="16:9">16:9 横屏 (1920×1080)</option>
                <option value="9:16">9:16 竖屏 (1080×1920)</option>
                <option value="4:3">4:3 标准 (1440×1080)</option>
              </select>
              <span className="gcw-text-tag text-slate-400 font-mono-num">
                {timelineStats.rows.length} 镜头 · {timelineStats.totalFrames} 帧 ({timelineStats.totalSec}s @ {timelineStats.fps}fps)
              </span>
              {planDirty && (
                <span className="px-2 py-0.5 rounded bg-amber-500/20 border border-amber-500/40 text-amber-200 gcw-text-tag">
                  有未保存修改
                </span>
              )}
            </>
          )}
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button
            onClick={() => void handleSavePlan()}
            disabled={!plan || Boolean(busyAction)}
            data-testid="btn-save-plan"
            className="px-2.5 py-1.5 rounded-lg bg-emerald-700 hover:bg-emerald-600 text-white text-xs font-medium flex items-center gap-1.5 disabled:opacity-40"
          >
            {busyAction === 'save' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
            保存工程
          </button>
          <button
            onClick={() => void handleStartRender('proxy')}
            disabled={!plan || Boolean(activeJobUid) || Boolean(busyAction)}
            data-testid="btn-render-proxy"
            className="px-2.5 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-medium flex items-center gap-1.5 disabled:opacity-40"
          >
            <Play className="w-3.5 h-3.5" />
            生成代理预览
          </button>
          <button
            onClick={() => void handleStartRender('final')}
            disabled={!plan || Boolean(activeJobUid) || Boolean(busyAction)}
            data-testid="btn-render-final"
            className="px-2.5 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-xs font-medium flex items-center gap-1.5 disabled:opacity-40"
          >
            <Download className="w-3.5 h-3.5" />
            导出 1080p 成片
          </button>
          <button
            onClick={() => void loadState(vid)}
            title="刷新工程数据"
            className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="shrink-0 px-3.5 py-1.5 bg-rose-950/70 border-b border-rose-500/40 text-rose-200 text-xs flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span className="flex-1">{errorMsg}</span>
          <button onClick={() => setErrorMsg('')} className="text-rose-300 hover:text-white gcw-text-tag">
            关闭
          </button>
        </div>
      )}

      {/* 运行中任务实时进度条 + 取消按钮 */}
      {activeJobObj && (
        <div className="shrink-0 px-3.5 py-2 bg-cyan-950/50 border-b border-cyan-500/30 flex items-center gap-3 text-xs">
          <Loader2 className="w-4 h-4 text-cyan-400 animate-spin shrink-0" />
          <div className="flex-1 min-w-0">
            <div className="flex items-center justify-between gap-2 mb-1">
              <span className="text-cyan-100 font-medium truncate">
                {activeJobObj.mode === 'production_proxy' ? '正在渲染代理预览' : '正在导出 1080p 正式成片'} · {activeJobObj.progress_message || activeJobObj.state}
              </span>
              <span className="font-mono-num text-cyan-300">{activeJobObj.progress ?? 0}%</span>
            </div>
            <div className="h-1.5 bg-slate-800 rounded-full overflow-hidden">
              <div
                className="h-full bg-cyan-400 transition-all duration-300"
                style={{ width: `${Math.max(4, activeJobObj.progress || 0)}%` }}
              />
            </div>
          </div>
          <button
            onClick={() => void handleCancelJob(activeJobObj.job_uid)}
            className="px-2.5 py-1 rounded bg-rose-600/80 hover:bg-rose-600 text-white gcw-text-tag flex items-center gap-1 shrink-0"
          >
            <Square className="w-3 h-3" /> 取消任务
          </button>
        </div>
      )}

      {/* 主工作区：无方案时引导导入，有方案时三栏真实工作布局 */}
      {!plan ? (
        <div className="flex-1 flex flex-col items-center justify-center p-8 text-center gap-4">
          <div className="w-14 h-14 rounded-2xl bg-slate-900 border border-slate-700 flex items-center justify-center">
            <Film className="w-7 h-7 text-cyan-400" />
          </div>
          <div className="space-y-1 max-w-md">
            <div className="text-sm font-semibold text-slate-200">当前工程尚未导入视频制作方案</div>
            <div className="gcw-text-meta text-slate-400">
              点击上方「导入 POC-03 真实方案」可直接导入 5 镜头实拍素材、Overlay 章节条、原创流线动效与配音字幕，或上传任意符合契约的方案 JSON。
            </div>
          </div>
          <button
            onClick={handleImportPoc03}
            disabled={Boolean(busyAction)}
            className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium flex items-center gap-2"
          >
            <Sparkles className="w-4 h-4" /> 一键导入 POC-03 完整真实制作方案
          </button>
        </div>
      ) : (
        <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 min-h-0 overflow-hidden">
          {/* 左栏（4列）：实际分镜、媒体缩略图、时长与素材替换 */}
          <div className="lg:col-span-4 border-r border-slate-800 flex flex-col min-h-0 overflow-hidden">
            <div className="px-3 py-2 border-b border-slate-800 bg-slate-950/60 flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-200 flex items-center gap-1.5">
                <Layers className="w-3.5 h-3.5 text-cyan-400" /> 分镜与媒体素材 ({timelineStats.rows.length})
              </span>
              <span className="gcw-text-meta text-slate-400">整数帧时间轴</span>
            </div>
            <div className="flex-1 overflow-y-auto p-2.5 space-y-2.5">
              {timelineStats.rows.map((shot: any) => {
                const asset = assetMap[shot.asset_id];
                const durSec = Number((shot.duration_frames / timelineStats.fps).toFixed(2));
                return (
                  <div
                    key={shot.shot_id}
                    data-testid={`shot-card-${shot.shot_id}`}
                    className="p-2.5 rounded-xl bg-slate-900/90 border border-slate-800 space-y-2"
                  >
                    <div className="flex gap-2.5 items-start">
                      <div className="w-24 h-14 rounded-lg overflow-hidden bg-slate-950 border border-slate-700 shrink-0 flex items-center justify-center">
                        {asset ? (
                          <img
                            src={api.videoProdAssetThumbUrl(vid, asset.asset_id)}
                            alt={asset.name}
                            className="w-full h-full object-cover"
                            onError={(e) => {
                              (e.currentTarget as HTMLImageElement).style.display = 'none';
                            }}
                          />
                        ) : (
                          <Film className="w-5 h-5 text-slate-600" />
                        )}
                      </div>
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center justify-between gap-1">
                          <span className="text-xs font-semibold text-slate-100 truncate">
                            #{shot.index + 1} {shot.title}
                          </span>
                          <span className="gcw-text-meta text-cyan-300 font-mono-num shrink-0">
                            {shot.start_frame}–{shot.end_frame}f
                          </span>
                        </div>
                        <div className="gcw-text-meta text-slate-400 truncate mt-0.5">
                          {asset ? `${asset.kind} · ${asset.name}` : shot.asset_id}
                        </div>
                        <div className="mt-1.5 flex items-center gap-1.5">
                          <button
                            onClick={() => {
                              replaceTargetShotRef.current = shot.shot_id;
                              replaceInputRef.current?.click();
                            }}
                            disabled={Boolean(busyAction)}
                            className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 gcw-text-tag flex items-center gap-1"
                          >
                            <Upload className="w-3 h-3 text-cyan-400" /> 替换素材
                          </button>
                        </div>
                      </div>
                    </div>

                    <div className="grid grid-cols-3 gap-1.5 pt-1 border-t border-slate-800/80">
                      <label className="block">
                        <span className="gcw-text-meta text-slate-400 block">时长(秒)</span>
                        <input
                          type="number"
                          step="0.5"
                          min="1"
                          max="120"
                          value={durSec}
                          onChange={(e) => {
                            const sec = Math.max(1, Number(e.target.value) || 1);
                            updateShot(shot.shot_id, { duration_frames: Math.round(sec * timelineStats.fps) });
                          }}
                          className="w-full mt-0.5 bg-slate-950 border border-slate-700 rounded px-1.5 py-1 text-xs font-mono-num text-slate-100"
                        />
                      </label>
                      <label className="block">
                        <span className="gcw-text-meta text-slate-400 block">运镜模式</span>
                        <select
                          value={shot.motion_mode || 'auto'}
                          onChange={(e) => updateShot(shot.shot_id, { motion_mode: e.target.value })}
                          className="w-full mt-0.5 bg-slate-950 border border-slate-700 rounded px-1 py-1 text-xs text-slate-100"
                        >
                          <option value="auto">默认适配</option>
                          <option value="ken_burns_in">缓慢推近</option>
                          <option value="ken_burns_out">缓慢拉远</option>
                          <option value="blur_bg">虚化暗底</option>
                          <option value="static">静止画面</option>
                        </select>
                      </label>
                      <label className="block">
                        <span className="gcw-text-meta text-slate-400 block">切出转场</span>
                        <select
                          value={shot.transition_out || 'fade'}
                          onChange={(e) => updateShot(shot.shot_id, { transition_out: e.target.value })}
                          className="w-full mt-0.5 bg-slate-950 border border-slate-700 rounded px-1 py-1 text-xs text-slate-100"
                        >
                          <option value="fade">淡入淡出</option>
                          <option value="wipeleft">向左擦除</option>
                          <option value="smoothleft">平滑左切</option>
                          <option value="dissolve">溶解过渡</option>
                          <option value="none">硬切</option>
                        </select>
                      </label>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* 中栏（5列）：自适应画幅真实代理/成片预览 + 真实轨道数据摘要 */}
          <div className="lg:col-span-5 border-r border-slate-800 flex flex-col min-h-0 overflow-hidden">
            <div className="px-3 py-2 border-b border-slate-800 bg-slate-950/60 flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-slate-200 truncate">
                真实视频预览 {playingJobObj ? `· ${playingJobObj.mode === 'production_proxy' ? '低清代理' : '1080p 成片'}` : ''}
              </span>
              <span className="gcw-text-meta text-slate-400 shrink-0">
                代理预览模式（非零延迟实时合成）
              </span>
            </div>

            {/* 自适应画幅视频容器：无论 16:9 或 9:16 均在可用空间内完整呈现不溢出 */}
            <div className="flex-1 min-h-[220px] bg-black flex items-center justify-center p-3 overflow-hidden relative">
              {playingJobObj && playingJobObj.state === 'done' ? (
                <video
                  key={playingJobObj.job_uid}
                  src={api.videoProdJobVideoUrl(playingJobObj.job_uid)}
                  controls
                  playsInline
                  data-testid="prod-preview-video"
                  className="max-w-full max-h-full w-auto h-auto object-contain rounded-lg border border-slate-800 shadow-2xl"
                />
              ) : (
                <div className="text-center space-y-2 text-slate-400 max-w-sm">
                  <Play className="w-10 h-10 text-slate-600 mx-auto" />
                  <div className="text-xs text-slate-300">尚未生成可播放的代理预览或成片</div>
                  <div className="gcw-text-meta text-slate-500">
                    点击顶部「生成代理预览」即可通过 FFmpeg 渲染真实低分辨率预览视频并在此播放。
                  </div>
                </div>
              )}
            </div>

            {/* 底部轨道数据只读视图（真实反映当前方案多轨结构） */}
            <div className="shrink-0 border-t border-slate-800 bg-slate-950/80 p-3 space-y-2 max-h-48 overflow-y-auto">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-slate-200">轨道数据摘要（真实工程结构）</span>
                <span className="gcw-text-meta text-slate-400 font-mono-num">
                  总计 {timelineStats.totalFrames} 帧 / {timelineStats.totalSec}s
                </span>
              </div>
              <div className="space-y-1.5 gcw-text-tag">
                <div className="flex items-center gap-2">
                  <span className="w-16 text-slate-400 shrink-0">V1 分镜</span>
                  <div className="flex-1 flex gap-0.5 h-5">
                    {timelineStats.rows.map((s: any) => (
                      <div
                        key={s.shot_id}
                        style={{ flex: Math.max(1, s.duration_frames) }}
                        title={`${s.title} (${s.start_frame}–${s.end_frame}f)`}
                        className="bg-cyan-600/35 border border-cyan-500/40 rounded px-1 truncate text-cyan-100 flex items-center"
                      >
                        {s.index + 1}
                      </div>
                    ))}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <span className="w-16 text-slate-400 shrink-0">V2 动效</span>
                  <div className="flex-1 flex flex-wrap gap-1">
                    {(plan.timeline?.motions || []).map((m: any) => (
                      <span
                        key={m.motion_id}
                        className="px-1.5 py-0.5 rounded bg-indigo-600/30 border border-indigo-500/40 text-indigo-100 font-mono-num"
                      >
                        {m.name} [{m.start_frame}–{m.start_frame + m.duration_frames}f]
                      </span>
                    ))}
                    {(plan.timeline?.motions || []).length === 0 && <span className="text-slate-500">无动效层</span>}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <span className="w-16 text-slate-400 shrink-0">A1 音频</span>
                  <div className="flex-1 text-slate-300 truncate">
                    {(plan.timeline?.audio_clips || []).length} 条音轨（旁白/BGM/音效）· {(plan.timeline?.subtitle_cues || []).length} 条字幕
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* 右栏（3列）：动效参数编辑 / 渲染任务与历史版本 / 渲染日志 */}
          <div className="lg:col-span-3 flex flex-col min-h-0 overflow-hidden">
            <div className="px-2 py-1.5 border-b border-slate-800 bg-slate-950/60 flex items-center gap-1">
              <button
                onClick={() => setRightTab('motions')}
                className={`flex-1 py-1 rounded-md text-xs font-medium flex items-center justify-center gap-1 ${
                  rightTab === 'motions' ? 'bg-slate-800 text-cyan-300' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Sliders className="w-3.5 h-3.5" /> 动效参数
              </button>
              <button
                onClick={() => setRightTab('history')}
                className={`flex-1 py-1 rounded-md text-xs font-medium flex items-center justify-center gap-1 ${
                  rightTab === 'history' ? 'bg-slate-800 text-cyan-300' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <History className="w-3.5 h-3.5" /> 版本({jobs.length})
              </button>
              <button
                onClick={() => setRightTab('log')}
                className={`flex-1 py-1 rounded-md text-xs font-medium flex items-center justify-center gap-1 ${
                  rightTab === 'log' ? 'bg-slate-800 text-cyan-300' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Terminal className="w-3.5 h-3.5" /> 日志
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-2.5 space-y-3">
              {rightTab === 'motions' && (
                <>
                  {(plan.timeline?.motions || []).map((m: any) => {
                    const info = motionRenderInfo[m.motion_id];
                    return (
                      <div key={m.motion_id} className="p-2.5 rounded-xl bg-slate-900 border border-slate-800 space-y-2">
                        <div className="flex items-center justify-between gap-2">
                          <div className="min-w-0">
                            <div className="text-xs font-semibold text-slate-100 truncate">{m.name}</div>
                            <div className="gcw-text-meta text-slate-400 font-mono-num">
                              {m.engine} · {m.start_frame}–{m.start_frame + m.duration_frames}f
                            </div>
                          </div>
                          <input
                            type="checkbox"
                            checked={m.enabled !== false}
                            onChange={(e) => updateMotionField(m.motion_id, { enabled: e.target.checked })}
                            title="启用/停用此动效"
                          />
                        </div>

                        {m.engine === 'custom_html' && Array.isArray(m.params_schema) && m.params_schema.length > 0 && (
                          <div className="space-y-1.5 pt-1 border-t border-slate-800">
                            {m.params_schema.map((sc: any) => {
                              const curVal = m.params?.[sc.key] ?? sc.default ?? '';
                              return (
                                <label key={sc.key} className="block">
                                  <span className="gcw-text-meta text-slate-400 block">{sc.label || sc.key}</span>
                                  {sc.type === 'color' ? (
                                    <div className="flex items-center gap-1.5 mt-0.5">
                                      <input
                                        type="color"
                                        value={String(curVal).startsWith('#') ? curVal : '#22d3ee'}
                                        onChange={(e) => updateMotionParam(m.motion_id, sc.key, e.target.value)}
                                        className="w-7 h-7 rounded bg-transparent border border-slate-700 cursor-pointer"
                                      />
                                      <input
                                        type="text"
                                        value={curVal}
                                        onChange={(e) => updateMotionParam(m.motion_id, sc.key, e.target.value)}
                                        className="flex-1 bg-slate-950 border border-slate-700 rounded px-2 py-1 text-xs font-mono-num text-slate-100"
                                      />
                                    </div>
                                  ) : sc.type === 'select' ? (
                                    <select
                                      value={curVal}
                                      onChange={(e) => updateMotionParam(m.motion_id, sc.key, e.target.value)}
                                      className="w-full mt-0.5 bg-slate-950 border border-slate-700 rounded px-2 py-1 text-xs text-slate-100"
                                    >
                                      {(sc.options || []).map((opt: string) => (
                                        <option key={opt} value={opt}>{opt}</option>
                                      ))}
                                    </select>
                                  ) : sc.type === 'number' ? (
                                    <input
                                      type="number"
                                      value={curVal}
                                      onChange={(e) => updateMotionParam(m.motion_id, sc.key, Number(e.target.value))}
                                      className="w-full mt-0.5 bg-slate-950 border border-slate-700 rounded px-2 py-1 text-xs font-mono-num text-slate-100"
                                    />
                                  ) : (
                                    <input
                                      type="text"
                                      value={curVal}
                                      onChange={(e) => updateMotionParam(m.motion_id, sc.key, e.target.value)}
                                      className="w-full mt-0.5 bg-slate-950 border border-slate-700 rounded px-2 py-1 text-xs text-slate-100"
                                    />
                                  )}
                                </label>
                              );
                            })}
                            <button
                              onClick={() => void handleRenderSingleMotion(m)}
                              disabled={Boolean(busyAction)}
                              className="w-full mt-1 py-1.5 rounded-lg bg-cyan-600/25 hover:bg-cyan-600/40 border border-cyan-500/40 text-cyan-100 text-xs font-medium flex items-center justify-center gap-1.5"
                            >
                              {busyAction === `motion_${m.motion_id}` ? (
                                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                              ) : (
                                <Sparkles className="w-3.5 h-3.5" />
                              )}
                              校验并独立渲染此原创动效
                            </button>
                            {info && (
                              <div className="gcw-text-meta text-emerald-300 bg-emerald-950/40 border border-emerald-500/30 rounded p-1.5 font-mono-num">
                                {info.cache_hit ? '缓存命中' : `新渲染 ${info.elapsed_sec}s`} · key:{String(info.cache_key).slice(0, 10)}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                  {(plan.timeline?.motions || []).length === 0 && (
                    <div className="text-center text-slate-500 text-xs py-8">当前制作方案未配置动效层</div>
                  )}
                </>
              )}

              {rightTab === 'history' && (
                <div className="space-y-2.5">
                  <div className="gcw-text-meta text-slate-400">不可变成片历史（每次渲染均独立保存，不覆盖旧版本）</div>
                  {jobs.map((j) => {
                    const ff = j.ffprobe || {};
                    const isPlaying = playingJobUid === j.job_uid;
                    return (
                      <div
                        key={j.job_uid}
                        className={`p-2.5 rounded-xl border space-y-1.5 ${
                          isPlaying ? 'bg-cyan-950/40 border-cyan-500/50' : 'bg-slate-900 border-slate-800'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1">
                          <span className="text-xs font-semibold text-slate-100">
                            {j.mode === 'production_proxy' ? '代理预览' : '1080p 成片'} {ff.version_no ? `v${ff.version_no}` : ''}
                          </span>
                          <span
                            className={`px-1.5 py-0.5 rounded gcw-text-meta ${
                              j.state === 'done'
                                ? 'bg-emerald-500/20 text-emerald-300'
                                : j.state === 'failed'
                                ? 'bg-rose-500/20 text-rose-300'
                                : j.state === 'cancelled'
                                ? 'bg-slate-700 text-slate-300'
                                : 'bg-cyan-500/20 text-cyan-200'
                            }`}
                          >
                            {j.state}
                          </span>
                        </div>
                        <div className="gcw-text-meta text-slate-400 font-mono-num">
                          {ff.width ? `${ff.width}×${ff.height} · ${Number(ff.duration_sec || 0).toFixed(2)}s · ${(Number(ff.size_bytes || 0) / 1024 / 1024).toFixed(2)}MB` : (j.progress_message || j.job_uid)}
                        </div>
                        <div className="flex items-center gap-1.5 flex-wrap pt-1">
                          {j.state === 'done' && j.output_mov_path && (
                            <button
                              onClick={() => setPlayingJobUid(j.job_uid)}
                              className="px-2 py-0.5 rounded bg-cyan-600/30 hover:bg-cyan-600 text-cyan-100 gcw-text-tag flex items-center gap-1"
                            >
                              <Play className="w-3 h-3" /> {isPlaying ? '播放中' : '播放'}
                            </button>
                          )}
                          <button
                            onClick={() => void handleOpenLog(j.job_uid)}
                            className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 gcw-text-tag"
                          >
                            日志
                          </button>
                          {(j.state === 'failed' || j.state === 'cancelled') && (
                            <button
                              onClick={() => void handleRetryJob(j.job_uid)}
                              className="px-2 py-0.5 rounded bg-amber-600/30 hover:bg-amber-600 text-amber-100 gcw-text-tag flex items-center gap-1"
                            >
                              <RotateCcw className="w-3 h-3" /> 重试
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                  {jobs.length === 0 && <div className="text-center text-slate-500 text-xs py-6">暂无渲染记录</div>}

                  {versions.length > 0 && (
                    <div className="pt-2 border-t border-slate-800 space-y-1.5">
                      <div className="gcw-text-meta text-slate-400 flex items-center gap-1">
                        <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" /> 工程方案快照 ({versions.length})
                      </div>
                      {versions.slice(0, 10).map((v) => (
                        <div key={v.id} className="p-2 rounded bg-slate-950 border border-slate-800 gcw-text-meta">
                          <div className="text-slate-200 font-mono-num">v{v.version_no} · {v.source_type}</div>
                          <div className="text-slate-400 truncate">{v.note} ({v.checksum})</div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {rightTab === 'log' && (
                <div className="space-y-2">
                  <div className="gcw-text-meta text-slate-400 font-mono-num">
                    任务：{logJobUid || '请在「版本」页签点击某条任务的日志'}
                  </div>
                  <pre className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 text-slate-300 gcw-text-meta font-mono-num whitespace-pre-wrap break-all max-h-[520px] overflow-y-auto">
                    {logText || '暂无日志内容'}
                  </pre>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
