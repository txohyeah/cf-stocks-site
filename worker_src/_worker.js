// stocks 站点 — 全站口令门禁 + D1 数据网关
// 权限模型：无匿名。未登录访问任何页面 → 302 跳 /login；API 未登录 → 401。
//   游客(guest)：管理员创建的口令身份，登录后可看全部内容
//   管理员(admin)：唯一内置，可在 /admin.html 维护游客（增删/重置口令/启停）
// 口令哈希：PBKDF2-SHA256，存 pbkdf2$iter$salt_b64$hash_b64
// 会话：token 存 D1 sessions 表，HttpOnly Cookie，30 天
const COOKIE = 'stocks_auth';
const SESSION_DAYS = 30;
const PBKDF2_ITER = 100000;
const PBKDF2_KEYLEN = 32;

// ---------- utils ----------
const enc = new TextEncoder();
function b64FromBytes(bytes) {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  return btoa(s);
}
function bytesFromB64(s) {
  const bin = atob(s);
  const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u;
}
function json(data, status) {
  return new Response(JSON.stringify(data), {
    status: status || 200,
    headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' }
  });
}
function nowIso() { return new Date().toISOString(); }
function addDays(days) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return d.toISOString();
}
function clean(s) { return (s || '').replace(/[<>&"]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c])); }

// ---------- passphrase ----------
async function deriveBytes(passphrase, saltB64, iter, keylen) {
  const keyMaterial = await crypto.subtle.importKey('raw', enc.encode(passphrase), 'PBKDF2', false, ['deriveBits']);
  const bits = await crypto.subtle.deriveBits(
    { name: 'PBKDF2', hash: 'SHA-256', salt: bytesFromB64(saltB64), iterations: iter },
    keyMaterial, keylen * 8);
  return new Uint8Array(bits);
}
async function hashPass(passphrase) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const bits = await deriveBytes(passphrase, b64FromBytes(salt), PBKDF2_ITER, PBKDF2_KEYLEN);
  return 'pbkdf2$' + PBKDF2_ITER + '$' + b64FromBytes(salt) + '$' + b64FromBytes(bits);
}
async function verifyPass(passphrase, stored) {
  try {
    const parts = (stored || '').split('$');
    if (parts.length !== 4 || parts[0] !== 'pbkdf2') return false;
    const iter = parseInt(parts[1], 10);
    const bits = await deriveBytes(passphrase, parts[2], iter, PBKDF2_KEYLEN);
    const expect = bytesFromB64(parts[3]);
    if (bits.length !== expect.length) return false;
    let diff = 0;
    for (let i = 0; i < bits.length; i++) diff |= bits[i] ^ expect[i];
    return diff === 0;
  } catch (e) { return false; }
}

// ---------- session ----------
function cookieToken(request) {
  const cookie = request.headers.get('Cookie') || '';
  const m = cookie.match(new RegExp('(?:^|;\\s*)' + COOKIE + '=([^;]+)'));
  return m ? m[1] : null;
}
async function currentUser(request, env) {
  const token = cookieToken(request);
  if (!token) return null;
  const row = await env.DB.prepare(
    `SELECT s.token, s.expires_at, u.id AS user_id, u.username, u.role, u.active
     FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ?`
  ).bind(token).first();
  if (!row) return null;
  if (row.expires_at < nowIso() || !row.active) {
    await env.DB.prepare('DELETE FROM sessions WHERE token = ?').bind(token).run();
    return null;
  }
  return { token, userId: row.user_id, username: row.username, role: row.role };
}
function cookieFor(token) {
  return `${COOKIE}=${token}; Path=/; HttpOnly; SameSite=Strict; Secure; Max-Age=${SESSION_DAYS * 86400}`;
}
function clearCookieFor() {
  return `${COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Secure; Max-Age=0`;
}
async function serveStatic(urlstr, env) {
  const r = await env.ASSETS.fetch(urlstr);
  const h = new Headers(r.headers);
  h.set('Cache-Control', 'no-store');
  return new Response(r.body, { status: r.status, headers: h });
}

// ---------- API handlers ----------
async function issueSession(user, env) {
  const token = crypto.randomUUID();
  const exp = addDays(SESSION_DAYS);
  await env.DB.prepare('INSERT INTO sessions (token, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)')
    .bind(token, user.id, exp, nowIso()).run();
  return new Response(JSON.stringify({ ok: true, username: user.username, role: user.role }), {
    status: 200,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      'Set-Cookie': cookieFor(token)
    }
  });
}
async function apiLogin(request, env) {
  let body = {};
  try { body = await request.json(); } catch (e) {}
  const username = (body.username || '').trim();
  const passphrase = body.passphrase || '';
  if (!passphrase) return json({ error: '请输入口令' }, 400);
  if (!username) {
    // 游客：只有口令（身份=口令），遍历启用的游客逐个比对
    const guests = (await env.DB.prepare("SELECT * FROM users WHERE role = 'guest' AND active = 1").all()).results;
    for (const g of guests) {
      if (await verifyPass(passphrase, g.passphrase_hash)) return issueSession(g, env);
    }
    return json({ error: '口令错误' }, 401);
  }
  // 管理员/具名用户：用户名 + 口令
  const user = await env.DB.prepare('SELECT * FROM users WHERE username = ? AND active = 1').bind(username).first();
  if (!user) return json({ error: '用户名或口令错误' }, 401);
  const ok = await verifyPass(passphrase, user.passphrase_hash);
  if (!ok) return json({ error: '用户名或口令错误' }, 401);
  return issueSession(user, env);
}
async function apiLogout(request, env) {
  const token = cookieToken(request);
  if (token) await env.DB.prepare('DELETE FROM sessions WHERE token = ?').bind(token).run();
  return new Response(JSON.stringify({ ok: true }), {
    status: 200,
    headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'Set-Cookie': clearCookieFor() }
  });
}
async function apiMe(request, env) {
  const u = await currentUser(request, env);
  if (!u) return json({ authed: false }, 200);
  return json({ authed: true, username: u.username, role: u.role });
}
async function apiStocks(request, env) {
  const url = new URL(request.url);
  const category = url.searchParams.get('category') || '';
  const lineCat = url.searchParams.get('lineCat') || '';
  const industry = url.searchParams.get('industry') || '';
  const recent = url.searchParams.get('recent') === '1';
  const q = (url.searchParams.get('q') || '').trim();
  let sql = `SELECT s.code, s.name, s.sector, s.category, s.subtype, s.tags, s.desc, s.pe_current, s.pe_date, s.ttm_buy_range, s.buy_range_type, s.added_at
             FROM stocks s WHERE s.tracked = 1`;
  const params = [];
  if (category) { sql += ' AND s.category = ?'; params.push(category); }
  if (lineCat) { sql += ' AND EXISTS (SELECT 1 FROM industry_lines x WHERE x.stock_code = s.code AND x.lineCat = ?)'; params.push(lineCat); }
  if (industry) { sql += ' AND EXISTS (SELECT 1 FROM industry_lines x WHERE x.stock_code = s.code AND x.line_id = ?)'; params.push(industry); }
  if (recent) {
    // 最近 24h 添加（东八区），added_at 为 'YYYY-MM-DD HH:MM:SS'（历史纯日期回填为当天 00:00:00）
    const cutoff = fmtLocal(new Date(Date.now() - 86400000));
    sql += ' AND s.added_at >= ?'; params.push(cutoff);
  }
  if (q) {
    sql += ' AND (s.name LIKE ? OR s.code LIKE ? OR s.tags LIKE ? OR s.desc LIKE ? OR s.subtype LIKE ?)';
    const like = '%' + q + '%';
    params.push(like, like, like, like, like);
  }
  sql += ' ORDER BY s.category, s.name';
  const { results } = await env.DB.prepare(sql).bind(...params).all();
  const lines = (await env.DB.prepare(
    'SELECT stock_code, lineCat, line_id FROM industry_lines').all()).results;
  const byCode = {};
  for (const l of lines) (byCode[l.stock_code] = byCode[l.stock_code] || []).push({ lineCat: l.lineCat, line_id: l.line_id });
  for (const s of results) s.lines = byCode[s.code] || [];
  return json({ ok: true, total: results.length, stocks: results });
}

// 东八区时间格式化 'YYYY-MM-DD HH:MM:SS'
function fmtLocal(d) {
  const off = 8 * 3600 * 1000; // UTC+8
  return new Date(d.getTime() + off).toISOString().slice(0, 19).replace('T', ' ');
}
async function apiIndustries(env) {
  const { results } = await env.DB.prepare(
    'SELECT id, name, stage, summary, segments, tags, track_indicators FROM industries ORDER BY stage, name').all();
  return json({ ok: true, total: results.length, industries: results });
}
async function apiIndustry(env, id) {
  const ind = await env.DB.prepare(
    'SELECT id, name, stage, summary, segments, tags, track_indicators FROM industries WHERE id = ?').bind(id).first();
  if (!ind) return json({ error: '产业不存在' }, 404);
  const members = (await env.DB.prepare(
    'SELECT il.stock_code AS code, s.name, il.position, il.weight, il.lineCat, il.segment ' +
    'FROM industry_lines il JOIN stocks s ON s.code = il.stock_code ' +
    'WHERE il.line_id = ? ORDER BY s.name').bind(id).all()).results;
  return json({ ok: true, industry: ind, members });
}
async function apiArticles(env) {
  const { results } = await env.DB.prepare(
    'SELECT id, slug, title, summary, tags, updated_at FROM articles WHERE published = 1 ORDER BY updated_at DESC').all();
  return json({ ok: true, total: results.length, articles: results });
}

// ---------- 宏观（数据由 scripts/sync_macro.py 灌入，源 tushare eco_cal 等）----------
// 核心指标：按关键词从发布日历里各取"最近一次已公布"的行（一个查询 + JS 侧挑选，避免 12 次往返）
const MACRO_CORE = [
  { key: '社融', kw: '中国社会融资规模' },
  { key: '信贷', kw: '中国新增人民币贷款' },
  { key: 'M2', kw: '中国M2货币供应' },   // 注意：eco_cal 只有 M2，没有 M1——M1 取 macro_series
  { key: 'CPI', kw: '中国CPI年率' },
  { key: 'PPI', kw: '中国PPI年率' },
  { key: '工业增加值', kw: '中国规模以上工业增加值' },
  { key: '社零', kw: '中国社会消费品零售总额' },
  { key: '固投', kw: '中国城镇固定资产投资' },
  { key: '失业率', kw: '中国失业率' },
  { key: '出口', kw: '中国出口年率' },
  { key: '进口', kw: '中国进口年率' },
  { key: 'GDP', kw: '中国GDP' }
];
const MACRO_SURPRISE_KW = ['中国社会融资规模', '中国新增人民币贷款'];

async function apiMacro(env) {
  const today = fmtLocal(new Date()).slice(0, 10).replace(/-/g, '');
  const yearAgo = String(Number(today.slice(0, 4)) - 2) + today.slice(4);

  // 1) 已公布的发布行（近 1 年），用于"本期体检"与"预期差时间轴"
  const published = (await env.DB.prepare(
    'SELECT date, time, event, value, fore_value, pre_value, value_num, fore_num, surprise, unit, ' +
    'ref_yoy, ref_yoy_diff, ref_yoy_pct, ref_avg5, ref_avg5_n, pct_rank, pct_rank_n ' +
    'FROM macro_calendar WHERE value IS NOT NULL AND date >= ? ORDER BY date DESC, time DESC'
  ).bind(yearAgo).all()).results;

  const latest = {};
  for (const m of MACRO_CORE) {
    const hit = published.find(r => r.event.includes(m.kw));
    if (hit) latest[m.key] = { date: hit.date, event: hit.event, value: hit.value, fore_value: hit.fore_value,
      value_num: hit.value_num, fore_num: hit.fore_num, surprise: hit.surprise, unit: hit.unit,
      ref_yoy: hit.ref_yoy, ref_yoy_diff: hit.ref_yoy_diff, ref_yoy_pct: hit.ref_yoy_pct,
      ref_avg5: hit.ref_avg5, ref_avg5_n: hit.ref_avg5_n, pct_rank: hit.pct_rank, pct_rank_n: hit.pct_rank_n };
  }
  // 2) 预期差时间轴：最近 12 次社融/信贷发布（按日期升序给前端画图）
  const surprises = published
    .filter(r => MACRO_SURPRISE_KW.some(k => r.event.startsWith(k)))
    .slice(0, 12).reverse();

  // 3) 月度序列（近 4 年，前端各取最近 36 期）
  const seriesFrom = String(Number(today.slice(0, 4)) - 4) + '01';
  const series = (await env.DB.prepare(
    'SELECT month, indicator, value, unit FROM macro_series WHERE month >= ? ORDER BY month'
  ).bind(seriesFrom).all()).results;

  // 4) 日频序列（8 个指标，各取最近 260 个交易日 —— 页面最长的图是 250 点，多取无益）
  //    ⚠️ 2026-09-16 改：不要改回 ROW_NUMBER 窗口函数。D1 免费版按「扫过的行」计读额度，
  //    窗口函数在 400 天窗口上实测一次读 16,537 行（加索引反而更差，它会同时扫索引+表）；
  //    拆成每指标一条 LIMIT 260、走 idx_macro_daily_ind_date，实测只读 260×8 = 2,080 行（省 87%）。
  //    名单需与 scripts/sync_macro.py 的 MACRO_DAILY_ORDER 和 assets/macro.js 的取值保持三处一致。
  const DAILY_INDS = ['Shibor隔夜', '两融余额', '北向净买', '布伦特原油', 'WTI原油', '美债10Y', '美债2Y', '离岸人民币'];
  const daily = [];
  for (const ind of DAILY_INDS) {
    const part = (await env.DB.prepare(
      'SELECT trade_date, indicator, value FROM macro_daily WHERE indicator = ? ORDER BY trade_date DESC LIMIT 260'
    ).bind(ind).all()).results;
    for (let i = part.length - 1; i >= 0; i--) daily.push(part[i]);   // DESC 取 → 转时间升序
  }
  daily.sort((a, b) => (String(a.trade_date) < String(b.trade_date) ? -1 : (String(a.trade_date) > String(b.trade_date) ? 1 : 0)));

  // 5) 未来发布日程（值为空 = 尚未公布）
  const upcoming = (await env.DB.prepare(
    'SELECT date, time, event FROM macro_calendar WHERE value IS NULL AND date > ? ORDER BY date, time LIMIT 20'
  ).bind(today).all()).results;

  // 6) 框架条件变量体检（来自文章《产业投资框架》第 1 节；表可能尚未建立 → 容错为空数组）
  let conditions = [];
  try {
    conditions = (await env.DB.prepare(
      'SELECT cond_key, title, target_text, current_text, status_kind, status_text, source, source_kind, note, updated_at ' +
      'FROM macro_conditions ORDER BY sort_order, cond_key'
    ).all()).results;
  } catch (e) { conditions = []; }

  // 7) 解读笔记（模型/人工撰写，带时间戳；与每天自动刷新的体检卡是两层，表可能尚未建立 → 容错）
  //    kind='regime' 的行是"当前定性"的历史，单独走下面 7b，不混进笔记列表
  let notes = [];
  try {
    notes = (await env.DB.prepare(
      'SELECT note_date, kind, created_at, title, body_md, covered, source FROM macro_notes ' +
      "WHERE kind <> 'regime' ORDER BY note_date DESC, kind LIMIT 5"
    ).all()).results;
  } catch (e) { notes = []; }

  // 7b) 当前宏观定性（规则层：sync_macro.py 只在定性变化时留一条；承接原文章 §1.3「当前判断」）
  let regime = [];
  try {
    regime = (await env.DB.prepare(
      'SELECT note_date, kind, created_at, title, body_md, as_of, source FROM macro_notes ' +
      "WHERE kind = 'regime' ORDER BY note_date DESC LIMIT 12"
    ).all()).results;
  } catch (e) { regime = []; }

  // 8) 宏观 → 产业 传导（规则表 hand-written，每次同步重算；表可能尚未建立 → 容错）
  let industries = [];
  try {
    industries = (await env.DB.prepare(
      'SELECT industry_id, name, link, state_kind, state_text, favorable, unfavorable, drivers_json, updated_at ' +
      'FROM macro_industry_state ORDER BY CASE state_kind WHEN \'favorable\' THEN 0 WHEN \'mixed\' THEN 1 ELSE 2 END, ' +
      'unfavorable, name'
    ).all()).results;
  } catch (e) { industries = []; }

  const asOf = (await env.DB.prepare(
    'SELECT (SELECT MAX(date) FROM macro_calendar WHERE value IS NOT NULL) cal, ' +
    '(SELECT MAX(month) FROM macro_series) ser, (SELECT MAX(trade_date) FROM macro_daily) dly'
  ).first()) || {};

  return json({ ok: true, today, as_of: asOf, latest, surprises, series, daily, upcoming, conditions,
    notes, regime, industries });
}

// ---------- admin: 仅 admin，仅游客维护 ----------
async function requireAdmin(request, env) {
  const u = await currentUser(request, env);
  if (!u) return { error: json({ error: '未登录' }, 401) };
  if (u.role !== 'admin') return { error: json({ error: '无权限' }, 403) };
  return { user: u };
}
async function adminListUsers(request, env) {
  const { results } = await env.DB.prepare(
    'SELECT id, username, role, active, created_at FROM users ORDER BY role DESC, id').all();
  return json({ ok: true, users: results });
}
async function adminCreateUser(request, env) {
  let body = {};
  try { body = await request.json(); } catch (e) {}
  const passphrase = (body.passphrase || '').trim();   // 游客身份 = 口令本身
  if (!passphrase) return json({ error: '登录口令必填' }, 400);
  if (passphrase.length < 3) return json({ error: '口令至少 3 位' }, 400);
  const exists = await env.DB.prepare('SELECT id FROM users WHERE username = ?').bind(passphrase).first();
  if (exists) return json({ error: '该口令已存在，换一个' }, 409);
  const hash = await hashPass(passphrase);
  const ts = nowIso();
  const res = await env.DB.prepare(
    'INSERT INTO users (username, passphrase_hash, role, active, created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)')
    .bind(passphrase, hash, 'guest', ts, ts).run();
  return json({ ok: true, id: res.meta.last_row_id, username: passphrase });
}
async function adminResetPass(request, env, id) {
  let body = {};
  try { body = await request.json(); } catch (e) {}
  const passphrase = (body.passphrase || '').trim();
  if (!passphrase || passphrase.length < 3) return json({ error: '口令至少 3 位' }, 400);
  const exists = await env.DB.prepare('SELECT id FROM users WHERE username = ? AND id != ?').bind(passphrase, id).first();
  if (exists) return json({ error: '该口令已被其他用户使用' }, 409);
  const hash = await hashPass(passphrase);
  await env.DB.prepare('UPDATE users SET username = ?, passphrase_hash = ?, updated_at = ? WHERE id = ?')
    .bind(passphrase, hash, nowIso(), id).run();
  await env.DB.prepare('DELETE FROM sessions WHERE user_id = ?').bind(id).run();
  return json({ ok: true });
}
async function changeMyPassword(request, env, u) {
  let body = {};
  try { body = await request.json(); } catch (e) {}
  const current = body.current || '';
  const next = (body.next || '').trim();
  if (!next || next.length < 3) return json({ error: '新口令至少 3 位' }, 400);
  const user = await env.DB.prepare('SELECT * FROM users WHERE id = ?').bind(u.userId).first();
  if (!user) return json({ error: '用户不存在' }, 404);
  const ok = await verifyPass(current, user.passphrase_hash);
  if (!ok) return json({ error: '当前口令错误' }, 400);
  const hash = await hashPass(next);
  await env.DB.prepare('UPDATE users SET passphrase_hash = ?, updated_at = ? WHERE id = ?')
    .bind(hash, nowIso(), u.userId).run();
  // 游客身份=口令，改名同步（admin 不动）
  if (user.role === 'guest') {
    await env.DB.prepare('UPDATE users SET username = ? WHERE id = ?').bind(next, u.userId).run();
  }
  // 强制所有会话失效（含当前），前端提示重新登录
  await env.DB.prepare('DELETE FROM sessions WHERE user_id = ?').bind(u.userId).run();
  return json({ ok: true });
}
async function adminToggleUser(request, env, id) {
  const u = await env.DB.prepare('SELECT id, role FROM users WHERE id = ?').bind(id).first();
  if (!u) return json({ error: '用户不存在' }, 404);
  if (u.role === 'admin') return json({ error: '不能停用 admin' }, 400);
  await env.DB.prepare('UPDATE users SET active = 1 - active, updated_at = ? WHERE id = ?').bind(nowIso(), id).run();
  return json({ ok: true });
}
async function adminDeleteUser(request, env, id) {
  const u = await env.DB.prepare('SELECT id, role FROM users WHERE id = ?').bind(id).first();
  if (!u) return json({ error: '用户不存在' }, 404);
  if (u.role === 'admin') return json({ error: '不能删除 admin' }, 400);
  await env.DB.prepare('DELETE FROM sessions WHERE user_id = ?').bind(id).run();
  await env.DB.prepare('DELETE FROM users WHERE id = ?').bind(id).run();
  return json({ ok: true });
}

// ---------- main fetch ----------
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const p = url.pathname;
    const method = request.method;

    // 健康检查
    if (p === '/api/health') return json({ ok: true, t: nowIso() });

    // 登录（唯一无需会话的 API）
    if (p === '/api/login' && method === 'POST') return apiLogin(request, env);

    // /api/* 一律需要会话
    if (p.startsWith('/api/')) {
      const u = await currentUser(request, env);
      if (!u) return json({ error: '未登录' }, 401);
      if (p === '/api/logout' && method === 'POST') return apiLogout(request, env);
      if (p === '/api/me') return apiMe(request, env);
      if (p === '/api/me/password' && method === 'POST') return changeMyPassword(request, env, u);
      if (p === '/api/stocks' && method === 'GET') return apiStocks(request, env);
      if (p === '/api/macro' && method === 'GET') return apiMacro(env);
      if (p === '/api/stocks-detail') {
        const code = url.searchParams.get('code') || '';
        if (!code) return json({ error: '缺 code' }, 400);
        const stock = await env.DB.prepare(
          'SELECT code, name, sector, category, subtype, tags, desc, pe_current, pe_date, ttm_buy_range, buy_range_type FROM stocks WHERE code = ?'
        ).bind(code).first();
        if (!stock) return json({ error: '不存在' }, 404);
        const lines = (await env.DB.prepare(
          'SELECT il.line_id, il.position, il.weight, il.lineCat, il.segment, il.note, i.name AS line_name, i.stage AS line_stage ' +
          'FROM industry_lines il LEFT JOIN industries i ON i.id = il.line_id ' +
          'WHERE il.stock_code = ? ORDER BY il.sort_order, il.id').bind(code).all()).results;
        const modules = (await env.DB.prepare(
          'SELECT m.id, m.module_key, m.title, m.template_key, m.sort_order FROM stock_modules m WHERE m.stock_code = ? AND m.visible = 1 ORDER BY m.sort_order, m.id').bind(code).all()).results;
        const moduleIds = modules.map(m => m.id);
        const blocks = moduleIds.length ? (await env.DB.prepare(
          `SELECT module_id, block_type, data_json, sort_order FROM module_blocks WHERE module_id IN (${moduleIds.map(() => '?').join(',')}) ORDER BY module_id, sort_order, id`
        ).bind(...moduleIds).all()).results : [];
        const blocksByModule = {};
        for (const b of blocks) {
          (blocksByModule[b.module_id] = blocksByModule[b.module_id] || []).push({
            type: b.block_type, data: JSON.parse(b.data_json || '{}'), sort_order: b.sort_order
          });
        }
        const rules = (await env.DB.prepare(
          'SELECT dimension, indicator, red, yellow, green, current_light, current_note FROM tracking_rules WHERE stock_code = ? ORDER BY sort_order, id').bind(code).all()).results;
        const data = (await env.DB.prepare(
          'SELECT dimension, value, as_of FROM tracking_data WHERE stock_code = ? ORDER BY id').bind(code).all()).results;
        const catalysts = (await env.DB.prepare(
          'SELECT name, due_date, status, note FROM catalysts WHERE stock_code = ? ORDER BY sort_order, id').bind(code).all()).results;
        const pe = (await env.DB.prepare(
          'SELECT trade_date, pe_ttm FROM pe_history WHERE stock_code = ? ORDER BY trade_date').bind(code).all()).results;
        // 暴雷检查（表可能尚未建立 → 容错为 null，不影响详情页其他数据）
        let risk = null;
        try {
          risk = await env.DB.prepare(
            'SELECT rating, rating_zone, r0, r0_detail, r1, r1_detail, r2, r2_detail, r3, r3_detail, r4, r4_detail, ' +
            'deep_json, reasons, as_of, checked_at FROM risk_checks WHERE stock_code = ?').bind(code).first();
        } catch (e) { risk = null; }
        return json({ ok: true, stock, lines, modules: modules.map(m => ({ ...m, blocks: blocksByModule[m.id] || [] })), rules, data, catalysts, pe, risk: risk || null });
      }
      if (p === '/api/industries' && method === 'GET') return apiIndustries(env);
      const am_ind = p.match(/^\/api\/industry\/([^\/]+)$/);
      if (am_ind && method === 'GET') return apiIndustry(env, decodeURIComponent(am_ind[1]));
      if (p === '/api/articles' && method === 'GET') return apiArticles(env);
      const am_art = p.match(/^\/api\/articles\/(.+)$/);
      if (am_art && method === 'GET') {
        const slug = am_art[1];
        const a = await env.DB.prepare('SELECT * FROM articles WHERE slug = ? AND published = 1').bind(slug).first();
        return a ? json({ ok: true, article: a }) : json({ error: '不存在' }, 404);
      }

      // admin API
      const am = p.match(/^\/api\/admin\/users(?:\/(\d+))?(?:\/(\w+))?$/);
      if (am) {
        const guard = await requireAdmin(request, env);
        if (guard.error) return guard.error;
        const id = am[1] ? parseInt(am[1], 10) : null;
        const action = am[2] || '';
        if (method === 'GET' && !id) return adminListUsers(request, env);
        if (method === 'POST' && !id) return adminCreateUser(request, env);
        if (method === 'POST' && id && action === 'reset') return adminResetPass(request, env, id);
        if (method === 'POST' && id && action === 'toggle') return adminToggleUser(request, env, id);
        if (method === 'DELETE' && id) return adminDeleteUser(request, env, id);
        return json({ error: '不支持的操作' }, 400);
      }
      return json({ error: '未找到' }, 404);
    }

    // 白名单静态：登录页 + 资源 + 小图标
    if (p === '/login' || p === '/login.html') return serveStatic(url.origin + '/login.html', env);
    if (p === '/assets/' || p.startsWith('/assets/')) return serveStatic(url.origin + p, env);
    if (p === '/favicon.ico') return serveStatic(url.origin + '/favicon.ico', env);
    if (p === '/robots.txt') return serveStatic(url.origin + '/robots.txt', env);

    // 其余所有页面：必须登录，未登录 302 → /login
    const u = await currentUser(request, env);
    if (!u) {
      return new Response(null, {
        status: 302,
        headers: { Location: '/login', 'Cache-Control': 'no-store' }
      });
    }
    // admin 页面仅 admin
    if (p.startsWith('/admin') && u.role !== 'admin') {
      return json({ error: '无权限' }, 403);
    }
    // 详情页：/stocks/<code>，标的必须存在
    if (p.startsWith('/stocks/')) {
      const code = decodeURIComponent(p.slice('/stocks/'.length));
      const st = await env.DB.prepare('SELECT code FROM stocks WHERE code = ? AND tracked = 1').bind(code).first();
      if (!st) {
        return new Response(null, { status: 302, headers: { Location: '/', 'Cache-Control': 'no-store' } });
      }
      return serveStatic(url.origin + '/detail.html', env);
    }
    // 产业地图/产业详情/文章页/聪明钱报告/宏观
    const pageMap = { '/industries': '/industries.html', '/articles': '/articles.html', '/smart-money': '/smart-money.html', '/macro': '/macro.html', '/qoq': '/qoq.html' };
    const industryPage = p.match(/^\/industry\/([^\/]+)$/);
    if (industryPage) {
      const ind = await env.DB.prepare('SELECT id FROM industries WHERE id = ?').bind(decodeURIComponent(industryPage[1])).first();
      if (!ind) return json({ error: '产业不存在' }, 404);
      return serveStatic(url.origin + '/industry.html', env);
    }
    const articlePage = p.match(/^\/article\/([^\/]+)$/);
    if (articlePage) {
      const a = await env.DB.prepare('SELECT slug FROM articles WHERE slug = ? AND published = 1').bind(decodeURIComponent(articlePage[1])).first();
      if (!a) return json({ error: '文章不存在' }, 404);
      return serveStatic(url.origin + '/article.html', env);
    }
    const target = p === '/'
      ? '/index.html'
      : (p === '/admin' ? '/admin.html' : (pageMap[p] || p));
    return serveStatic(url.origin + target, env);
  }
};