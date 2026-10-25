// 离线内存模拟；不会导入 D1 桥接或访问网络。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {webcrypto, randomUUID} from 'node:crypto';

let derivations = 0;
const crypto = {
  randomUUID,
  getRandomValues: a => webcrypto.getRandomValues(a),
  subtle: {
    importKey: (...a) => webcrypto.subtle.importKey(...a),
    deriveBits: (...a) => { derivations++; return webcrypto.subtle.deriveBits(...a); }
  }
};
const context = {crypto, TextEncoder, Response, Request, URL, Headers, btoa, atob, console};
vm.createContext(context);
const source = fs.readFileSync('worker_src/_worker.js', 'utf8').replace('export default {', 'const worker = {');
vm.runInContext(source + '\nglobalThis.h = {worker, hashPass, apiLogin, changeMyPassword, adminResetPass, adminCreateUser, adminToggleUser, apiMacro, serveStatic, reserveLogin};', context);
const h = context.h;
class MemoryDB {
  constructor(users = []) { this.users = users; this.rate = new Map(); this.sessions = []; this.sql = []; this.blocks = []; this.modules = []; }
  prepare(sql) {
    const db = this;
    return {args:[], bind(...args) { this.args = args; return this; },
      async first() { return db.query(sql, this.args, 'first'); },
      async all() { return {results:db.query(sql, this.args, 'all')}; },
      async run() { return db.query(sql, this.args, 'run'); },
      sql};
  }
  async batch(statements) { return Promise.all(statements.map(s => s.run())); }
  query(sql, a, method) {
    this.sql.push({sql, args:a});
    if (sql.startsWith('INSERT OR IGNORE INTO login_rate_limits')) {
      if (!this.rate.has(a[0])) this.rate.set(a[0], {attempts:0, window_start:a[1]});
      return {};
    }
    if (sql.startsWith('UPDATE login_rate_limits\n')) {
      const r = this.rate.get(a[3]);
      if (r.window_start > a[4] && r.attempts >= 8) return null;
      r.attempts = r.window_start <= a[0] ? 1 : r.attempts + 1;
      if (r.window_start <= a[1]) r.window_start = a[2];
      return {...r};
    }
    if (sql.startsWith('SELECT attempts, window_start')) return {...this.rate.get(a[0])};
    if (sql.startsWith('UPDATE login_rate_limits SET attempts = 0')) {
      const r = this.rate.get(a[0]); if (r.window_start === a[1]) r.attempts = 0; return {};
    }
    if (sql.startsWith('SELECT * FROM users WHERE username')) return this.users.find(u => u.username === a[0] && u.active) || null;
    if (sql.startsWith('SELECT id FROM users WHERE username')) return this.users.find(u => u.username === a[0]) || null;
    if (sql.startsWith('SELECT * FROM users WHERE id') || sql.startsWith('SELECT id, role FROM users')) return this.users.find(u => u.id === a[0]) || null;
    if (sql.startsWith('UPDATE users SET password_hash')) { this.users.find(u => u.id === a[2]).password_hash = a[0]; return {}; }
    if (sql.startsWith('UPDATE users SET active')) { const u = this.users.find(u => u.id === a[1]); u.active = 1 - u.active; return {}; }
    if (sql.startsWith('INSERT INTO users')) {
      const id = this.users.length + 1; this.users.push({id, username:a[0], password_hash:a[1], role:a[2], active:1}); return {meta:{last_row_id:id}};
    }
    if (sql.startsWith('DELETE FROM sessions WHERE user_id')) { this.sessions = this.sessions.filter(s => s.user_id !== a[0]); return {}; }
    if (sql.startsWith('DELETE FROM sessions WHERE expires_at')) { this.sessions = this.sessions.filter(s => s.expires_at >= a[0]); return {}; }
    if (sql.startsWith('INSERT INTO sessions')) { this.sessions.push({token:a[0], user_id:a[1], expires_at:a[2]}); return {}; }
    if (sql.includes('FROM sessions s JOIN users')) { const s = this.sessions.find(s => s.token === a[0]); const u = s && this.users.find(u => u.id === s.user_id); return u ? {...s,...u,user_id:u.id}: null; }
    if (sql.includes('FROM stocks WHERE code =')) return {code:a[0], name:'test'};
    if (sql.includes('FROM stock_modules m')) return this.modules;
    if (sql.includes('FROM module_blocks WHERE')) { assert.ok(a.length <= 100); return this.blocks.filter(b => a.includes(b.module_id)); }
    if (sql.includes('FROM industries ORDER')) return [{id:'a',name:'产业',stage:'grow'}];
    if (sql.includes('SELECT DISTINCT il.line_id')) return [{line_id:'a',code:'600001.SH',name:'公司'}];
    if (method === 'all') return [];
    if (sql.includes('MAX(date)')) return {};
    throw new Error('Unmocked SQL: ' + sql);
  }
}
const request = (body, ip='test') => new Request('https://site/api/login', {method:'POST', headers:{'Content-Type':'application/json','CF-Connecting-IP':ip},body:JSON.stringify(body)});
const password_hash = await h.hashPass('secret');
const guest = {id:1,username:'guest',role:'guest',active:1,password_hash};
const admin = {id:2,username:'admin',role:'admin',active:1,password_hash};
const db = new MemoryDB([guest, admin]); const env = {DB:db};
// 并发 64 个失败请求，只有 8 个允许进入 PBKDF2。
let before = derivations;
const failed = await Promise.all(Array.from({length:64}, () => h.apiLogin(request({username:'guest',password:'wrong'}),env)));
assert.equal(derivations-before, 8); assert.equal(db.rate.get('test').attempts,8);
const bodies = await Promise.all(failed.map(r=>r.json()));
assert.deepEqual(bodies.slice(0,8).map(d=>d.remaining),[7,6,5,4,3,2,1,0]);
assert.equal(failed.filter(r=>r.status===429).length,57);
assert.ok(bodies[7].unlock_at);
before = derivations;
assert.equal((await h.apiLogin(request({username:'admin',password:'secret'}),env)).status,429);
assert.equal(derivations,before);
assert.equal((await h.apiLogin(request({username:'guest',password:'secret'},'success'),env)).status,200);
assert.equal(db.rate.get('success').attempts,0);
assert.equal((await h.apiLogin(request({username:'Guest',password:'secret'},'case'),env)).status,401);
assert.ok(!db.sql.some(q=>q.sql.includes("role = 'guest' AND active")));
db.rate.get('test').window_start -= 3600001;
assert.equal((await h.apiLogin(request({username:'guest',password:'secret'}),env)).status,200);
// 所有输入类型错误均 400，不预占或做密码计算。
for (const body of [null,[],{username:1,password:'x'},{username:'x',password:{}},{passphrase:'secret'}]) {
  assert.equal((await h.worker.fetch(request(body),env)).status,400);
}
const oldName = guest.username;
await h.changeMyPassword(request({current:'secret',next:'new-secret'}),env,{userId:1});
assert.equal(guest.username,oldName); assert.notEqual(guest.password_hash,password_hash);
assert.ok(!db.sql.some(q=>q.sql.startsWith('UPDATE users SET username')));
assert.equal((await h.apiLogin(request({username:'guest',password:'new-secret'},'new'),env)).status,200);
await h.adminResetPass(request({passphrase:'reset-secret'}),env,1); assert.equal(guest.username,oldName);
await h.adminCreateUser(request({passphrase:'new-user'}),env);
assert.equal(db.users.at(-1).username,'new-user');
assert.equal((await h.apiLogin(request({username:'new-user',password:'new-user'},'create'),env)).status,200);
db.sessions.push({user_id:1,expires_at:'9999'}); await h.adminToggleUser(null,env,1);
assert.equal(guest.active,0); assert.ok(!db.sessions.some(s=>s.user_id===1));
db.sessions.push({user_id:999,expires_at:'2000'});
await h.apiLogin(request({username:'admin',password:'secret'},'expiry'),env);
assert.ok(!db.sessions.some(s=>s.user_id===999));
const miss = await h.apiMacro(env); const count = db.sql.length;
const hit = await h.apiMacro(env); assert.equal(miss.headers.get('cache'),'miss'); assert.equal(hit.headers.get('cache'),'hit'); assert.equal(db.sql.length,count);
assert.deepEqual(await miss.json(),await hit.json());
vm.runInContext('macroCache.fetched_at -= 3600001',context);
assert.equal((await h.apiMacro(env)).headers.get('cache'),'miss');
// 缓存不能绕过鉴权。
assert.equal((await h.worker.fetch(new Request('https://site/api/macro'),env)).status,401);
// 205 个模块分成 100/100/5；坏块 warning，其余内容正常返回。
db.modules = Array.from({length:205},(_,i)=>({id:i+1}));
db.blocks = [{id:1,module_id:1,block_type:'text',data_json:'{"text":"ok"}',sort_order:0},{id:2,module_id:1,block_type:'text',data_json:'bad',sort_order:1}];
const token = db.sessions.find(s=>s.user_id===2).token;
const detail = await h.worker.fetch(new Request('https://site/api/stocks-detail?code=600001.SH',{headers:{Cookie:'stocks_auth='+token}}),env);
const data = await detail.json(); assert.equal(data.modules.length,205); assert.equal(data.warnings.length,1); assert.equal(data.modules[0].blocks.length,1);
const overview = await h.worker.fetch(new Request('https://site/api/industries/overview',{headers:{Cookie:'stocks_auth='+token}}),env);
assert.equal((await overview.json()).industries[0].members[0].name,'公司');
for (const [path, body] of [['/api/me/password',{current:[],next:'abc'}],['/api/admin/users',{passphrase:42}],['/api/admin/users/1/reset',{passphrase:null}]]) {
  const response = await h.worker.fetch(new Request('https://site'+path,{method:'POST',headers:{Cookie:'stocks_auth='+token,'Content-Type':'application/json'},body:JSON.stringify(body)}),env);
  assert.equal(response.status,400);
}
// 实际 HTML 模板经 Worker 处理后只有统一表单，表单脚本可解析。
const assets = {ASSETS:{fetch:async url=>new Response(fs.readFileSync('web/'+new URL(url).pathname.split('/').pop(),'utf8'))}};
const html = await (await h.serveStatic('https://site/login.html',assets)).text();
assert.ok(html.includes('id="username"')); assert.ok(html.includes('id="password"')); assert.ok(!html.includes('guest-form')); assert.ok(!html.includes('logoClicks')); assert.ok(html.includes('d.remaining')); assert.ok(html.includes('d.unlock_at'));
for (const m of html.matchAll(/<script>([\s\S]*?)<\/script>/g)) new vm.Script(m[1]);
const adminHtml = await (await h.serveStatic('https://site/admin.html',assets)).text(); assert.ok(adminHtml.includes('建议告知游客首次登录后修改密码'));
// TOC 使用实际文件中的 esc 与 tocHtml，避免启动页面 IIFE。
const article = fs.readFileSync('web/assets/article.js','utf8');
const articleContext = {}; vm.createContext(articleContext);
for (const name of ['esc','tocHtml']) {
  const start = article.indexOf('function '+name+'('); const end = article.indexOf('\n}',start)+2;
  vm.runInContext(article.slice(start,end),articleContext);
}
const toc = articleContext.tocHtml(Array.from({length:3},()=>({level:2,id:'x" onclick="alert(1)',text:'<img src=x onerror=alert(1)>&"'})));
assert.ok(!toc.includes('<img')); assert.ok(toc.includes('&lt;img')); assert.ok(!toc.includes('href="#x" onclick='));
console.log('PASS: 并发限流、窗口重置、成功清零、admin限流、精确查找、输入校验、改密/重置不改用户名、创建游客、停用清会话、过期清理、缓存及鉴权、模块分批/坏块、产业汇总、登录HTML、TOC转义');
