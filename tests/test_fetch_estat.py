#!/usr/bin/env python3
"""scripts/fetch_estat.py の読み取り部分の検査。API は呼ばない。

    python tests/test_fetch_estat.py

e-Stat の統計表は、表ごとに年の書き方（西暦・和暦・略記）、ラベルの全角半角、
1行に年が無い単年表、といった違いがある。ここでは実際の表から写した行を使って、
それらを取り違えずに読めること、最新の表を選べることを確かめる。
"""
import sys, types
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_estat as F

# --- 年の読み取り
cases = {"昭.35(1960)":1960, "平.元(1989)":1989, "令和２年":2020, "令和元年":2019, "平成25年":2013,
         "令和6年":2024, "2023年度":2023, "平均":None, "1001":None, "飼養戸数":None, "昭和40年～令和５年":1965}
for k,v in cases.items():
    assert F.year_from_text(k)==v, (k, F.year_from_text(k), v)
# --- 表記ゆれ
assert F.norm("飼養羽数_採卵鶏（種鶏を除く。）_成鶏めす(６か月以上)")==F.norm("飼養羽数_採卵鶏(種鶏を除く)_成鶏めす（6ヶ月以上）")
assert F.norm("１戸当たり")=="1戸当たり"

class Resp:
    def __init__(s, rows): s.rows=rows
    def to_flat(s): return s.rows
class Fake:
    def __init__(s, tables, lists): s.t=tables; s.l=lists
    def get_stats_data(s, tid, **kw): return Resp(s.t[tid])
    def list_stats(s, **kw):
        key=kw.get("searchWord"); rows=s.l.get(key)
        if rows is None: raise AttributeError("'str' object has no attribute 'get'")
        start=kw.get("startPosition",1)
        return types.SimpleNamespace(tables=tuple(rows[start-1:start-1+kw.get("limit",100)]))

# 実データから写した行（CIのpeek結果）
wide_layer = [
 {'cat02':'1002','cat02_label':'飼養戸数_採卵鶏(種鶏のみの飼養者を除く。)','平成9年':'6530','平成9年_unit':'戸','平成10年':'5390','平成10年_unit':'戸','令和2年':'…','令和2年_unit':'戸','令和5年':'1690','令和5年_unit':'戸'},
 {'cat02':'1001','cat02_label':'飼養戸数','平成10年':'5840','平成10年_unit':'戸','令和5年':'1760','令和5年_unit':'戸'},
 {'cat02':'1006','cat02_label':'飼養羽数_採卵鶏（種鶏を除く。）_成鶏めす(６か月以上)','平成10年':'145299','平成10年_unit':'千羽','令和5年':'128579','令和5年_unit':'千羽'},
 {'cat02':'1008','cat02_label':'１戸当たり成鶏めす飼養羽数（採卵鶏）','平成10年':'26957','平成10年_unit':'羽','令和5年':'76082','令和5年_unit':'羽'},
]
long_layer = [
 {'cat01':'031','cat01_label':'平.2(1990)','cat02':'002','cat02_label':'飼養戸数_採卵鶏（種鶏のみの飼養者を除く）','value':'86500','unit':'戸'},
 {'cat01':'032','cat01_label':'平.3(1991)','cat02':'002','cat02_label':'飼養戸数_採卵鶏（種鶏のみの飼養者を除く）','value':'10100','unit':'戸'},
 {'cat01':'039','cat01_label':'平.10(1998)','cat02':'002','cat02_label':'飼養戸数_採卵鶏（種鶏のみの飼養者を除く）','value':'5390','unit':'戸'},
 {'cat01':'039','cat01_label':'平.10(1998)','cat02':'001','cat02_label':'飼養戸数','value':'5840','unit':'戸'},
 {'cat01':'039','cat01_label':'平.10(1998)','cat02':'003','cat02_label':'飼養戸数_種鶏のみ','value':'…','unit':'戸'},
 {'cat01':'060','cat01_label':'平.31(2019)','cat02':'002','cat02_label':'飼養戸数_採卵鶏（種鶏のみの飼養者を除く）','value':'2120','unit':'戸'},
]
shokucho = [
 {'cat01':'1004','cat01_label':'令和５年','cat02':'1005','cat02_label':'廃鶏_羽数','value':'74916','unit':'千羽'},
 {'cat01':'1005','cat01_label':'令和６年','cat02':'1005','cat02_label':'廃鶏_羽数','value':'77751','unit':'千羽'},
 {'cat01':'1005','cat01_label':'令和６年','cat02':'1006','cat02_label':'廃鶏_重量','value':'137644','unit':'t'},
 {'cat01':'1005','cat01_label':'令和６年','cat02':'1001','cat02_label':'肉用若鶏_羽数','value':'749130','unit':'千羽'},
]
pig24 = [
 {'cat01':'1001','cat01_label':'全国','cat02':'1002','cat02_label':'豚','value':'16259395','unit':'頭'},
 {'cat01':'1001','cat01_label':'全国','cat02':'1023','cat02_label':'（参考）_肉豚換算と畜頭数','value':'20743272','unit':'頭'},
 {'cat01':'1005','cat01_label':'北海道','cat02':'1002','cat02_label':'豚','value':'1407198','unit':'頭'},
]
pig23 = [{'cat01':'1001','cat01_label':'全国','cat02':'1002','cat02_label':'豚','value':'16406981','unit':'頭'}]
def T(i,stat,title,survey,opn): return {"@id":i,"STATISTICS_NAME":stat,"TITLE":{"$":title},"SURVEY_DATE":survey,"OPEN_DATE":opn}
lists = {
 "vint": [T("0001923975","畜産統計調査 確報 令和３年畜産統計","累年統計表 4 採卵鶏 飼養戸数・羽数（全国）（昭和40年～令和３年）","202102","2022-01-01"),
          T("0002115812","畜産統計調査 確報 令和５年畜産統計","累年統計表 4 採卵鶏 飼養戸数・羽数（全国）（昭和40年～令和５年）","202302","2024-01-01"),
          T("0002115813","畜産統計調査 確報 令和５年畜産統計","累年統計表 4 採卵鶏 飼養戸数・羽数（全国農業地域別）（平成29年～令和５年）","202302","2024-01-01"),
          T("0001884437","畜産統計調査 長期累年","畜産統計 採卵鶏飼養戸数･羽数累年統計 全国(昭和35年～平成31年)",0,"2020-01-01")],
 "pig": [T("0004037206","畜産物流通調査 確報 令和６年畜産物流通統計","と畜場統計調査 全国農業地域別及びと畜場区分別と畜場数及びと畜頭数","202401-202412","2026-03-31"),
         T("0002111138","畜産物流通調査 確報 令和５年畜産物流通統計","と畜場統計調査 全国農業地域別及びと畜場区分別と畜場数及びと畜頭数","202301-202312","2024-12-26")],
}
tables = {"0001884437":long_layer,"0002115812":wide_layer,"0001923975":wide_layer,"SHOKU":shokucho,"0004037206":pig24,"0002111138":pig23}
c = Fake(tables, lists)

spec = {"unit":"戸","min_year":1998,"match":["飼養戸数_採卵鶏(種鶏のみの飼養者を除く)"],"exclude":["1戸当たり"],
        "sources":[{"id":"0001884437"},
                   {"search":{"searchWord":"vint"},"title_regex":r"累年統計表.*採卵鶏.*飼養戸数・羽数\(全国\)","pick":"latest"}]}
got, used = F.fetch_series(c, "layer_farms", spec)
assert got=={1998:5390.0, 2019:2120.0, 2023:1690.0}, got
assert [u["id"] for u in used]==["0001884437","0002115812"], used   # 最新版(令和5年)を選び、地域別は除外

spec = {"unit":"千羽","labels":["廃鶏_羽数"],"sources":[{"id":"SHOKU"}]}
got,_ = F.fetch_series(c,"culled",spec); assert got=={2023:74916.0, 2024:77751.0}, got

spec = {"unit":"千頭","labels":["全国","豚"],"year_from":"table",
        "sources":[{"search":{"searchWord":"pig"},"title_regex":"と畜場区分別と畜場数及びと畜頭数","pick":"all"}]}
got,used = F.fetch_series(c,"pigs",spec)
assert got=={2023:16406.981, 2024:16259.395}, got
assert [u["id"] for u in used]==["0002111138","0004037206"]

# 0件の検索は失敗として系列単位で止まる（既存値を残す）
try:
    F.fetch_series(c,"x",{"unit":"戸","sources":[{"search":{"searchWord":"none"},"title_regex":"x","pick":"latest"}]}); assert False
except F.EstatError as e: assert "見つかりません" in str(e)
# 定義変更の段差は検知される
try:
    F.fetch_series(c,"lf",{"unit":"戸","match":["飼養戸数_採卵鶏(種鶏のみの飼養者を除く)"],"sources":[{"id":"0001884437"}]}); assert False
except F.EstatError as e: assert "跳躍" in str(e)
# 旧形式（sources なし）も動く
got,_=F.fetch_series(c,"old",{"unit":"戸","min_year":1998,"stats_data_id":"0001884437","match":["飼養戸数_採卵鶏（種鶏のみの飼養者を除く）"]})
assert got=={1998:5390.0,2019:2120.0}, got
print("fetch_estat: すべて合格")
