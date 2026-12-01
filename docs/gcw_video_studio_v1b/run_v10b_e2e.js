/**
 * GCW-VIDEO-STUDIO-V1.0-B · 统一视频工程接管全量验收脚本
 */
const fs = require('fs');
const path = require('path');
const http = require('http');

const ROOT = path.resolve(__dirname, '..', '..');
const OUT_DIR = path.join(ROOT, 'docs', 'gcw_video_studio_v1b');
fs.mkdirSync(OUT_DIR, { recursive: true });

function apiReq(method, urlPath, body) {
  return new Promise((resolve, reject) => {
    const data = body ? JSON.stringify(body) : null;
    const req = http.request(
      {
        hostname: '127.0.0.1',
        port: 8000,
        path: urlPath,
        method,
        headers: {
          'Content-Type': 'application/json',
          ...(data ? { 'Content-Length': Buffer.byteLength(data) } : {}),
        },
      },
      (res) => {
        let raw = '';
        res.on('data', (c) => (raw += c));
        res.on('end', () => {
          try {
            resolve({ status: res.statusCode, data: JSON.parse(raw || '{}') });
          } catch {
            resolve({ status: res.statusCode, data: raw });
          }
        });
      }
    );
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}

(async () => {
  const report = {
    version: 'v0.3.0-rc (GCW-VIDEO-STUDIO-V1.0-B)',
    tested_at: new Date().toISOString(),
    tests: {},
  };

  let p1Id = null;
  let p2Id = null;
  let dupId = null;

  try {
    // 1 & 2. 新建两个独立视频工程，分别添加不同动效，验证无数据串联
    const p1 = await apiReq('POST', '/api/video/projects', { project_id: 1, title: 'V10B_工程A', topic_id: 25 });
    const p2 = await apiReq('POST', '/api/video/projects', { project_id: 1, title: 'V10B_工程B', topic_id: 20 });
    p1Id = p1.data.id;
    p2Id = p2.data.id;

    const docA = { version: 1, projectName: '工程A', cues: [{ id: 'a1', kind: 'stat-proof', start: 0.5, end: 3.5, params: { value: '11.1x' } }] };
    const docB = { version: 1, projectName: '工程B', cues: [{ id: 'b1', kind: 'quote-lockup', start: 1.0, end: 4.0, params: { quote: '工程B独立金句' } }] };
    await apiReq('PUT', `/api/video/projects/${p1Id}/versions`, { doc: docA, note: 'A-v1' });
    await apiReq('PUT', `/api/video/projects/${p2Id}/versions`, { doc: docB, note: 'B-v1' });

    const getA = await apiReq('GET', `/api/video/projects/${p1Id}`);
    const getB = await apiReq('GET', `/api/video/projects/${p2Id}`);
    const parsedA = JSON.parse(getA.data.project.draft_overlay_json);
    const parsedB = JSON.parse(getB.data.project.draft_overlay_json);
    report.tests.b01_two_independent_projects_no_cross_talk = {
      pass: parsedA.cues[0].kind === 'stat-proof' && parsedB.cues[0].kind === 'quote-lockup' && getA.data.project.topic_id === 25,
      actual: { aKind: parsedA.cues[0].kind, bKind: parsedB.cues[0].kind, aTopicId: getA.data.project.topic_id },
    };

    // 3 & 4. 创建三个工程版本并恢复第一个版本，验证乐观锁防覆盖 409
    await apiReq('PUT', `/api/video/projects/${p1Id}/versions`, { doc: { ...docA, cues: [{ ...docA.cues[0], start: 2.0 }] }, note: 'A-v2' });
    await apiReq('PUT', `/api/video/projects/${p1Id}/versions`, { doc: { ...docA, cues: [{ ...docA.cues[0], start: 3.0 }] }, note: 'A-v3' });
    const listV = await apiReq('GET', `/api/video/projects/${p1Id}`);
    const v1 = listV.data.versions.find((v) => v.version_no === 1);
    await apiReq('POST', `/api/video/projects/${p1Id}/versions/${v1.id}/restore`, {});
    const afterRestore = await apiReq('GET', `/api/video/projects/${p1Id}`);
    const restoredStart = JSON.parse(afterRestore.data.project.draft_overlay_json).cues[0].start;

    // 乐观锁测试：传过期 expected_updated_at 必须返回 409
    const stalePatch = await apiReq('PATCH', `/api/video/projects/${p1Id}`, {
      title: '不应覆盖',
      expected_updated_at: '1999-01-01 00:00:00',
    });
    report.tests.b02_three_versions_restore_and_optimistic_lock = {
      pass: listV.data.versions.length >= 3 && restoredStart === 0.5 && stalePatch.status === 409,
      actual: { versionCount: listV.data.versions.length, restoredStart, stalePatchStatus: stalePatch.status },
    };

    // 5. 重命名、复制、删除确认闭环
    const ren = await apiReq('PATCH', `/api/video/projects/${p1Id}`, { title: 'V10B_工程A_已重命名' });
    const dup = await apiReq('POST', `/api/video/projects/${p1Id}/duplicate`);
    dupId = dup.data?.project?.id || null;
    const delDup = dupId ? await apiReq('DELETE', `/api/video/projects/${dupId}`) : { status: 500 };
    dupId = null;
    report.tests.b03_rename_duplicate_delete = {
      pass: ren.status === 200 && ren.data.project.title === 'V10B_工程A_已重命名' && dup.status === 200 && delDup.status === 200,
    };

    // 6. 预留后续引擎接口边界（B06）
    const contracts = await apiReq('GET', '/api/video/engine-contracts');
    report.tests.b04_reserved_engine_contracts = {
      pass: contracts.status === 200 && (contracts.data.reserved_engines || []).some((e) => e.engine_id === 'chatcut'),
      actual: contracts.data,
    };

    // 7. 原有 GCW 核心功能回归
    const topics = await apiReq('GET', '/api/topic-hub/topics?project_id=1&limit=5');
    const sub = await apiReq('GET', '/api/translation/subtitles/39?target_lang=zh-CN');
    const pf = await apiReq('GET', '/api/research-flow/platforms');
    report.tests.b05_gcw_core_regression = {
      pass: topics.status === 200 && sub.status === 200 && pf.status === 200,
    };

    report.all_pass = Object.values(report.tests).every((t) => t.pass);
  } finally {
    if (p1Id) await apiReq('DELETE', `/api/video/projects/${p1Id}`).catch(() => {});
    if (p2Id) await apiReq('DELETE', `/api/video/projects/${p2Id}`).catch(() => {});
    if (dupId) await apiReq('DELETE', `/api/video/projects/${dupId}`).catch(() => {});
  }

  fs.writeFileSync(path.join(OUT_DIR, 'V1.0-B_TEST_RESULTS.json'), JSON.stringify(report, null, 2), 'utf8');
  console.log('V10B_SUMMARY:', JSON.stringify({ all_pass: report.all_pass, tests: Object.entries(report.tests).map(([k, v]) => [k, v.pass]) }));
  if (!report.all_pass) process.exit(1);
})();
