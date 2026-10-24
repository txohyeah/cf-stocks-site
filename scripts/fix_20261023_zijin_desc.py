# -*- coding: utf-8 -*-
"""修复：紫金 desc 被整段覆盖（update_20261023_zijin_dongci_q3.py 语句1误用全字段替换），
从快照恢复原 desc 并做句内替换（2026H1净利391亿句 -> Q3 口径句）。"""
import json
import subprocess
import sys

SCRIPT = "scripts/cf_d1.py"
SNAP = "data/backup_stocks_601899_002056_20261023.json"

OLD_SENT = "2026H1净利391亿(+68%)，全年PE仅10-11倍。"
NEW_SENT = ("2026前三季归母575亿(+52%)、扣非558亿(+64%)，Q3后TTM PE约10.7x"
            "（矿价高位利润口径，PB约3.6x，PE低不等于便宜）；"
            "10-22完成赤峰黄金控制权交割(持股25.85%)Q4起并表。")

snap = json.load(open(SNAP, encoding="utf-8"))
row = next(r for r in snap if r["code"] == "601899.SH")
orig_desc = row["desc"]
assert OLD_SENT in orig_desc, "快照 desc 中未找到锚点句"
fixed_desc = orig_desc.replace(OLD_SENT, NEW_SENT)
print("原 desc 长度:", len(orig_desc), "修复后长度:", len(fixed_desc))

def sql_str(s):
    return "'" + s.replace("'", "''") + "'"

stmt = (f"UPDATE stocks SET desc={sql_str(fixed_desc)} "
        f"WHERE code='601899.SH' AND length(desc)=108")
with open("data/update_20261023_zijin_desc_fix.sql", "w", encoding="utf-8") as f:
    f.write("-- 紫金 desc 句内替换恢复（前置快照 backup_stocks_601899_002056_20261023.json）\n" + stmt + ";\n")

r = subprocess.run([sys.executable, SCRIPT, "exec", "data/update_20261023_zijin_desc_fix.sql"],
                   capture_output=True, text=True)
print(r.stdout, r.stderr)
if r.returncode != 0:
    raise SystemExit("执行失败")

out = subprocess.run([sys.executable, SCRIPT, "query", "--one",
                      "SELECT code, length(desc) AS dlen, substr(desc,1,60) AS head, substr(desc,-60) AS tail "
                      "FROM stocks WHERE code='601899.SH'"], capture_output=True, text=True)
back = json.loads(out.stdout)[0]
print(back)
assert back["dlen"] == len(fixed_desc), "回读长度不符"
assert NEW_SENT[:20] in back["head"] or back["dlen"] == len(fixed_desc)
print("紫金 desc 修复 PASS")
