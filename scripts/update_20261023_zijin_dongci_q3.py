# -*- coding: utf-8 -*-
"""2026-10-23 紫金矿业/横店东磁三季报修订：
1. pe_current 刷新（TTM 归母含 20260930 期）：紫金 12.45→10.72、东磁 17.94→16.35，pe_date→20261023
2. desc 更新：东磁 Q3 全量口径（扣非背离/少数股东摆动/现金流-80.7%/不接刀纪律）；紫金 H1 过时句换 Q3 口径
前置快照：data/backup_stocks_601899_002056_20261023.json
SQL 留档：data/update_20261023_zijin_dongci_q3.sql
"""
import json
import subprocess
import sys

SCRIPT = "scripts/cf_d1.py"
CODES = ("601899.SH", "002056.SZ")

ZIJIN_DESC_OLD = "2026H1净利391亿(+68%)，全年PE仅10-11倍。"
ZIJIN_DESC_NEW = ("2026前三季归母575亿(+52%)、扣非558亿(+64%)，Q3后TTM PE约10.7x"
                  "（矿价高位利润口径，PB约3.6x，PE低不等于便宜）；"
                  "10-22完成赤峰黄金控制权交割(持股25.85%)Q4起并表。")

DONGBACK_DESC_NEW = (
    "前瞻卡位（SST + AI 服务器电感双卡位）：全球铁氧体磁材出货量第一（29 万吨产能、材料体系最全）。"
    "2026 前三季营收 182.9 亿(+4.2%)、归母 13.33 亿(-8.2%)、扣非 11.60 亿(-20.9%)——扣非背离 2.5 倍"
    "（约 1.7 亿非经常垫高归母）；少数股东损益 +3.56→-0.91 亿异向摆动，集团净利总额实际 -31.3%，"
    "经营实质弱于报表（baolei 检查15 已固化该失真模式）。Q3 单季归母 3.85 亿(-11.1%、环比 -31.5%)弱于季节性；"
    "H1 汇兑损失 5.78 亿后 Q3 单季财务费用收敛至 0.35 亿。"
    "结构：光伏毛利率逐季下滑（Q3 累计 14.5%、单季约 12%）是主要拖累（海外收入占 47%）；"
    "亮点：器件收入 H1 8.06 亿(+86.5%)——一体成型/铜铁共烧电感卡位 AI 服务器 GPU/CPU 供电"
    "（单机用量 8-10 倍、价值量 5-15 倍），已规模化应用、兑现中，Q3 分板块数据待业绩说明会；"
    "锂电毛利率 H1 跳升至 20.1%（储能驱动）；SST 已配套头部客户但 2026 难形成实质体量，属 2028 年免费期权。"
    "风险：存货 65.2 亿(+31% 高位)、短期借款 8.1→42.3 亿、经营现金流 5.77 亿(-80.7%)、Q3 单季 -1.5 亿转负"
    "（异常传染三连，baolei 深度评级高）。"
    "PE TTM 16.3x、股息率约 4.6%；分批建仓区 17.5-21 元，现价 17.40 贴带下沿——"
    "但扣非 -20.9% 且单季环比恶化中=利润加速恶化期不接刀，等器件兑现/光伏止跌/现金流回正三验证。"
)


def run(*args):
    r = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout)
        print(r.stderr)
        raise SystemExit(f"FAIL: {args}")
    return r.stdout.strip()


def q(sql):
    out = run("query", "--one", sql)
    return json.loads(out)


# ---------- 1. 前置快照 ----------
rows = q(f"SELECT * FROM stocks WHERE code IN ('601899.SH','002056.SZ')")
with open("data/backup_stocks_601899_002056_20261023.json", "w", encoding="utf-8") as f:
    json.dump(rows, f, ensure_ascii=False, indent=1)
print(f"快照 {len(rows)} 行 -> data/backup_stocks_601899_002056_20261023.json")

# ---------- 2. 生成 SQL ----------
def sql_str(s):
    return "'" + s.replace("'", "''") + "'"

stmts = []
stmts.append(
    f"UPDATE stocks SET pe_current=10.72, pe_date='20261023', desc={sql_str(ZIJIN_DESC_NEW)} "
    f"WHERE code='601899.SH' AND instr(desc, {sql_str('2026H1净利391亿(+68%)')}) > 0"
)
stmts.append(
    f"UPDATE stocks SET pe_current=16.35, pe_date='20261023', desc={sql_str(DONGBACK_DESC_NEW)} "
    f"WHERE code='002056.SZ'"
)
sql_text = "-- 2026-10-23 紫金/东磁三季报修订（pe_current TTM 刷新 + desc Q3 口径）\n" + ";\n".join(stmts) + ";\n"
with open("data/update_20261023_zijin_dongci_q3.sql", "w", encoding="utf-8") as f:
    f.write(sql_text)
print("SQL 留档 -> data/update_20261023_zijin_dongci_q3.sql")

# ---------- 3. 执行 ----------
print(run("exec", "data/update_20261023_zijin_dongci_q3.sql"))

# ---------- 4. 回读 ----------
back = q("SELECT code, pe_current, pe_date, substr(desc,1,80) AS head, length(desc) AS dlen "
         "FROM stocks WHERE code IN ('601899.SH','002056.SZ')")
for r in back:
    print(r["code"], "pe_current:", r["pe_current"], "pe_date:", r["pe_date"],
          "desc_len:", r["dlen"], "| head:", r["head"])
assert back[0]["pe_current"] in (10.72, 16.35) and back[1]["pe_current"] in (10.72, 16.35), "pe_current 回读不符"
assert all(r["pe_date"] == "20261023" for r in back), "pe_date 回读不符"
print("回读断言 PASS")
