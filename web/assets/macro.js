/* 宏观环境页（/macro）
   一次 /api/macro 取数 → 本期体检 / 预期差时间轴 / 月度趋势 / 资金面 / 未来日程
   数据由 scripts/sync_macro.py 灌入 D1，源为 tushare（经 stock-analytics 落库） */
const C_MAIN = '#4c9aff', C_ALT = '#d29922', C_UP = '#3fb950', C_DOWN = '#f85149', C_GRID = '#2e3a49', C_MUTED = '#8b98a9';

function esc(s) {
  return String(s == null ? '' : s).replace(/[<>&"]/g, c => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;' }[c]));
}
function num(v, d) {
  if (v == null || isNaN(v)) return '—';
  const s = Number(v).toFixed(d == null ? 1 : d);
  return s.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
}
/* 发布值/预期/预期差统一换算成"元"级，便于跨单位比较与画图。
   注意：value_num/fore_num/surprise 在 stock-analytics 落库时**已归一成绝对量**
   （如 1,660.0B 存 1.66e12），unit 只用于展示与文案，这里**不能**再乘一次量级。 */
function toYuan(v) { return v == null ? null : Number(v); }
function fmtYuan(v) {
  if (v == null || isNaN(v)) return '—';
  const a = Math.abs(v);
  if (a >= 1e12) return num(v / 1e12, 2) + ' 万亿';
  if (a >= 1e8) return num(v / 1e8, 0) + ' 亿';
  return num(v, 0);
}
function dateCn(d) { return d ? d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6, 8) : '—'; }
function monthCn(m) { return m ? (/^\d{4}Q\d$/.test(m) ? m.slice(0, 4) + ' ' + m.slice(4) : m.slice(0, 4) + '-' + m.slice(4, 6)) : '—'; }
function weekCn(d) {
  if (!d) return '';
  const t = new Date(d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6, 8) + 'T00:00:00+08:00');
  return '周' + '日一二三四五六'[t.getDay()];
}
/* 发布事件名去掉月份后缀，只留指标名 */
function baseName(event) {
  return String(event || '').replace(/\((一|二|三|四|五|六|七|八|九|十|十一|十二)月\)/g, '').trim();
}

async function me() {
  try {
    const d = await (await fetch('/api/me')).json();
    if (!d.authed) { location.href = '/login'; return null; }
    document.getElementById('who').textContent = d.username;
    return d;
  } catch (e) { location.href = '/login'; return null; }
}

/* ---------- 通用图元 ---------- */
function gridLines(y, y0, y1, W, PAD, fmt) {
  let g = '';
  for (let i = 0; i <= 4; i++) {
    const v = y0 + (y1 - y0) * i / 4, yy = y(v);
    g += `<line x1="${PAD}" y1="${yy.toFixed(1)}" x2="${W - 12}" y2="${yy.toFixed(1)}" stroke="var(--border)" stroke-width="1"/>` +
      `<text x="${PAD - 6}" y="${(yy + 4).toFixed(1)}" fill="var(--muted)" font-size="11" text-anchor="end">${fmt(v)}</text>`;
  }
  return g;
}
function xLabels(pts, x, W, PAD, H, fmt) {
  const idxs = [0, Math.floor((pts.length - 1) / 2), pts.length - 1];
  return idxs.filter((v, i) => idxs.indexOf(v) === i).map(i =>
    `<text x="${x(i).toFixed(1)}" y="${H - 6}" fill="var(--muted)" font-size="11" text-anchor="${i === 0 ? 'start' : (i === pts.length - 1 ? 'end' : 'middle')}">${fmt(pts[i].x)}</text>`
  ).join('');
}
/* 折线图：pts = [{x:'2026-08', y:12.3}] */
function lineSVG(pts, o) {
  o = o || {};
  if (!pts || pts.length < 2) return '<p class="empty-sm">数据不足</p>';
  const W = 700, H = o.H || 210, PAD = 48, TOP = 14;
  const vals = pts.map(p => p.y);
  let y0 = Math.min.apply(null, vals), y1 = Math.max.apply(null, vals);
  if (o.zero) { y0 = Math.min(y0, 0); y1 = Math.max(y1, 0); }
  const buf = ((y1 - y0) * 0.15) || 1;
  y0 -= buf; y1 += buf;
  const x = i => PAD + i * (W - PAD - 14) / (pts.length - 1);
  const y = v => H - 20 - (v - y0) / (y1 - y0) * (H - 20 - TOP);
  const d = pts.map((p, i) => (i ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(p.y).toFixed(1)).join(' ');
  const last = pts[pts.length - 1];
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
    ${gridLines(y, y0, y1, W, PAD, o.yfmt || (v => num(v, 1)))}
    ${o.zero ? `<line x1="${PAD}" y1="${y(0).toFixed(1)}" x2="${W - 12}" y2="${y(0).toFixed(1)}" stroke="var(--muted)" stroke-width="1" stroke-dasharray="4 3"/>` : ''}
    <path d="${d}" fill="none" stroke="${o.color || C_MAIN}" stroke-width="2.2" stroke-linejoin="round"/>
    <circle cx="${x(pts.length - 1).toFixed(1)}" cy="${y(last.y).toFixed(1)}" r="3.6" fill="${o.dot || '#79b8ff'}"/>
    ${xLabels(pts, x, W, PAD, H, o.xfmt || (v => v))}
  </svg>`;
}
/* 多序列折线（CPI vs PPI） */
function multiLineSVG(pts, series, o) {
  o = o || {};
  if (!pts || pts.length < 2) return '<p class="empty-sm">数据不足</p>';
  const W = 700, H = o.H || 210, PAD = 48, TOP = 14;
  const all = [];
  for (const s of series) for (const v of s.values) if (v != null) all.push(v);
  if (!all.length) return '<p class="empty-sm">数据不足</p>';
  let y0 = Math.min.apply(null, all), y1 = Math.max.apply(null, all);
  if (o.zero) { y0 = Math.min(y0, 0); y1 = Math.max(y1, 0); }
  const buf = ((y1 - y0) * 0.15) || 1;
  y0 -= buf; y1 += buf;
  const x = i => PAD + i * (W - PAD - 14) / (pts.length - 1);
  const y = v => H - 20 - (v - y0) / (y1 - y0) * (H - 20 - TOP);
  let paths = '';
  for (const s of series) {
    const seg = s.values.map((v, i) => v == null ? null : [i, v]).filter(Boolean);
    if (!seg.length) continue;
    paths += `<path d="${seg.map((p, i) => (i ? 'L' : 'M') + x(p[0]).toFixed(1) + ' ' + y(p[1]).toFixed(1)).join(' ')}" fill="none" stroke="${s.color}" stroke-width="2.2" stroke-linejoin="round"/>`;
    const l = seg[seg.length - 1];
    paths += `<circle cx="${x(l[0]).toFixed(1)}" cy="${y(l[1]).toFixed(1)}" r="3.2" fill="${s.color}"/>`;
  }
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
    ${gridLines(y, y0, y1, W, PAD, o.yfmt || (v => num(v, 1)))}
    ${o.zero ? `<line x1="${PAD}" y1="${y(0).toFixed(1)}" x2="${W - 12}" y2="${y(0).toFixed(1)}" stroke="var(--muted)" stroke-width="1" stroke-dasharray="4 3"/>` : ''}
    ${paths}${xLabels(pts, x, W, PAD, H, o.xfmt || (v => v))}</svg>`;
}
/* 柱状图（可正负） */
function barSVG(pts, o) {
  o = o || {};
  if (!pts || !pts.length) return '<p class="empty-sm">数据不足</p>';
  const W = 700, H = o.H || 200, PAD = 48, TOP = 14;
  const vals = pts.map(p => p.y).filter(v => v != null);
  if (!vals.length) return '<p class="empty-sm">数据不足</p>';
  let y0 = Math.min(0, Math.min.apply(null, vals)), y1 = Math.max(0, Math.max.apply(null, vals));
  const buf = ((y1 - y0) * 0.12) || 1;
  y0 -= buf; y1 += buf;
  const bw = (W - PAD - 14) / pts.length;
  const x = i => PAD + i * bw;
  const y = v => H - 20 - (v - y0) / (y1 - y0) * (H - 20 - TOP);
  let bars = '';
  pts.forEach((p, i) => {
    if (p.y == null) return;
    const yv = y(p.y), yz = y(0);
    const top = Math.min(yv, yz), h = Math.max(1.5, Math.abs(yv - yz));
    bars += `<rect x="${(x(i) + bw * 0.18).toFixed(1)}" y="${top.toFixed(1)}" width="${(bw * 0.64).toFixed(1)}" height="${h.toFixed(1)}" fill="${p.y >= 0 ? 'var(--red)' : 'var(--green)'}" rx="1.5"/>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
    ${gridLines(y, y0, y1, W, PAD, o.yfmt || (v => num(v, 1)))}
    ${bars}${xLabels(pts, x, W, PAD, H, o.xfmt || (v => v))}</svg>`;
}

/* ---------- 本期体检 ---------- */
const RECENT_DAYS = 60;
function daysAgo(d, today) {
  const a = new Date(d.slice(0, 4) + '-' + d.slice(4, 6) + '-' + d.slice(6, 8) + 'T00:00:00+08:00');
  const b = new Date(today.slice(0, 4) + '-' + today.slice(4, 6) + '-' + today.slice(6, 8) + 'T00:00:00+08:00');
  return Math.round((b - a) / 86400000);
}
function kpiCard(title, valHtml, sub) {
  return `<div class="mc-kpi"><div class="k-name">${esc(title)}</div><div class="k-val">${valHtml}</div><div class="k-sub">${sub}</div></div>`;
}
/* 参照系文案（2026-09-16 新增）：分位 + 去年同期 + 历年同期均值。
   "预期差"只说比机构猜的高还是低，**绝对水平**得看这三个；
   明确不做环比（社融/信贷/CPI 季节性太强，环比会系统性误导）。 */
function refText(r) {
  if (!r || (r.pct_rank == null && r.ref_yoy == null && r.ref_avg5 == null)) return '';
  const isRate = (r.unit === '%');
  const fmt = v => (v == null ? '—' : (isRate ? num(v, 2) + '%' : fmtYuan(v)));
  const bits = [];
  if (r.pct_rank != null && r.pct_rank_n) {
    const k = Math.max(1, Math.round(r.pct_rank * r.pct_rank_n));
    bits.push(`近 ${r.pct_rank_n} 期第 <b>${k}</b> 小（<b>${Math.round(r.pct_rank * 100)}</b> 分位）`);
  }
  if (r.ref_yoy != null) {
    let d = '';
    if (r.ref_yoy_pct != null) {
      d = Math.abs(r.ref_yoy_pct) < 0.05 ? '（持平）'
        : `（${r.ref_yoy_pct > 0 ? '+' : ''}${num(r.ref_yoy_pct, 1)}%）`;
    } else if (r.ref_yoy_diff != null) {
      d = Math.abs(r.ref_yoy_diff) < 0.05 ? '（持平）'
        : `（${r.ref_yoy_diff > 0 ? '+' : ''}${num(r.ref_yoy_diff, 2)} 个百分点）`;
    }
    bits.push(`去年同期 ${fmt(r.ref_yoy)}${d}`);
  }
  if (r.ref_avg5 != null) bits.push(`${r.ref_avg5_n || 5} 年同期均值 ${fmt(r.ref_avg5)}`);
  return bits.join(' ｜ ');
}
function renderCheckup(d) {
  const today = d.today, out = [];
  const items = Object.keys(d.latest).map(k => Object.assign({ key: k }, d.latest[k]))
    .filter(x => daysAgo(x.date, today) <= RECENT_DAYS)
    .sort((a, b) => b.date.localeCompare(a.date));
  for (const x of items) {
    const yuan = toYuan(x.value_num), fore = toYuan(x.fore_num);
    let valHtml, sub;
    if (x.unit === '%' || x.unit === '') {
      valHtml = esc(x.value || '—');
      if (x.fore_value) {
        const dv = (x.value_num != null && x.fore_num != null) ? x.value_num - x.fore_num : null;
        sub = `预期 ${esc(x.fore_value)}` + (dv == null ? '' : ` ｜ <span class="${dv > 0 ? 'mc-up' : (dv < 0 ? 'mc-down' : 'mc-flat')}">${dv > 0 ? '+' : ''}${num(dv, 2)} 个百分点</span>`);
      } else sub = '无预期数据';
    } else {
      valHtml = fmtYuan(yuan);
      const dv = (yuan != null && fore != null) ? yuan - fore : null;
      sub = fore == null ? '无预期数据'
        : `预期 ${fmtYuan(fore)} ｜ <span class="${dv > 0 ? 'mc-up' : (dv < 0 ? 'mc-down' : 'mc-flat')}">${dv > 0 ? '+' : ''}${fmtYuan(dv)}</span>`;
    }
    const ref = refText(x);
    out.push(kpiCard(`${x.key} · ${dateCn(x.date).slice(5)}`, valHtml,
      sub + (ref ? `<div class="mc-ref">${ref}</div>` : '')));
  }
  return out.length ? `<div class="mc-kpi-grid">${out.join('')}</div>`
    : '<p class="empty-sm">近 60 天没有已公布的核心指标</p>';
}
/* 货币三项（月度序列最新一期）+ 资金面三项（日频最新值） */
function renderMoney(d) {
  const ser = d.series || [], dly = d.daily || [];
  const lastOf = name => { const a = ser.filter(x => x.indicator === name); return a.length ? a[a.length - 1] : null; };
  const m1 = lastOf('M1同比'), m2 = lastOf('M2同比'), sc = lastOf('M1M2剪刀差');
  const dl = name => { const a = dly.filter(x => x.indicator === name); return a.length ? a[a.length - 1] : null; };
  const cards = [];
  const pctCard = (t, r) => cards.push(kpiCard(t, r ? num(r.value, 1) + '%' : '—', r ? `${monthCn(r.month)} 公布` : '无数据'));
  pctCard('M1 同比', m1); pctCard('M2 同比', m2);
  if (sc) cards.push(kpiCard('M1-M2 剪刀差', `${num(sc.value, 1)} <span class="muted" style="font-size:12px">百分点</span>`,
    `${monthCn(sc.month)} ｜ <span class="${sc.value > 0 ? 'mc-up' : 'mc-down'}">${sc.value > 0 ? '资金活化（M1 强于 M2）' : '资金淤积（M2 强于 M1）'}</span>`));
  const sh = dl('Shibor隔夜');
  cards.push(kpiCard('Shibor 隔夜', sh ? num(sh.value, 2) + '%' : '—', sh ? `${dateCn(sh.trade_date)}` : '无数据'));
  const mg = dly.filter(x => x.indicator === '两融余额');
  if (mg.length) {
    const last = mg[mg.length - 1], prev = mg.length > 21 ? mg[mg.length - 21] : mg[0];
    const chg = last.value - prev.value, chgPct = chg / prev.value * 100;
    cards.push(kpiCard('两融余额', num(last.value / 1e4, 2) + ' <span class="muted" style="font-size:12px">万亿</span>',
      `${dateCn(last.trade_date)} ｜ 近 20 日 <span class="${chg >= 0 ? 'mc-up' : 'mc-down'}">${chg >= 0 ? '+' : ''}${num(chgPct, 1)}%</span>`));
  }
  const nm = dly.filter(x => x.indicator === '北向净买');
  if (nm.length) {
    const win = nm.slice(-20);
    const sum = win.reduce((a, b) => a + (b.value || 0), 0);
    cards.push(kpiCard('北向 20 日累计', fmtYuan(sum * 1e8),
      `截至 ${dateCn(win[win.length - 1].trade_date)} ｜ 20 日区间`));
  }
  return `<div class="mc-kpi-grid">${cards.join('')}</div>
    <p class="mc-note">M1/M2/剪刀差取 <b>tushare 月度序列（cn_m）最新一期</b>；同月"当期发布值 + 市场预期"看上方本期体检。
      资金面取日频数据，北向为 20 日滚动累计。</p>`;
}

function renderCycle(d) {
  const states = d.cycle || [], triggers = d.cycle_triggers || [], logs = d.cycle_log || [];
  if (!states.length && !triggers.length && !logs.length) {
    return '<p class="mc-note">暂无数据（等待首次同步）</p>';
  }

  const layers = [
    ['kondratieff', '①', '康波（长波）'],
    ['capacity', '②', '产能周期'],
    ['supercycle', '③', '超级周期'],
    ['oscillation', '④', '涛动']
  ];
  const parseRows = json => {
    try {
      const rows = JSON.parse(json || '[]');
      return Array.isArray(rows) ? rows.filter(row => row && typeof row === 'object') : [];
    } catch (e) { return []; }
  };
  const cards = layers.map(([layer, ordinal, name]) => {
    const state = states.find(row => row.layer === layer);
    const title = `${ordinal} ${name}`;
    if (!state) return kpiCard(title, '—', '暂无数据');

    const confidence = num(Math.min(100, Math.max(0, Number(state.confidence) || 0)), 0);
    const evidence = parseRows(state.evidence_json).slice(0, 3);
    const alternatives = parseRows(state.alternatives_json)
      .map(row => `${esc(row.phase)} ${num(row.prob, 0)}%`).join(' · ');
    return kpiCard(title, esc(state.phase), `
      <div>置信度 ${confidence}%</div>
      <div class="mc-cycle-track"><div class="mc-cycle-fill" style="width:${confidence}%"></div></div>
      ${state.verdict_text ? `<div>${esc(state.verdict_text)}</div>` : ''}
      ${evidence.length ? `<ul class="mc-cycle-list">${evidence.map(row => `<li>${esc(row.label)}：${esc(row.reading)}</li>`).join('')}</ul>` : ''}
      ${alternatives ? `<div>备选 ${alternatives}</div>` : ''}`);
  });
  const triggerRows = triggers.map(row => {
    const armed = Number(row.armed) === 1;
    return `<li class="cond-status k-${armed ? 'bad' : 'gap'}">${armed ? '🔴' : '⚪'} ${esc(row.text)}${row.reading ? ` · ${esc(row.reading)}` : ''}</li>`;
  });
  const logRows = logs.slice(0, 8).map(row => {
    const name = layers.find(([layer]) => layer === row.layer)?.[2] || row.layer;
    return `<tr><td class="d">${esc(row.log_date)}</td><td>${esc(name)}</td><td>${esc(row.change_text)}</td><td>${esc(row.reason)}</td></tr>`;
  });
  return `<div class="mc-grid">${cards.join('')}</div>
    <h4 class="mc-cycle-heading">改判触发器</h4>
    ${triggerRows.length ? `<ul class="mc-cycle-triggers">${triggerRows.join('')}</ul>` : '<p class="mc-note">暂无触发器</p>'}
    <h4 class="mc-cycle-heading">纠偏记录</h4>
    ${logRows.length ? `<table class="mc-table"><thead><tr><th>日期</th><th>层</th><th>改了什么</th><th>理由</th></tr></thead>
      <tbody>${logRows.join('')}</tbody></table>` : '<p class="mc-note">暂无纠偏记录</p>'}
    <p class="mc-note">康波看技术与主导产业更替，产能周期看投资扩张与出清，超级周期看大宗商品供需，涛动看长波中的阶段性起伏。
      概率表示状态归属置信度，不是胜率。数据每周更新，触发器亮灯时必须改判。</p>`;
}

/* ---------- 🧭 框架条件变量体检（文章《产业投资框架》第 1 节定义） ---------- */
const COND_ICON = { ok: '✅', warn: '⏳', bad: '❌', gap: '⛔', hike: '🔺', info: 'ℹ️' };
function renderFramework(d) {
  const rows = d.conditions || [];
  const dly = d.daily || [];
  const pick = name => dly.filter(x => x.indicator === name).slice(-250)
    .map(x => ({ x: dateCn(x.trade_date), y: x.value }));
  const charts = [
    ['布伦特原油（美元/桶）', pick('布伦特原油'), { color: C_ALT, dot: C_ALT, dec: 2 }],
    ['美债 10Y（%）', pick('美债10Y'), { color: '#79b8ff', dot: '#79b8ff', dec: 2 }],
    ['离岸人民币 USDCNH', pick('离岸人民币'), { color: C_UP, dot: C_UP, dec: 4 }],
  ].map(([title, pts, opt]) => {
    const lastY = pts.length ? pts[pts.length - 1].y : null;
    return `<div class="mc-chart"><h4>${title}</h4>${lineSVG(pts, opt)}
      <p class="mc-legend">最新 ${lastY == null ? '—' : num(lastY, opt.dec)} ｜ 近 ${pts.length} 个交易日</p></div>`;
  }).join('');

  const body = rows.map(r => {
    const icon = COND_ICON[r.status_kind] || '⏳';
    return `<tr>
      <td class="cond-name"><b>${esc(r.title)}</b><div class="cond-target">${esc(r.target_text)}</div></td>
      <td>${esc(r.current_text)}${r.note ? `<div class="cond-note">${esc(r.note)}</div>` : ''}</td>
      <td class="cond-status k-${esc(r.status_kind)}">${icon} ${esc(r.status_text)}
        <div class="cond-src">${r.source_kind === 'manual' ? '手工' : '自动'} ｜ ${esc(r.source)}</div></td>
    </tr>`;
  }).join('');
  const updated = rows.length && rows[0].updated_at ? rows[0].updated_at.slice(0, 16) : '—';
  return `<table class="mc-table mc-cond"><thead><tr><th>条件</th><th>当前实测</th><th>状态</th></tr></thead>
    <tbody>${body}</tbody></table>
    <div class="mc-grid" style="margin-top:14px">${charts}</div>
    <p class="mc-note">这 7 条条件变量原定义在文章 <a href="/article/investment-framework">《产业投资框架 · 从宏观到个股的完整方法论》</a> §1.3「当前判断」——
      每条都在回答<b>"什么情况下这个框架的判断是错的"</b>。2026-09-16 起该节从文章迁到本页（文章只讲方法论，见页内说明），
      条件定义也随之由本页维护。<b>自动</b>项由 D1 每日刷新（tushare：美债/汇率；新浪外盘：布伦特/WTI）；
      <b>手工</b>项来自公开新闻（库内无数据源，录入在 scripts/macro_manual.json）。第 8 行「长期锚」（2026-09-18 新增）只陈述终点与位移、不参与定性推导。本轮更新：${esc(updated)}。</p>`;
}

/* ---------- 📝 解读笔记（模型/人工撰写层，与"自动判定层"分开放） ---------- */
/* 轻量 markdown：段落 / **加粗** / - 列表 / 1. 有序列表（只支持页面实际用到的写法） */
function mdLite(s) {
  const inline = t => esc(t).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
  const html = [];
  let list = null;                        // 当前累积的列表（有序/无序），逐行解析才能容纳"小标题 + 列表"
  const flush = () => { if (list) { html.push(`<${list.tag}>${list.items.join('')}</${list.tag}>`); list = null; } };
  for (const raw of String(s || '').split('\n')) {
    const line = raw.trim();
    if (!line) { flush(); continue; }
    let m = line.match(/^[-•]\s+(.*)$/);
    if (m) {
      if (!list || list.tag !== 'ul') { flush(); list = { tag: 'ul', items: [] }; }
      list.items.push(`<li>${inline(m[1])}</li>`);
      continue;
    }
    m = line.match(/^\d+[.、]\s+(.*)$/);
    if (m) {
      if (!list || list.tag !== 'ol') { flush(); list = { tag: 'ol', items: [] }; }
      list.items.push(`<li>${inline(m[1])}</li>`);
      continue;
    }
    flush();
    html.push(`<p>${inline(line)}</p>`);
  }
  flush();
  return html.join('');
}
/* ---------- 🧭 当前宏观定性（规则层：只在定性变化时留档） ---------- */
const SRC_LABEL = {
  auto: '自动规则（sync_macro.py）', agent: '模型（agent）',
  human: '人工撰写', manual: '历史归档（原文快照）'
};

function renderRegime(d) {
  // as_of 可能是 YYYYMMDD（脚本/笔记）或 ISO 带横线（历史行）→ 统一成 YYYYMMDD 再格式化
  const dcn = x => dateCn(String(x || '').replace(/-/g, ''));
  const rows = d.regime || [];
  if (!rows.length) {
    return `<p class="empty-sm">还没有定性记录。定性由 <code>scripts/sync_macro.py</code> 按框架条件自动判定，
      只在<b>定性变化</b>时留一条历史（不是每天一条）。</p>`;
  }
  const cur = rows[0];
  const hist = rows.slice(1);
  const one = r => `<article class="note">
      <h4>${esc(r.title || '未命名')}</h4>
      <div class="note-meta">数据口径 ${dcn(r.as_of || r.note_date)} ｜ 记录于 ${esc((r.created_at || '').slice(0, 16))}
        ｜ 来源：${esc(SRC_LABEL[r.source] || r.source || '—')}</div>
      <div class="note-body">${mdLite(r.body_md)}</div>
    </article>`;
  const lt = (d.conditions || []).find(x => x.cond_key === 'regime_lt');
  return `<div class="rg-now"><b>短期｜</b>${esc(cur.title)}</div>
    ${lt ? `<div class="rg-now"><b>长期｜</b>${esc(lt.current_text)}</div>` : ''}
    <div class="rg-meta">短期定性自 ${dateCn(cur.note_date)} 起 ｜ 数据口径 ${dcn(cur.as_of || cur.note_date)}
      ｜ 来源：${esc(SRC_LABEL[cur.source] || cur.source || '—')} ｜ 历史记录 ${rows.length} 条</div>
    <div class="rg-body">${mdLite(cur.body_md)}</div>
    ${hist.length ? `<details class="note-more"><summary>历史定性（更早 ${hist.length} 条）</summary>${hist.map(one).join('')}</details>` : ''}
    <p class="mc-note">这层是<b>结论</b>：只在定性变化时新增一条（不做每日流水，除非人工/模型另写）。
      「短期」＝当前相位，换挡即改、文本不写数字；「长期」＝本轮通道的终点与终点位移（手工锚，每次 SEP/FOMC 核对、变了才改，不参与定性推导）。
      依据的每日实测在「🩺 框架条件变量体检」，每次分析在「📝 解读笔记」。本层自 2026-09-16 起从文章 §1.3 迁到本页。</p>`;
}

function renderNotes(d) {
  const notes = d.notes || [];
  if (!notes.length) {
    return `<p class="empty-sm">还没有解读笔记。笔记由 agent 在"当天有数据发布"时撰写（每月约 8~12 篇），
      自动判定层（下方体检卡）每天刷新，不受此影响。</p>`;
  }
  const one = n => `<article class="note">
      <h4>${esc(n.title || '未命名笔记')}</h4>
      <div class="note-meta">数据归属 ${dateCn(n.note_date)} ｜ 撰写于 ${esc((n.created_at || '').slice(0, 16))}
        ｜ 来源：${n.source === 'human' ? '人工' : '模型（agent）'}${n.covered ? ' ｜ 覆盖：' + esc(n.covered.split(',').length) + ' 项发布' : ''}</div>
      <div class="note-body">${mdLite(n.body_md)}</div>
    </article>`;
  const rest = notes.slice(1);
  return one(notes[0]) + (rest.length ? `<details class="note-more"><summary>更早的 ${rest.length} 篇</summary>${rest.map(one).join('')}</details>` : '') +
    `<p class="mc-note">本层是<b>解读</b>（模型按当时数据写成，<b>只在这一层留时间戳</b>，不会随数据自动更新）；
      下方「🧭 框架条件变量体检」与「本期体检」是<b>自动判定层</b>，每天由脚本重算。两层冲突时以<b>自动层的数据</b>为准，
      解读只是"当时怎么看"的记录。</p>`;
}

/* ---------- 🏭 宏观 → 产业 传导（半接：只做方向判定，不做个股买卖） ---------- */
const IND_SIDE = { favorable: ['✅', '顺风'], unfavorable: ['❌', '逆风'], neutral: ['➖', '中性'], unknown: ['❔', '无数据'] };
function renderIndustry(d) {
  const rows = d.industries || [];
  if (!rows.length) return '<p class="empty-sm">暂未配置产业传导表（scripts/macro_industry.json）</p>';
  const body = rows.map(r => {
    let drivers = [];
    try { drivers = JSON.parse(r.drivers_json || '[]'); } catch (e) { drivers = []; }
    const dhtml = drivers.map(x => {
      const [icon, word] = IND_SIDE[x.side] || IND_SIDE.unknown;
      const cls = x.side === 'favorable' ? 'mc-up' : (x.side === 'unfavorable' ? 'mc-down' : 'mc-flat');
      return `<div class="ind-drv"><span class="${cls}">${icon} ${word}</span>
        <b>${esc(x.label)}</b> ${esc(x.value_text)}${x.rule ? ` <span class="muted">（规则 ${esc(x.rule)}）</span>` : ''}
        ${x.note ? `<div class="ind-note">${esc(x.note)}</div>` : ''}</div>`;
    }).join('');
    return `<tr>
      <td class="ind-name"><a href="/industry/${encodeURIComponent(r.industry_id)}"><b>${esc(r.name)}</b> →</a>
        <div class="ind-link">${esc(r.link)}</div></td>
      <td class="ind-state k-${esc(r.state_kind)}">${esc(r.state_text)}</td>
      <td class="ind-drvs">${dhtml}</td>
    </tr>`;
  }).join('');
  const updated = rows[0].updated_at ? rows[0].updated_at.slice(0, 16) : '—';
  return `<table class="mc-table mc-ind"><thead><tr><th>产业</th><th>宏观环境</th><th>驱动项（实测值 / 规则 / 为什么传导）</th></tr></thead>
    <tbody>${body}</tbody></table>
    <p class="mc-note">这是<b>半接</b>：只回答"现在的宏观环境对这个产业偏顺风还是逆风"——
      规则写死在 <b>scripts/macro_industry.json</b>（每个驱动项都带实测阈值，可以争论、可以改），每次同步重算，本轮更新 ${esc(updated)}。<br>
      <b>不做什么</b>：不映射到个股买卖、不给目标价、不替代产业自身的红绿灯（那在
      <a href="/industries">产业地图</a>里，按渗透率/订单/价格等行业指标判断）。宏观只回答"风向"，产业与个股要靠产业自己的证据。
      <b>共同项</b>（美债利率、北向、两融、Shibor）对多个产业同时生效，属资金面/风险偏好，不是某个产业的独有逻辑。</p>`;
}

/* ---------- 预期差时间轴（零轴居中条） ---------- */
function renderSurprise(d) {
  const rows = d.surprises || [];
  if (!rows.length) return '<p class="empty-sm">暂无已公布的社融/信贷数据</p>';
  const diffs = rows.map(r => toYuan(r.surprise)).filter(v => v != null);
  const mx = Math.max(1, Math.max.apply(null, diffs.map(Math.abs)));
  const body = rows.map(r => {
    const yuan = toYuan(r.value_num), fore = toYuan(r.fore_num), dv = toYuan(r.surprise);
    const w = Math.abs(dv || 0) / mx * 50;              // 半幅 = 50%
    const left = dv >= 0 ? 50 : 50 - w;
    const tag = /新增人民币贷款|信贷/.test(r.event) ? '信贷' : '社融';
    const tagMonth = (r.event.match(/\((一|二|三|四|五|六|七|八|九|十|十一|十二)月\)/) || [])[1] || '';
    const ref = refText(r);
    return `<div class="sr-row">
      <span class="sr-label">${dateCn(r.date).slice(5)} ${tag}${tagMonth ? '·' + tagMonth + '月' : ''}</span>
      <span class="sr-bar"><svg viewBox="0 0 100 16" preserveAspectRatio="none">
        <rect x="49.7" y="0" width="0.6" height="16" fill="var(--muted)"/>
        <rect x="${left.toFixed(1)}" y="3" width="${Math.max(0.8, w).toFixed(1)}" height="10" fill="${dv >= 0 ? 'var(--red)' : 'var(--green)'}" rx="1"/>
      </svg></span>
      <span class="sr-val">实际 <b>${fmtYuan(yuan)}</b> ／ 预期 ${fore == null ? '—' : fmtYuan(fore)}
        <span class="${dv >= 0 ? 'mc-up' : 'mc-down'}">（${dv >= 0 ? '+' : ''}${fmtYuan(dv)}）</span>
        ${ref ? `<div class="mc-ref">${ref}</div>` : ''}</span>
    </div>`;
  }).join('');
  return `<div class="sr-list">${body}</div>
    <p class="mc-note">柱子方向 = 实际减预期：<span class="mc-up">向右（红）为超预期</span>、<span class="mc-down">向左（绿）为不及预期</span>。
      社融/信贷是按月发布的<b>单月增量</b>（如 1,660.0B = 1.66 万亿），不是存量增速。
      每行小字是<b>绝对水平</b>的参照：近 12 期分位、去年同期、历年同期均值 ——
      预期差只说明"比机构猜的高还是低"，这两列才说明"这个数本身算不算弱"。</p>`;
}

/* ---------- 月度趋势 ---------- */
function seriesOf(ser, name, n) {
  const a = ser.filter(x => x.indicator === name).sort((a, b) => a.month.localeCompare(b.month));
  return a.slice(-(n || 36));
}
function renderTrend(d) {
  const ser = d.series || [];
  const sf = seriesOf(ser, '社融增量').map(x => ({ x: monthCn(x.month), y: x.value / 1e4 }));            // 亿元 → 万亿
  const cpi = seriesOf(ser, 'CPI同比'), ppi = seriesOf(ser, 'PPI同比');
  const months = cpi.map(x => x.month);
  const cpiPts = months.map((m, i) => ({ x: monthCn(m), y: cpi[i] ? cpi[i].value : null }));
  const ppiMap = {}; ppi.forEach(x => ppiMap[x.month] = x.value);
  const ppiVals = months.map(m => (m in ppiMap ? ppiMap[m] : null));
  const sc = seriesOf(ser, 'M1M2剪刀差').map(x => ({ x: monthCn(x.month), y: x.value }));
  const sfLast = sf.length ? sf[sf.length - 1] : null;
  const cpiLast = cpi.length ? cpi[cpi.length - 1] : null, ppiLast = ppi.length ? ppi[ppi.length - 1] : null;
  const scLast = sc.length ? sc[sc.length - 1] : null;
  return `<div class="mc-grid">
    <div class="mc-chart"><h4>社融增量（单月，万亿）</h4>
      ${barSVG(sf, { yfmt: v => num(v, 1), xfmt: v => v.slice(2) })}
      <p class="mc-legend">最新 ${sfLast ? sfLast.x + '：' + num(sfLast.y, 2) + ' 万亿' : '—'}；近 36 个月</p></div>
    <div class="mc-chart"><h4>CPI 与 PPI 同比（%）</h4>
      ${multiLineSVG(cpiPts, [{ values: cpiPts.map(p => p.y), color: C_MAIN }, { values: ppiVals, color: C_ALT }],
        { zero: true, yfmt: v => num(v, 1), xfmt: v => v.slice(2) })}
      <p class="mc-legend"><i style="background:${C_MAIN}"></i>CPI
        <i style="background:${C_ALT}"></i>PPI ｜ 最新
        CPI ${cpiLast ? num(cpiLast.value, 1) + '%' : '—'}、PPI ${ppiLast ? num(ppiLast.value, 1) + '%' : '—'}
        ${(cpiLast && ppiLast) ? `（PPI-CPI 剪刀差 ${num(ppiLast.value - cpiLast.value, 1)} 个百分点）` : ''}</p></div>
    <div class="mc-chart"><h4>M1-M2 剪刀差（百分点）</h4>
      ${barSVG(sc, { yfmt: v => num(v, 1), xfmt: v => v.slice(2) })}
      <p class="mc-legend">最新 ${scLast ? scLast.x + '：' + num(scLast.y, 1) + ' 百分点' : '—'}；
        负值 = M2 增长快于 M1（资金偏"淤积"）</p></div>
  </div>`;
}

/* ---------- 资金面 ---------- */
function renderFunding(d) {
  const dly = d.daily || [];
  const pick = name => dly.filter(x => x.indicator === name).slice(-250)
    .map(x => ({ x: dateCn(x.trade_date), y: x.value }));
  const sh = pick('Shibor隔夜');
  const mg = pick('两融余额').map(p => ({ x: p.x, y: p.y / 1e4 }));                     // 亿元 → 万亿
  const raw = dly.filter(x => x.indicator === '北向净买').slice(-250);
  const nm = [];                                                                        // 20 日滚动累计
  for (let i = 0; i < raw.length; i++) {
    if (i < 19) continue;
    let s = 0;
    for (let j = i - 19; j <= i; j++) s += raw[j].value || 0;
    nm.push({ x: dateCn(raw[i].trade_date), y: s });
  }
  const last = a => (a.length ? a[a.length - 1].y : null);
  return `<div class="mc-grid">
    <div class="mc-chart"><h4>Shibor 隔夜（%）</h4>${lineSVG(sh, { dot: '#79b8ff' })}
      <p class="mc-legend">最新 ${last(sh) == null ? '—' : num(last(sh), 2) + '%'} ｜ 近 ${sh.length} 个交易日</p></div>
    <div class="mc-chart"><h4>两融余额（万亿）</h4>${lineSVG(mg, { color: C_ALT, dot: C_ALT })}
      <p class="mc-legend">最新 ${last(mg) == null ? '—' : num(last(mg), 2) + ' 万亿'} ｜ 沪深两市合计（融资+融券余额）</p></div>
    <div class="mc-chart"><h4>北向资金 20 日滚动累计（亿元）</h4>${lineSVG(nm, { zero: true, color: C_MAIN, dot: '#79b8ff' })}
      <p class="mc-legend">最新 ${last(nm) == null ? '—' : num(last(nm), 0) + ' 亿'} ｜ 20 日净买入滚动求和（>0 = 净流入）</p></div>
  </div>`;
}

/* ---------- 进出口（海关口径，2026-12-08 新增）---------- */
const TRADE_DIM = { trade_mode: '贸易方式', goods: '重点商品', partner: '主要伙伴', entity: '企业类型' };
const TRADE_FLOW = { total: '', export: '出口', import: '进口' };
function renderTrade(d) {
  const t = d.trade || {}, sum = t.summary || [];
  if (!sum.length) return '<p class="empty-sm">暂无海关进出口数据（等待月度快讯入库）</p>';
  const cur = sum[0], prev = sum[1];
  // 源列为**千美元**口径（`*_usd_k`，东财 EXIT_BASE 原值）；1 亿美元 = 1e5 千美元。
  // 2026-12-08 实测：202610 出口 412,330,272.8 千美元 = 4123.3 亿美元，与人民币口径 2.79 万亿对得上。
  // 大额自动升位到万亿，避免卡片里「亿美元」折行
  const usd = v => {
    if (v == null) return '—';
    const yi = v / 1e5;
    return yi >= 1e4 ? num(yi / 1e4, 2) + ' 万亿美元' : num(yi, 1) + ' 亿美元';
  };
  const cny = v => (v == null ? '—' : (v >= 1e4 ? num(v / 1e4, 2) + ' 万亿元' : num(v, 0) + ' 亿元'));
  const pctSpan = v => (v == null ? '—'
    : `<span class="${v > 0 ? 'mc-up' : (v < 0 ? 'mc-down' : 'mc-flat')}">${v > 0 ? '+' : ''}${num(v, 1)}%</span>`);
  const bal = cur.trade_balance_usd_k, balPrev = prev ? prev.trade_balance_usd_k : null;
  const dm = (bal != null && balPrev != null) ? bal - balPrev : null;
  const cards = [
    kpiCard(`出口 · ${monthCn(cur.month)}`, usd(cur.export_usd_k),
      `同比 ${pctSpan(cur.export_yoy)} ｜ 累计 ${pctSpan(cur.export_ytd_yoy)}`),
    kpiCard(`进口 · ${monthCn(cur.month)}`, usd(cur.import_usd_k),
      `同比 ${pctSpan(cur.import_yoy)} ｜ 累计 ${pctSpan(cur.import_ytd_yoy)}`),
    kpiCard(`贸易顺差 · ${monthCn(cur.month)}`, usd(bal),
      dm == null ? '顺差 = 出口 − 进口' : `较上月 ${dm > 0 ? '+' : ''}${num(dm / 1e5, 1)} 亿美元`),
    kpiCard('累计顺差（年内）', usd((cur.export_ytd_usd_k != null && cur.import_ytd_usd_k != null)
      ? cur.export_ytd_usd_k - cur.import_ytd_usd_k : null),
      '海关口径 · 美元计价'),
  ].join('');
  const det = (t.detail || []).filter(x => x.month === cur.month);
  const rows = det.map(x => `<tr><td class="d">${esc(TRADE_DIM[x.dimension] || x.dimension)}</td>
      <td>${esc(x.item)}${TRADE_FLOW[x.flow] ? '（' + TRADE_FLOW[x.flow] + '）' : ''}</td>
      <td class="d">${x.stat_type === 'ytd' ? '累计' : '单月'}</td>
      <td class="r">${cny(x.value_cny_yi)}</td>
      <td class="r">${pctSpan(x.value_yoy)}</td>
      <td class="r">${x.qty == null ? '—' : num(x.qty, 1) + ' ' + esc(x.qty_unit || '') + (x.qty_yoy == null ? '' : '（' + (x.qty_yoy > 0 ? '+' : '') + num(x.qty_yoy, 1) + '%）')}</td></tr>`).join('');
  const table = det.length ? `<table class="mc-table" style="margin-top:10px">
      <thead><tr><th>维度</th><th>项目</th><th>口径</th><th>金额</th><th>同比</th><th>数量（同比）</th></tr></thead>
      <tbody>${rows}</tbody></table>
      <p class="mc-legend">分项为人民币计价（海关总署月度快讯）；「累计」= 年初至今，「单月」= 当月。
        美元金额源数据为海关「千美元」口径，页面已换算为亿美元。
        单月总量走海关美元口径（与市场常引的美元同比一致），两套口径不能直接相减；顺差 = 出口 − 进口。</p>`
    : '<p class="empty-sm">该月暂无分项明细</p>';
  return `<div class="mc-kpi-grid">${cards}</div>${table}`;
}

/* ---------- 未来日程 ---------- */
function renderUpcoming(d) {
  const up = d.upcoming || [];
  if (!up.length) return '<p class="empty-sm">未来 45 天内暂无已排期的发布</p>';
  return `<table class="mc-table"><thead><tr><th>日期</th><th>时间</th><th>事件</th></tr></thead><tbody>
    ${up.map(x => `<tr><td class="d">${dateCn(x.date)} ${weekCn(x.date)}</td><td class="d">${esc(x.time || '—')}</td><td>${esc(baseName(x.event))}</td></tr>`).join('')}
  </tbody></table>`;
}

async function load() {
  const r = await fetch('/api/macro');
  const d = await r.json();
  if (!d.ok) { location.href = '/login'; return; }
  const asOf = d.as_of || {};
  document.getElementById('mc-asof').textContent =
    `发布日历至 ${dateCn(asOf.cal)} ｜ 月度序列至 ${monthCn(asOf.ser)} ｜ 日频至 ${dateCn(asOf.dly)}` +
    (asOf.trd ? ` ｜ 进出口至 ${monthCn(asOf.trd)}` : '');
  document.getElementById('mc-body').innerHTML = `
    <div class="mc-panel mc-panel-regime"><h3>🧭 当前宏观定性 <span class="muted" style="font-size:12px">先看结论：短期＝框架现在处在哪一层（自动判定，变化才留档）；长期＝本轮通道的终点与终点位移（手工锚，随 SEP/FOMC 更新）</span></h3>
      ${renderRegime(d)}</div>
    <div class="mc-panel mc-panel-cycle"><h3>🌊 长波四层状态 <span class="muted" style="font-size:12px">背景层·周更｜只定方向与仓位上限，不定节奏；与上方「当前宏观定性」冲突时以当期层为准</span></h3>
      ${renderCycle(d)}</div>
    <div class="mc-panel mc-panel-cond"><h3>🩺 框架条件变量体检 <span class="muted" style="font-size:12px">7 条框架条件逐条对账（每条都在回答"什么情况下上面这个判断是错的"）+ 1 条长期锚（ℹ️ 信息行，不参与判定）</span></h3>
      ${renderFramework(d)}</div>
    <div class="mc-panel mc-panel-note" id="mc-notes"><h3>📝 解读笔记 <span class="muted" style="font-size:12px">有数据发布时才写（模型撰写，带时间戳）——每次宏观分析的结论都在这</span></h3>
      ${renderNotes(d)}</div>
    <div class="mc-panel"><h3>本期体检 <span class="muted" style="font-size:12px">近 60 天已公布的核心指标：实际 vs 市场预期，再给绝对水平的参照（分位 / 去年同期 / 历年同期均值）</span></h3>
      ${renderCheckup(d)}</div>
    <div class="mc-panel"><h3>进出口结构 <span class="muted" style="font-size:12px">海关口径｜单月总量看同比与顺差，分项看"贸易方式/重点商品"的结构变化</span></h3>
      ${renderTrade(d)}</div>
    <div class="mc-panel"><h3>🏭 宏观 → 产业 传导 <span class="muted" style="font-size:12px">半接：只判定顺风/逆风，不落到个股买卖</span></h3>
      ${renderIndustry(d)}</div>
    <div class="mc-panel"><h3>货币与资金面</h3>${renderMoney(d)}</div>
    <div class="mc-panel"><h3>预期差时间轴 <span class="muted" style="font-size:12px">最近 12 次社融 / 信贷发布</span></h3>
      ${renderSurprise(d)}</div>
    <div class="mc-panel"><h3>月度趋势 <span class="muted" style="font-size:12px">近 36 期</span></h3>${renderTrend(d)}</div>
    <div class="mc-panel"><h3>资金面 <span class="muted" style="font-size:12px">近 1 年</span></h3>${renderFunding(d)}</div>
    <div class="mc-panel"><h3>未来 45 天发布日程</h3>${renderUpcoming(d)}</div>
    <div class="mc-panel"><h3>说明</h3>
      <p class="mc-note">
        <b>数据源</b>：tushare（eco_cal 发布日历 / sf_month 社融 / cn_m 货币 / cn_cpi / cn_ppi / cn_gdp / shibor / margin 两融 / moneyflow_hsgt 北向 /
        us_tycr 美债收益率 / fx_daily 离岸人民币）+ <b>海关总署月度快讯</b>（进出口总量与分项，cn_trade_summary / cn_trade_detail）+ <b>新浪财经全球期货日线</b>（布伦特、WTI —— tushare 侧无外盘原油权限，实测 index_global 只有股指、
        fut_basic(IPE/NYMEX) 为空），经 stock-analytics 落库后由 <b>scripts/sync_macro.py</b> 每日同步到本站 D1。<br>
        <b>口径</b>：社融、信贷为按月发布的<b>单月增量</b>（如 2026-08 社融 1,660.0B = 1.66 万亿），不是存量；"预期"为发布前市场一致预期，
        两者之差即"预期差"。预期差的<b>方向</b>只说明数据比预期强或弱，不构成对指数或个股方向的判断。<br>
        <b>参照系</b>：预期差之外还有三个<b>绝对水平</b>的参照——
        <b>近 12 期分位</b>（把最近 12 次发布按数值从小到大排队，本期排第几小、处在百分之几分位；越大越强）、
        <b>去年同期</b>（同一个月跟去年同一个月比：金额口径给变化率 %，比率口径给百分点差）、
        <b>历年同期均值</b>（前 1~5 年同一月份的平均值，用来把季节性影响拆掉）。
        三条都按<b>数据月份</b>对齐（不按发布日期，发布日期每年会漂几天）；分位不足 6 期、均值不足 3 年时留空，宁缺勿假。
        <b>不做环比</b>：社融/信贷/CPI 的季节性极强（1 月总是天量、7 月总是低），跟上个月比会系统性误导，要拆季节性看"历年同期均值"。<br>
        <b>前瞻</b>：发布日历含未来已排期事件（值为空），公布后自动补上实际值；未来日程按当前已排期展示，临时调整以交易所/统计局公告为准。<br>
        <b>定位</b>：本页只摆宏观数据，不产生买卖信号；判断一律回到"聪明钱"与个股产业定位。<br>
        <b>免责</b>：数据可能存在延迟、缺失或修正，仅供研究参考，不构成投资建议。
      </p></div>`;
}

(async function () { if (await me()) await load(); })();
