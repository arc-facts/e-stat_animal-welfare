"""計算の主張（kind が「計算」）を、材料の主張の値から機械で計算し直して確かめる。

人が確かめるのは、出典のある「事実」の主張だけにする。計算の主張は、
  1. 材料の主張がすべて人に確認されていて、
  2. ここに書いた式で材料の値から計算し直した結果が、主張の文面どおりである
とき、確認済みとして扱う（1 はサイト側 docs/app.js が、2 はこのファイルが見る）。

材料の値の取り方は2つ。
  B(主張ID, 列名)   data/claim_bindings.csv でその主張に結び付けてある値。
                    実データと食い違えば build_site_data.py の check_bindings が先に止める。
  T(主張ID, "文字")  材料の主張の文面に、その文字がそのまま書かれていること。値は文字から読む。
                    「日本97.8%」のように前後に字を付けてもよい（値は文字の中の最後の数）。

計算は分数（Fraction）で行い、四捨五入は fmt() でまとめて行う。浮動小数点の誤差で
末尾の桁がずれないようにするため。

新しい計算の主張を足したら、ここに式を足す。式の無い計算の主張は、これまでどおり
人のチェック（claim タブ）を見る。
"""
from __future__ import annotations

import csv
import re
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

TSUBO_M2 = Fraction(400, 121)   # 1坪＝400/121 m²
FTE_HOURS = 2080                # 1FTE＝年間2,080時間


def B(claim_id: str, column: str) -> tuple:
    return ("bind", claim_id, column)


def T(claim_id: str, literal: str) -> tuple:
    return ("text", claim_id, literal)


def fmt(x: Fraction, digits: int = 0, comma: bool = False) -> str:
    """四捨五入して文字にする。comma=True なら3桁ごとにカンマ。"""
    q = Decimal(1).scaleb(-digits)
    d = (Decimal(x.numerator) / Decimal(x.denominator)).quantize(q, rounding=ROUND_HALF_UP)
    return f"{d:,}" if comma else f"{d}"


def _number(literal: str) -> Fraction:
    """文字の中の最後の数を読む。「2,313」なら 2313、「日本97.8%」なら 97.8。"""
    return Fraction(re.findall(r"\d[\d,]*(?:\.\d+)?", literal)[-1].replace(",", ""))


def _cage_free(cage: Fraction) -> str:
    """100%からケージの割合を引いた値。小数は表にある桁のまま（末尾の0は付けない）。"""
    d = Decimal(100) - Decimal(cage.numerator) / Decimal(cage.denominator)
    return f"{d.normalize():f}"


def _per_fte(cid: str, old: str, new: str, ratio: str) -> dict:
    """1FTE当たりの頭数・羽数。材料は cid+a（2022年）、cid+b（2010年の労働時間）、cid+c（2010年の頭数・羽数）。

    old・new・ratio は主張の文面にある文字（例: 「2010年348頭」「2022年495頭」「（1.4倍）」）。
    """
    unit = old[-1]
    def per(head, hours):
        return head / (hours / FTE_HOURS)
    return {
        "inputs": {
            "head": B(cid + "a", "headcount"), "hours": B(cid + "a", "labor_hours"),
            "head0": B(cid + "c", "headcount"), "hours0": B(cid + "b", "labor_hours"),
        },
        "outputs": [
            (old, lambda v: "2010年" + fmt(per(v["head0"], v["hours0"]), 0, True) + unit),
            (new, lambda v: "2022年" + fmt(per(v["head"], v["hours"]), 0, True) + unit),
            (ratio, lambda v: "（" + fmt(per(v["head"], v["hours"]) / per(v["head0"], v["hours0"]), 1) + "倍）"),
        ],
    }


def _cull_age(v: dict) -> Fraction:
    """広岡(2018)の式(1)：初回交配＋妊娠＋（繁殖サイクル−1）×分娩間隔＋授乳。"""
    return v["mating"] + v["gestation"] + (v["cycles"] - 1) * v["interval"] + v["lactation"]


# 主張ID → 材料（inputs）と、主張の文面に書かれているはずの結果（outputs）。
# outputs は（文面にある文字, 式）。式が文字を返せばその文字と一致すること、
# 真偽を返せば真であることを確かめる。
CALCS: dict[str, dict] = {
    # 処理数の合計と、人口に対する倍率
    "c101": {
        "inputs": {
            "broilers": B("c102", "broilers_slaughtered_thousand"),
            "layers": B("c103", "layers_culled_thousand"),
            "pigs": B("c105", "pigs_slaughtered_thousand"),
            "pop": B("c114", "population_thousand"),
        },
        "outputs": [
            ("約8.4億", lambda v: "約" + fmt((v["broilers"] + v["layers"] + v["pigs"]) / 100000, 1) + "億"),
            ("約6.8倍", lambda v: "約" + fmt((v["broilers"] + v["layers"] + v["pigs"]) / v["pop"], 1) + "倍"),
        ],
    },
    # 採卵鶏とブロイラーの飼養羽数と、人口に対する倍率
    "c111": {
        "inputs": {
            "layers": B("c112", "layers_thousand"),
            "broilers": B("c115", "broilers_thousand"),
            "pop": B("c114", "population_thousand"),
        },
        "outputs": [
            ("それぞれ1億羽を超え", lambda v: v["layers"] > 100000 and v["broilers"] > 100000),
            ("人口の2倍以上", lambda v: (v["layers"] + v["broilers"]) / v["pop"] >= 2),
        ],
    },
    # 1戸当たりの飼養数
    "c121": {
        "inputs": {
            "birds": B("c112", "layers_thousand"), "farms": B("c121a", "layer_farms"),
            "birds0": B("c121b", "layers_thousand"), "farms0": B("c121b", "layer_farms"),
        },
        "outputs": [
            ("79,103羽", lambda v: fmt(v["birds"] * 1000 / v["farms"], 0, True) + "羽"),
            ("2.9倍", lambda v: fmt((v["birds"] / v["farms"]) / (v["birds0"] / v["farms0"]), 1) + "倍"),
        ],
    },
    "c122": {
        "inputs": {
            "birds": B("c115", "broilers_thousand"), "farms": B("c115", "broiler_farms"),
            "birds0": B("c122b", "broilers_thousand"), "farms0": B("c122b", "broiler_farms"),
        },
        "outputs": [
            ("70,663羽", lambda v: fmt(v["birds"] * 1000 / v["farms"], 0, True) + "羽"),
            ("79.2倍", lambda v: fmt((v["birds"] / v["farms"]) / (v["birds0"] / v["farms0"]), 1) + "倍"),
        ],
    },
    "c123": {
        "inputs": {
            "pigs": B("c123a", "pigs_thousand"), "farms": B("c123a", "pig_farms"),
            "pigs0": B("c123b", "pigs_thousand"), "farms0": B("c123b", "pig_farms"),
        },
        "outputs": [
            ("2,811頭", lambda v: fmt(v["pigs"] * 1000 / v["farms"], 0, True) + "頭"),
            ("1171.1倍", lambda v: fmt((v["pigs"] / v["farms"]) / (v["pigs0"] / v["farms0"]), 1) + "倍"),
        ],
    },
    # 1FTE（年間2,080時間）当たりの飼養数
    "c131": {
        "inputs": {
            "head": B("c131a", "headcount"), "hours": B("c131a", "labor_hours"),
            "head0": B("c131b", "headcount"), "hours0": B("c131b", "labor_hours"),
        },
        "outputs": [
            ("2010年4,449羽", lambda v: "2010年" + fmt(v["head0"] / (v["hours0"] / FTE_HOURS), 0, True) + "羽"),
            ("2022年9,276羽", lambda v: "2022年" + fmt(v["head"] / (v["hours"] / FTE_HOURS), 0, True) + "羽"),
            ("2.1倍", lambda v: fmt((v["head"] / v["hours"]) / (v["head0"] / v["hours0"]), 1) + "倍"),
        ],
    },
    # 減る痛みの時間を、1日16時間として日数に直す
    "c255": {
        "inputs": {
            "disabling": T("c217", "275"), "hurtful": T("c217", "2,313"), "annoying": T("c217", "4,645"),
            "awake": T("c254", "16"),
        },
        "outputs": [
            ("Disabling は約17日分", lambda v: "Disabling は約" + fmt(v["disabling"] / v["awake"]) + "日分"),
            ("Hurtful は約145日分", lambda v: "Hurtful は約" + fmt(v["hurtful"] / v["awake"]) + "日分"),
            ("Annoying は約290日分", lambda v: "Annoying は約" + fmt(v["annoying"] / v["awake"]) + "日分"),
        ],
    },
    # 痛みの時間の推計が置いている産卵期間（サイクル70週−産卵開始20週齢）
    "c287": {
        "inputs": {"cycle": T("c286", "70週"), "onset": T("c286", "20週齢"), "awake": T("c254", "16")},
        "outputs": [
            ("50週", lambda v: fmt(v["cycle"] - v["onset"]) + "週"),
            ("350日", lambda v: fmt((v["cycle"] - v["onset"]) * 7) + "日"),
            ("5,600時間", lambda v: fmt((v["cycle"] - v["onset"]) * 7 * v["awake"], comma=True) + "時間"),
        ],
    },
    # 母豚の淘汰日齢（広岡 2018 の式(1)）と、妊娠・授乳の日数
    # 1FTE当たりの飼養数（採卵養鶏以外）。2010年は労働時間と頭数・羽数が別の表にある
    "c134": _per_fte("c134", "2010年82,319羽", "2022年99,898羽", "（1.2倍）"),
    "c135": _per_fte("c135", "2010年348頭", "2022年495頭", "（1.4倍）"),
    "c136": _per_fte("c136", "2010年14頭", "2022年18頭", "（1.3倍）"),
    "c137": _per_fte("c137", "2010年53頭", "2022年67頭", "（1.3倍）"),
    # 母豚の淘汰日齢を年に直し、最長寿命と比べる
    "c314": {
        "inputs": {
            "mating": T("c301b", "240"),
            "gestation": T("c301", "114"), "lactation": T("c301", "21"),
            "interval": T("c301", "159"), "cycles": T("c301", "6"),
            "max": T("c313", "27"),
        },
        "outputs": [
            ("1,170日齢", lambda v: fmt(_cull_age(v), 0, True) + "日齢"),
            ("約3.2年", lambda v: "約" + fmt(_cull_age(v) / 365, 1) + "年"),
            ("27年", lambda v: fmt(v["max"]) + "年"),
            ("約12%", lambda v: "約" + fmt(_cull_age(v) / 365 / v["max"] * 100) + "%"),
        ],
    },
    "c302": {
        "inputs": {
            "mating": T("c301b", "240"),
            "gestation": T("c301", "114"), "lactation": T("c301", "21"),
            "interval": T("c301", "159"), "cycles": T("c301", "6"),
        },
        "outputs": [
            ("1,170日齢", lambda v: fmt(v["mating"] + v["gestation"] + (v["cycles"] - 1) * v["interval"]
                                        + v["lactation"], 0, True) + "日齢"),
            ("930日", lambda v: fmt(v["gestation"] + (v["cycles"] - 1) * v["interval"] + v["lactation"]) + "日"),
            ("810日", lambda v: fmt(v["cycles"] * (v["gestation"] + v["lactation"])) + "日"),
            ("（87%）", lambda v: "（" + fmt(v["cycles"] * (v["gestation"] + v["lactation"]) * 100
                                           / (v["gestation"] + (v["cycles"] - 1) * v["interval"]
                                              + v["lactation"])) + "%）"),
        ],
    },
    # 坪当たりの値を 1m² 当たりに直す
    # 各国のケージフリーの割合（100%−ケージの割合）。材料は鶏鳴新聞が載せた WEO の表の値
    "c280": {
        "inputs": {"jp": T("c275", "日本97.8%"), "kr": T("c275", "韓国90.6%"), "ind": T("c275", "インド100%")},
        "outputs": [
            ("日本は2.2%", lambda v: "日本は" + _cage_free(v["jp"]) + "%"),
            ("韓国は9.4%", lambda v: "韓国は" + _cage_free(v["kr"]) + "%"),
            ("インドは0%", lambda v: "インドは" + _cage_free(v["ind"]) + "%"),
            ("約4.3倍", lambda v: "約" + fmt((100 - v["kr"]) / (100 - v["jp"]), 1) + "倍"),
        ],
    },
    "c281": {
        "inputs": {
            "at": T("c273", "オーストリア0%"), "se": T("c273", "スウェーデン0.5%"), "de": T("c273", "ドイツ3.1%"),
            "ch": T("c274", "スイス0%"), "no": T("c274", "ノルウェー3.4%"),
        },
        "outputs": [
            ("オーストリア100%", lambda v: "オーストリア" + _cage_free(v["at"]) + "%"),
            ("スイス100%", lambda v: "スイス" + _cage_free(v["ch"]) + "%"),
            ("スウェーデン99.5%", lambda v: "スウェーデン" + _cage_free(v["se"]) + "%"),
            ("ドイツ96.9%", lambda v: "ドイツ" + _cage_free(v["de"]) + "%"),
            ("ノルウェー96.6%", lambda v: "ノルウェー" + _cage_free(v["no"]) + "%"),
        ],
    },
    "c282": {
        "inputs": {"us": T("c276", "米国56%")},
        "outputs": [("44%", lambda v: _cage_free(v["us"]) + "%")],
    },
    "c285": {
        "inputs": {"jp": T("c284", "96.6%")},
        "outputs": [("3.4%", lambda v: _cage_free(v["jp"]) + "%")],
    },
    "c404b": {
        "inputs": {
            "birds": T("c404", "52.55"), "birds_max": T("c404", "75"),
            "kg": T("c404", "154.30"), "kg_max": T("c404", "195"),
        },
        "outputs": [
            ("平均15.90羽", lambda v: "平均" + fmt(v["birds"] / TSUBO_M2, 2) + "羽"),
            ("46.68kg", lambda v: fmt(v["kg"] / TSUBO_M2, 2) + "kg"),
            ("最大22.69羽", lambda v: "最大" + fmt(v["birds_max"] / TSUBO_M2, 2) + "羽"),
            ("58.99kg", lambda v: fmt(v["kg_max"] / TSUBO_M2, 2) + "kg"),
        ],
    },
}


def _bindings() -> dict[tuple[str, str], Fraction]:
    path = DATA_DIR / "claim_bindings.csv"
    out: dict[tuple[str, str], Fraction] = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out.setdefault((r["claim_id"], r["column"]), Fraction(r["value"]))
    return out


def check_calcs(claims: dict[str, dict]) -> dict[str, dict]:
    """式のある計算の主張を計算し直す。主張ID → {"ok": 真偽, "note": 合わない理由}。

    claims は data/claims.csv の行（claim_id → 行）。
    """
    bound = _bindings()
    result: dict[str, dict] = {}
    for cid, spec in CALCS.items():
        row = claims.get(cid)
        if row is None:
            continue
        materials = (row.get("derived_from") or "").split()
        problems: list[str] = []
        values: dict[str, Fraction] = {}
        for name, (how, src, arg) in spec["inputs"].items():
            if src not in materials:
                problems.append(f"材料の {src} が derived_from にありません")
                continue
            if how == "bind":
                if (src, arg) not in bound:
                    problems.append(f"{src} に結び付けた値（{arg}）がありません")
                    continue
                values[name] = bound[(src, arg)]
            else:
                if src not in claims or arg not in claims[src]["claim"]:
                    problems.append(f"材料の {src} の文面に「{arg}」がありません")
                    continue
                values[name] = _number(arg)
        if not problems:
            for literal, expr in spec["outputs"]:
                got = expr(values)
                if literal not in row["claim"]:
                    problems.append(f"主張の文面に「{literal}」がありません")
                elif got is False:
                    problems.append(f"「{literal}」が成り立ちません")
                elif got is not True and got != literal:
                    problems.append(f"計算し直すと「{got}」になります（主張は「{literal}」）")
        result[cid] = {"ok": not problems}
        if problems:
            result[cid]["note"] = "機械の計算と合いません: " + "、".join(problems)
    return result


if __name__ == "__main__":
    with open(DATA_DIR / "claims.csv", newline="", encoding="utf-8") as f:
        rows = {r["claim_id"]: r for r in csv.DictReader(f)}
    res = check_calcs(rows)
    for cid, r in res.items():
        print(cid, "OK" if r["ok"] else r["note"])
    missing = [c for c, r in rows.items() if r.get("kind") == "計算" and c not in CALCS]
    if missing:
        print("式の無い計算の主張:", " ".join(missing))
    raise SystemExit(0 if all(r["ok"] for r in res.values()) and not missing else 1)
