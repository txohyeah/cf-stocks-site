// stocks 站点 — 全站口令门禁 + D1 数据网关
// 权限模型：无匿名。未登录访问任何页面 → 302 跳 /login；API 未登录 → 401。
//   游客(guest)：管理员创建的用户名和密码，登录后可看全部内容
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

class InputError extends Error {}
async function stringBody(request, fields) {
  let body;
  try { body = await request.json(); } catch { throw new InputError('请求必须是 JSON 对象'); }
  if (!body || typeof body !== 'object' || Array.isArray(body)) throw new InputError('请求必须是 JSON 对象');
  for (const key of fields) if (typeof body[key] !== 'string') throw new InputError(key + ' 必须是 string');
  return body;
}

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
// HTML 源不在本轮修改范围，登录和管理文案在响应层更新。
const LOGIN_FORM = `<form id="login-form">
<label>用户名<input id="username" type="text" autocomplete="username" required autofocus></label>
<label>密码<input id="password" type="password" autocomplete="current-password" required></label>
<p id="login-msg" class="login-msg" aria-live="polite"></p><button type="submit">登录</button></form>
<p class="login-hint">初始用户名和密码由管理员分配。</p>
<script>
document.getElementById('login-form').addEventListener('submit', async e => {
  e.preventDefault();
  const msg = document.getElementById('login-msg');
  try {
    const r = await fetch('/api/login', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({username:document.getElementById('username').value, password:document.getElementById('password').value})});
    const d = await r.json();
    if (r.ok && d.ok) { location.href = d.role === 'admin' ? '/admin' : '/'; return; }
    msg.textContent = (d.error || '登录失败') + (Number.isInteger(d.remaining) ? '；剩余 ' + d.remaining + ' 次' : '')
      + (d.unlock_at ? '；解锁时间：' + new Date(d.unlock_at).toLocaleString() : '');
  } catch (err) { msg.textContent = '网络错误，请重试'; }
});
</script>`;
async function serveStatic(urlstr, env) {
  const r = await env.ASSETS.fetch(urlstr);
  const h = new Headers(r.headers);
  h.set('Cache-Control', 'no-store');
  const path = new URL(urlstr).pathname;
  if (r.ok && path === '/assets/admin.js') {
    const script = (await r.text()).replace('口令即新身份', '用户名保持不变');
    h.delete('Content-Length');
    h.delete('ETag');
    return new Response(script, {status:r.status, headers:h});
  }
  if (r.ok && (path === '/login.html' || path === '/admin.html')) {
    let html = await r.text();
    if (path === '/login.html') {
      html = html.replace(/<script>[\s\S]*?<\/script>/g, '').replace(/<main[\s\S]*?<\/main>/, '<main class="login-card"><h1>📈 Stocks 研究站</h1>' + LOGIN_FORM + '</main>');
    } else {
      html = html.replace('游客只凭口令登录（口令即身份），把口令告诉对应的人即可。',
        '创建时口令作为用户名和初始密码。建议告知游客首次登录后修改密码')
        .replace('口令（身份）', '用户名');
    }
    h.delete('Content-Length');
    h.delete('ETag');
    return new Response(html, {status:r.status, headers:h});
  }
  return new Response(r.body, { status: r.status, headers: h });
}

// ---------- API handlers ----------
async function issueSession(user, env) {
  await env.DB.prepare('DELETE FROM sessions WHERE expires_at < ?').bind(nowIso()).run();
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
// 首次请求起的一小时窗口；只有原子 UPDATE 返回的请求才可验证密码。
async function reserveLogin(env, ip) {
  const now = Date.now();
  await env.DB.prepare('INSERT OR IGNORE INTO login_rate_limits (ip, attempts, window_start) VALUES (?, 0, ?)').bind(ip, now).run();
  const slot = await env.DB.prepare(`UPDATE login_rate_limits
    SET attempts = CASE WHEN window_start <= ? THEN 1 ELSE attempts + 1 END,
        window_start = CASE WHEN window_start <= ? THEN ? ELSE window_start END
    WHERE ip = ? AND (window_start <= ? OR attempts < 8)
    RETURNING attempts, window_start`).bind(now - 3600000, now - 3600000, now, ip, now - 3600000).first();
  if (slot) return {...slot, allowed:true};
  const locked = await env.DB.prepare('SELECT attempts, window_start FROM login_rate_limits WHERE ip = ?').bind(ip).first();
  return {...locked, allowed:false};
}
async function apiLogin(request, env) {
  const body = await stringBody(request, ['username', 'password']);
  const username = body.username;
  const password = body.password;
  if (!username || !password) return json({error:'请输入用户名和密码'}, 400);
  // Cloudflare 提供的可信来源地址；不信任客户端 X-Forwarded-For。
  const ip = request.headers.get('CF-Connecting-IP') || 'unknown';
  const slot = await reserveLogin(env, ip);
  const unlock_at = new Date(slot.window_start + 3600000).toISOString();
  if (!slot.allowed) return json({error:'登录次数已用完', remaining:0, unlock_at}, 429);
  const user = await env.DB.prepare('SELECT * FROM users WHERE username = ? AND active = 1').bind(username).first();
  if (!user || !await verifyPass(password, user.password_hash)) {
    const remaining = 8 - slot.attempts;
    return json({error:'用户名或密码错误', remaining, ...(remaining === 0 ? {unlock_at} : {})}, remaining === 0 ? 429 : 401);
  }
  await env.DB.prepare('UPDATE login_rate_limits SET attempts = 0 WHERE ip = ? AND window_start = ?').bind(ip, slot.window_start).run();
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
async function apiIndustriesOverview(env) {
  const industries = (await env.DB.prepare('SELECT * FROM industries ORDER BY stage, name').all()).results;
  const members = (await env.DB.prepare('SELECT DISTINCT il.line_id, s.code, s.name FROM industry_lines il JOIN stocks s ON s.code = il.stock_code ORDER BY s.name, s.code').all()).results;
  const grouped = new Map();
  for (const {line_id, code, name} of members) {
    if (!grouped.has(line_id)) grouped.set(line_id, []);
    grouped.get(line_id).push({code, name});
  }
  return json({ok:true, total:industries.length, industries:industries.map(i => ({...i, members:grouped.get(i.id) || []}))});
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

let macroCache = {payload:null, fetched_at:0};
function macroResponse(payload, cache) {
  const response = json(payload);
  response.headers.set('cache', cache);
  return response;
}
async function apiMacro(env) {
  if (macroCache.payload && Date.now() - macroCache.fetched_at < 3600000) return macroResponse(macroCache.payload, 'hit');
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

  // 3b) 进出口（2026-12-08 新增）：单月总量 + 最新月分项。表可能尚未建立 → 容错为空
  const trade = { summary: [], detail: [] };
  try {
    trade.summary = (await env.DB.prepare(
      'SELECT month, export_usd_k, import_usd_k, trade_balance_usd_k, export_yoy, import_yoy, ' +
      'export_ytd_usd_k, import_ytd_usd_k, export_ytd_yoy, import_ytd_yoy, updated_at ' +
      'FROM macro_trade_summary ORDER BY month DESC LIMIT 24'
    ).all()).results;
  } catch (e) { trade.summary = []; }
  try {
    trade.detail = (await env.DB.prepare(
      'SELECT month, stat_type, dimension, item, flow, value_cny_yi, value_yoy, qty, qty_unit, qty_yoy, source_url ' +
      'FROM macro_trade_detail WHERE month = (SELECT MAX(month) FROM macro_trade_detail) ' +
      "ORDER BY CASE dimension WHEN 'trade_mode' THEN 0 WHEN 'goods' THEN 1 WHEN 'partner' THEN 2 ELSE 3 END, item, flow"
    ).all()).results;
  } catch (e) { trade.detail = []; }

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

  // 9) 长波四层状态卡（外部周更脚本写入；表可能尚未建立 → 容错）
  let cycle = [], cycleTriggers = [], cycleLog = [];
  try {
    cycle = (await env.DB.prepare(
      'SELECT layer, layer_name, phase, confidence, alternatives_json, evidence_json, verdict_text, as_of, sort_order, updated_at ' +
      'FROM macro_cycle_state ORDER BY sort_order'
    ).all()).results;
  } catch (e) { cycle = []; }
  try {
    cycleTriggers = (await env.DB.prepare(
      'SELECT trigger_key, layer, text, armed, reading, sort_order FROM macro_cycle_trigger ORDER BY sort_order'
    ).all()).results;
  } catch (e) { cycleTriggers = []; }
  try {
    cycleLog = (await env.DB.prepare(
      'SELECT log_date, layer, change_text, reason, created_at FROM macro_cycle_log ORDER BY log_date DESC, created_at DESC LIMIT 8'
    ).all()).results;
  } catch (e) { cycleLog = []; }

  let asOf = {};
  try {
    asOf = (await env.DB.prepare(
      'SELECT (SELECT MAX(date) FROM macro_calendar WHERE value IS NOT NULL) cal, ' +
      '(SELECT MAX(month) FROM macro_series) ser, (SELECT MAX(trade_date) FROM macro_daily) dly, ' +
      '(SELECT MAX(month) FROM macro_trade_detail) trd'
    ).first()) || {};
  } catch (e) {   // macro_trade_detail 尚未建表时，退回老三样（防的是新表上线前的过渡期 500）
    asOf = (await env.DB.prepare(
      'SELECT (SELECT MAX(date) FROM macro_calendar WHERE value IS NOT NULL) cal, ' +
      '(SELECT MAX(month) FROM macro_series) ser, (SELECT MAX(trade_date) FROM macro_daily) dly'
    ).first()) || {};
  }

  const payload = { ok: true, today, as_of: asOf, latest, surprises, series, daily, trade, upcoming, conditions, notes, regime, industries, cycle, cycle_triggers: cycleTriggers, cycle_log: cycleLog };
  macroCache = {payload, fetched_at:Date.now()};
  return macroResponse(payload, 'miss');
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
  const body = await stringBody(request, ['passphrase']);
  const passphrase = body.passphrase.trim();   // 用户名与初始密码取同一口令
  if (!passphrase) return json({ error: '登录口令必填' }, 400);
  if (passphrase.length < 3) return json({ error: '口令至少 3 位' }, 400);
  const exists = await env.DB.prepare('SELECT id FROM users WHERE username = ?').bind(passphrase).first();
  if (exists) return json({ error: '该口令已存在，换一个' }, 409);
  const hash = await hashPass(passphrase);
  const ts = nowIso();
  const res = await env.DB.prepare(
    'INSERT INTO users (username, password_hash, role, active, created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)')
    .bind(passphrase, hash, 'guest', ts, ts).run();
  return json({ ok: true, id: res.meta.last_row_id, username: passphrase });
}
async function adminResetPass(request, env, id) {
  const body = await stringBody(request, ['passphrase']);
  const passphrase = body.passphrase.trim();
  if (!passphrase || passphrase.length < 3) return json({ error: '口令至少 3 位' }, 400);
  const hash = await hashPass(passphrase);
  await env.DB.prepare('UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?')
    .bind(hash, nowIso(), id).run();
  await env.DB.prepare('DELETE FROM sessions WHERE user_id = ?').bind(id).run();
  return json({ ok: true });
}
async function changeMyPassword(request, env, u) {
  const body = await stringBody(request, ['current', 'next']);
  const current = body.current;
  const next = body.next;
  if (!next || next.length < 3) return json({ error: '新口令至少 3 位' }, 400);
  const user = await env.DB.prepare('SELECT * FROM users WHERE id = ?').bind(u.userId).first();
  if (!user) return json({ error: '用户不存在' }, 404);
  const ok = await verifyPass(current, user.password_hash);
  if (!ok) return json({ error: '当前口令错误' }, 400);
  const hash = await hashPass(next);
  await env.DB.prepare('UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?')
    .bind(hash, nowIso(), u.userId).run();
  // 强制所有会话失效（含当前），前端提示重新登录
  await env.DB.prepare('DELETE FROM sessions WHERE user_id = ?').bind(u.userId).run();
  return json({ ok: true });
}
async function adminToggleUser(request, env, id) {
  const u = await env.DB.prepare('SELECT id, role FROM users WHERE id = ?').bind(id).first();
  if (!u) return json({ error: '用户不存在' }, 404);
  if (u.role === 'admin') return json({ error: '不能停用 admin' }, 400);
  await env.DB.batch([
    env.DB.prepare('UPDATE users SET active = 1 - active, updated_at = ? WHERE id = ?').bind(nowIso(), id),
    env.DB.prepare('DELETE FROM sessions WHERE user_id = ?').bind(id)
  ]);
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
    try {
    const url = new URL(request.url);
    const p = url.pathname;
    const method = request.method;

    // 健康检查
    if (p === '/api/health') return json({ ok: true, t: nowIso() });

    // 登录（唯一无需会话的 API）
    if (p === '/api/login' && method === 'POST') return await apiLogin(request, env);

    // /api/* 一律需要会话
    if (p.startsWith('/api/')) {
      const u = await currentUser(request, env);
      if (!u) return json({ error: '未登录' }, 401);
      if (p === '/api/logout' && method === 'POST') return apiLogout(request, env);
      if (p === '/api/me') return apiMe(request, env);
      if (p === '/api/me/password' && method === 'POST') return await changeMyPassword(request, env, u);
      if (p === '/api/stocks' && method === 'GET') return apiStocks(request, env);
      if (p === '/api/macro' && method === 'GET') return apiMacro(env);
      if (p === '/api/stocks-detail') {
        const code = url.searchParams.get('code') || '';
        if (!code) return json({ error: '缺 code' }, 400);
        const stock = await env.DB.prepare(
          'SELECT code, name, sector, category, subtype, tags, desc, pe_current, pe_date, ttm_buy_range, buy_range_type, range_method, range_basis, range_verified_at FROM stocks WHERE code = ?'
        ).bind(code).first();
        if (!stock) return json({ error: '不存在' }, 404);
        const lines = (await env.DB.prepare(
          'SELECT il.line_id, il.position, il.weight, il.lineCat, il.segment, il.note, i.name AS line_name, i.stage AS line_stage ' +
          'FROM industry_lines il LEFT JOIN industries i ON i.id = il.line_id ' +
          'WHERE il.stock_code = ? ORDER BY il.sort_order, il.id').bind(code).all()).results;
        const modules = (await env.DB.prepare(
          'SELECT m.id, m.module_key, m.title, m.template_key, m.sort_order FROM stock_modules m WHERE m.stock_code = ? AND m.visible = 1 ORDER BY m.sort_order, m.id').bind(code).all()).results;
        const moduleIds = modules.map(m => m.id);
        const blocks = [];
        for (let i = 0; i < moduleIds.length; i += 100) {
          const ids = moduleIds.slice(i, i + 100);
          blocks.push(...(await env.DB.prepare(
            `SELECT id, module_id, block_type, data_json, sort_order FROM module_blocks WHERE module_id IN (${ids.map(() => '?').join(',')}) ORDER BY module_id, sort_order, id`
          ).bind(...ids).all()).results);
        }
        const warnings = [];
        const blocksByModule = {};
        for (const b of blocks) {
          try {
            const data = JSON.parse(b.data_json);
            (blocksByModule[b.module_id] = blocksByModule[b.module_id] || []).push({type:b.block_type, data, sort_order:b.sort_order});
          } catch {
            warnings.push(`模块 ${b.module_id} 的内容块 ${b.id} data_json 无效，已跳过`);
          }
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
        return json({ ok: true, warnings, stock, lines, modules: modules.map(m => ({ ...m, blocks: blocksByModule[m.id] || [] })), rules, data, catalysts, pe, risk: risk || null });
      }
      if (p === '/api/industries/overview' && method === 'GET') return apiIndustriesOverview(env);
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
        if (method === 'POST' && !id) return await adminCreateUser(request, env);
        if (method === 'POST' && id && action === 'reset') return await adminResetPass(request, env, id);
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
    return await serveStatic(url.origin + target, env);
    } catch (error) {
      if (error instanceof InputError) return json({error:error.message}, 400);
      throw error;
    }
  }
};
