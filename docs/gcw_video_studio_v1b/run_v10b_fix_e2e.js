/**
 * GCW-VIDEO-STUDIO-V1.0-B-FIX · FIX-B05 全量验收脚本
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
    version: 'v0.3.1-rc (GCW-VIDEO-STUDIO-V1.0-B-FIX)',
    tested_at: new Date().toISOString(),
    tests: {},
  };

  let p1Id = null;
  let p2Id = null;
  let dupId = null;

  try {
    const p1 = await apiReq('POST', '/api/video/projects', { project_id: 1, title: 'FIX_B05_工程A', topic_id: 25 });
    const p2 = await apiReq('POST', '/api/video/projects', { project_id: 1, title: 'FIX_B05_工程B', topic_id: 20 });
    p1Id = p1.data.id;
    p2Id = p2.data.id;

    // 1. 并发保存测试：两个请求持有同一旧修订号 expected_rev=1，必须一个成功(200)、另一个冲突(409)
    const [c1, c2] = await Promise.all([
      apiReq('PATCH', `/api/video/projects/${p1Id}`, { title: '并发胜出者', expected_rev: 1 }),
      apiReq('PATCH', `/api/video/projects/${p1Id}`, { title: '并发冲突者', expected_rev: 1 }),
    ]);
    const statuses = [c1.status, c2.status].sort();
    report.tests.fix_b03_concurrent_save_one_wins_one_409 = {
      pass: statuses[0] === 200 && statuses[1] === 409,
      actual: { statuses },
    };

    // 2. 独立工程数据隔离与多版本恢复
    const docA = { version: 1, projectName: '工程A', cards: [{ id: 'a1', kind: 'stat-proof', start: 0.5, end: 3.5, params: { value: '11.1x' } }] };
    const docB = { version: 1, projectName: '工程B', cards: [{ id: 'b1', kind: 'quote-lockup', start: 1.0, end: 4.0, params: { quote: '工程B独立金句' } }] };
    const detailA1 = await apiReq('GET', `/api/video/projects/${p1Id}`);
    const savA1 = await apiReq('PUT', `/api/video/projects/${p1Id}/versions`, { doc: docA, note: 'A-v1', expected_rev: detailA1.data.project.rev });
    await apiReq('PUT', `/api/video/projects/${p2Id}/versions`, { doc: docB, note: 'B-v1' });
    await apiReq('PUT', `/api/video/projects/${p1Id}/versions`, { doc: { ...docA, cards: [{ ...docA.cards[0], start: 2.0 }] }, note: 'A-v2', expected_rev: savA1.data.rev });

    const listA = await apiReq('GET', `/api/video/projects/${p1Id}`);
    const v1 = listA.data.versions.find((v) => v.version_no === 1);
    const rst = await apiReq('POST', `/api/video/projects/${p1Id}/versions/${v1.id}/restore`, { expected_rev: listA.data.project.rev });
    report.tests.fix_b01_b02_b04_isolation_and_restore = {
      pass: rst.status === 200 && rst.data.doc.cards[0].start === 0.5,
      actual: { restoredStart: rst.data?.doc?.cards?.[0]?.start, rev: rst.data?.rev },
    };

    // 3. 复制与真实表 video_render_versions 级联删除
    const dup = await apiReq('POST', `/api/video/projects/${p1Id}/duplicate`);
    dupId = dup.data?.project?.id || null;
    const delDup = dupId ? await apiReq('DELETE', `/api/video/projects/${dupId}`) : { status: 500 };
    dupId = null;
    report.tests.fix_b02_duplicate_and_clean_delete = {
      pass: dup.status === 200 && delDup.status === 200,
    };

    // 4. GCW 核心功能回归
    const topics = await apiReq('GET', '/api/topic-hub/topics?project_id=1&limit=5');
    const sub = await apiReq('GET', '/api/translation/subtitles/39?target_lang=zh-CN');
    const pf = await apiReq('GET', '/api/research-flow/platforms');
    report.tests.fix_b05_gcw_regression = {
      pass: topics.status === 200 && sub.status === 200 && pf.status === 200,
    };

    report.all_pass = Object.values(report.tests).every((t) => t.pass);
  } finally {
    if (p1Id) await apiReq('DELETE', `/api/video/projects/${p1Id}`).catch(() => {});
    if (p2Id) await apiReq('DELETE', `/api/video/projects/${p2Id}`).catch(() => {});
    if (dupId) await apiReq('DELETE', `/api/video/projects/${dupId}`).catch(() => {});
  }

  fs.writeFileSync(path.join(OUT_DIR, 'V1.0-B-FIX_TEST_RESULTS.json'), JSON.stringify(report, null, 2), 'utf8');
  console.log('V10B_FIX_SUMMARY:', JSON.stringify({ all_pass: report.all_pass, tests: Object.entries(report.tests).map(([k, v]) => [k, v.pass]) }));
  if (!report.all_pass) process.exit(1);
})();
