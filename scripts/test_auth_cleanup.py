# 离线测试：仅抽取纯函数，使用本地 SQLite，不执行备份/导出脚本入口。
import ast, pathlib, sqlite3, json, hashlib, re, os, datetime, glob, tempfile, argparse, sys

def helpers(path):
    tree=ast.parse(pathlib.Path(path).read_text())
    selected=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.ClassDef)) or isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in {'CONTENT_COLUMNS','FIN_SKIP','FIN_PERIODS','FIN_LABELS','NO_WHERE_DELETE'} for t in n.targets)]
    ns=globals().copy();exec(compile(ast.Module(body=selected,type_ignores=[]),path,'exec'),ns);return ns

c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;c.executescript(pathlib.Path('schema.sql').read_text())
def query(db,sql):
    try:
        cur=c.execute(sql); rows=[dict(r) for r in cur.fetchall()] if cur.description else []
        return True,rows,{'columns':[v[0] for v in cur.description] if cur.description else []},None
    except Exception as e: return False,None,None,str(e)
e=helpers('scripts/export_site.py');e.update(execute_sql=query,INSERT_BATCH=800)
stocks=[{'code':'600001.SH','industryRoles':[{'id':'a','position':'leader','weight':'primary','lineCat':'mainline','segment':'A','note':"a'b"}]}]
e['load_stocks']=lambda:stocks
e['load_industries']=lambda:[{'id':'a','trackIndicators':[{'indicator':'key','red':'bad','yellow':'mid','green':'good'}]}]
for key,build in [('industry_lines','build_industry_lines'),('tracking_rules','build_tracking_rules')]:
    built=e[build](); stmts,_,_=e['emit'](key,'stock_code, '+', '.join(e['CONTENT_COLUMNS'][key]),built,'test',per_code_delete=True)
    for stmt in stmts:c.executescript(stmt)
    state=e['d1_state'](None);assert not e['pick'](built,state[key],False),(key,built,state)
    if key=='industry_lines':c.execute("UPDATE industry_lines SET segment='B'")
    else:c.execute("UPDATE tracking_rules SET red='sad'")
    assert e['pick'](built,e['d1_state'](None)[key],False)
    old=stocks[0]['industryRoles'];stocks[0]['industryRoles']=[]
    empty=e[build]();assert e['pick'](empty,e['d1_state'](None)[key],False)
    stmts,_,_=e['emit'](key,'stock_code, '+', '.join(e['CONTENT_COLUMNS'][key]),empty,'empty',per_code_delete=True)
    for stmt in stmts:c.executescript(stmt)
    assert c.execute(f'SELECT COUNT(*) FROM {key}').fetchone()[0]==0
    stocks[0]['industryRoles']=old
# 财务模块 hash 与 D1 一致，JSON 键次序/空格无影响，同长度内容变化可检出。
analytics=sqlite3.connect(':memory:');analytics.executescript('CREATE TABLE income (ts_code,end_date,report_type,n_income_attr_p,basic_eps,total_revenue); CREATE TABLE fina_indicator(ts_code,end_date,roe);CREATE TABLE cashflow(ts_code,end_date,report_type,n_cashflow_act);')
analytics.execute("INSERT INTO income VALUES ('600001.SH','20241231','1',10000000,1.25,100000000)")
fin=e['build_finance_modules'](analytics.cursor());c.executescript(fin['600001.SH'][1]+fin['600001.SH'][2]);assert not e['pick'](fin,e['d1_state'](None)['finance'],False)
raw=c.execute('SELECT data_json FROM module_blocks').fetchone()[0];c.execute('UPDATE module_blocks SET data_json=?',(json.dumps(json.loads(raw),sort_keys=True),));assert not e['pick'](fin,e['d1_state'](None)['finance'],False)
c.execute("UPDATE module_blocks SET data_json=replace(data_json,'1.25','1.26')");assert e['pick'](fin,e['d1_state'](None)['finance'],False)
analytics.execute('DELETE FROM income');empty=e['build_finance_modules'](analytics.cursor());assert empty['600001.SH'][1:]==('','');assert e['pick'](empty,e['d1_state'](None)['finance'],False)
# 实际限流 SQL 从 Worker 提取，验证 SQLite 条件更新与 RETURNING。
worker=pathlib.Path('worker_src/_worker.js').read_text();sql=re.search(r'prepare\(`(UPDATE login_rate_limits[\s\S]*?RETURNING attempts, window_start)`\)',worker)[1]
c.execute("INSERT INTO login_rate_limits VALUES('ip',0,1000)")
for n in range(1,9):assert c.execute(sql,(-3599000,-3599000,1000,'ip',-3599000)).fetchone()['attempts']==n
assert c.execute(sql,(-3599000,-3599000,1000,'ip',-3599000)).fetchone() is None
assert c.execute(sql,(1001,1001,3601001,'ip',1001)).fetchone()['attempts']==1
# 备份只抽取纯 helper，用本地模拟库；不执行脚本入口、不连接 D1。
b=helpers('scripts/backup_d1.py');b.update(execute_sql=query,TABLES=['users','sessions','stock_modules','module_blocks','login_rate_limits'])
c.execute("INSERT INTO users(username,password_hash,role,created_at,updated_at) VALUES('admin','hash','admin','now','now')")
with tempfile.TemporaryDirectory() as temp:
    path=os.path.join(temp,'backup.sql');expected=b['write_sql'](path,None);assert b['restore_check'](path,expected)[0]
    try:b['write_sql'](path,None);raise AssertionError('覆盖备份')
    except FileExistsError:pass
    text=pathlib.Path(path).read_text();pathlib.Path(path).write_text(text.replace("'hash'","'xxxx'"));assert not b['restore_check'](path,expected)[0]
    pathlib.Path(path).write_text('bad sql');assert not b['restore_check'](path,expected)[0]
# 迁移前备份兼容性，及清理只保留 admin。
c.execute('ALTER TABLE users RENAME COLUMN password_hash TO passphrase_hash')
with tempfile.TemporaryDirectory() as temp:
    path=os.path.join(temp,'old.sql');expected=b['write_sql'](path,None);assert b['restore_check'](path,expected)[0]
c.execute("INSERT INTO users(username,passphrase_hash,role,created_at,updated_at) VALUES('guest','hash','guest','now','now')")
c.execute("INSERT INTO sessions VALUES('admin-token',1,'9999','now')");c.execute("INSERT INTO sessions VALUES('guest-token',2,'9999','now')")
c.executescript(pathlib.Path('scripts/migrations/20261025_cleanup_guests.sql').read_text());c.executescript(pathlib.Path('scripts/migrations/20261025_auth_rate_limit.sql').read_text());assert c.execute('SELECT COUNT(*) FROM users').fetchone()[0]==1;assert c.execute('SELECT token FROM sessions').fetchone()[0]=='admin-token'
# 格式拒绝应先于任何 cf_d1 调用。
a=helpers('scripts/add_stock.py')
class NoOnline:
    def find_db(self):raise AssertionError('不允许访问线上')
a['cf_d1']=NoOnline()
for code in ["600001.SH' OR 1=1--",'600001','１２３４５６.SH','60000.SH','600001.XX','../x']:
    try:a['validate_code'](code);raise AssertionError(code)
    except SystemExit:pass
    try:a['check_codes'](code);raise AssertionError(code)
    except SystemExit:pass
assert a['validate_code']('600001.SH')=='600001.SH'
# add_stock 的绑定执行和留档得到相同数据，特殊字符不能变成 SQL。
from types import SimpleNamespace
args=SimpleNamespace(code='600002.SH', name="x'); DROP TABLE users;--?{}", sector='sector',
    category='core', subtype='', tags='tag', desc="a'b", pe=1.5, pe_date='2026-10-25',
    buy_range='[1,2]', buy_range_type='pe', tracked=1, added_at='now',
    line=["line:leader:primary:seg:a'b"], line_cat=['mainline'], rule=['d:i:r:y:g'])
statements,_,_=a['build_statements'](args)
for sql,params in statements:
    assert args.name not in sql
    c.execute(sql,params)
assert c.execute('SELECT name FROM stocks WHERE code=?',(args.code,)).fetchone()[0]==args.name
assert c.execute('SELECT COUNT(*) FROM users').fetchone()[0]==1
with sqlite3.connect(':memory:') as archive:
    archive.executescript(pathlib.Path('schema.sql').read_text())
    for sql in a['build_sql'](args)[0]:archive.execute(sql)
    assert archive.execute('SELECT name FROM stocks').fetchone()[0]==args.name
# D1 桥接参数仅检查请求载荷，禁用真实网络。
bridge=helpers('scripts/cf_d1.py'); calls=[]
bridge.update(ACCOUNT_ID='offline',call=lambda *args:(calls.append(args) or {'success':True,'result':[{'results':[],'meta':{}}]}))
bridge['execute_sql']({'uuid':'offline'},'SELECT ?',[args.name])
assert calls[-1][2]=={'sql':'SELECT ?','params':[args.name]}
bridge['execute_sql']({'uuid':'offline'},'SELECT 1')
assert calls[-1][2]=={'sql':'SELECT 1'}
print('PASS: SQLite实际预占SQL、内容hash同数量同长度变更、JSON规范化、空集合清理、备份内容/损坏/不覆盖/旧schema兼容、清理保留admin、格式拒绝先于D1')
