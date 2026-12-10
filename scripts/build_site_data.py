#!/usr/bin/env python3
"""data/*.csv と data/meta.json を結合し docs/data/data.json を生成する。

派生指標（1戸当たり飼養数、人口当たり頭数など）はここで計算する。
標準ライブラリのみで動く。

    python scripts/build_site_data.py
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from claim_calcs import check_calcs
from sync_claims import CARRYOVER, CLAIM_WATCH, STATEMENT_WATCH, read_carryover, signature

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT = ROOT / "docs" / "data" / "data.json"


#: 出典を書き留めるための列。数値ではないので時系列の読み取りからは外す。
NOTE_COLUMNS = ("source_text", "source_url", "note", "claim_id")


def read_csv(name: str) -> dict[int, dict[str, float]]:
    rows: dict[int, dict[str, float]] = {}
    with open(DATA_DIR / name, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            year = int(r.pop("year"))
            rows[year] = {
                k: float(v) for k, v in r.items()
                if v not in ("", None) and k not in NOTE_COLUMNS
            }
    return rows


def series(table: dict[int, dict[str, float]], column: str) -> list[list[float]]:
    """[[year, value], ...] 形式（年昇順、欠測年は含めない）。"""
    return [[y, table[y][column]] for y in sorted(table) if column in table[y]]


def ratio_series(
    num: dict[int, dict[str, float]], num_col: str,
    den: dict[int, dict[str, float]], den_col: str,
    scale: float = 1.0,
) -> list[list[float]]:
    out = []
    for y in sorted(num):
        if num_col in num.get(y, {}) and den_col in den.get(y, {}) and den[y][den_col]:
            out.append([y, num[y][num_col] * scale / den[y][den_col]])
    return out


def read_fte() -> dict[str, dict[int, dict[str, float]]]:
    """species -> {year: {labor_hours, headcount, fte, per_fte}}。

    FTE（フルタイム換算）= 自営農業労働時間 ÷ 2,080時間（週40時間×52週）。
    """
    path = DATA_DIR / "fte.csv"
    out: dict[str, dict[int, dict[str, float]]] = {}
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            hours = float(r["labor_hours"])
            headcount = float(r["headcount"])
            fte = hours / 2080
            out.setdefault(r["species"], {})[int(r["year"])] = {
                "labor_hours": hours,
                "headcount": headcount,
                "fte": fte,
                "per_fte": headcount / fte,
            }
    return out


def with_source(rec: dict, row: dict) -> dict:
    """出典の引用と URL、主張IDをレコードに添える（空欄なら付けない）。"""
    for key in ("source_text", "source_url", "claim_id"):
        if row.get(key):
            rec[key] = row[key].strip()
    return rec


def read_cagefree() -> dict[str, list[dict]]:
    """ケージフリー（非ケージ）飼育の推計値と、その飼養形態別内訳。

    政府統計にはケージフリーの系列が存在しないため、民間・大学の調査に
    よる推計を出典ごとにそのまま並べて持つ（どれか1つに寄せない）。
    scope は national（全国推計）か sample（調査回答内の比率）。
    """
    out: dict[str, list[dict]] = {"estimates": [], "types": []}

    est_path = DATA_DIR / "cagefree.csv"
    if est_path.exists():
        with open(est_path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rec = {
                    "source": r["source"],
                    "year": int(r["year"]),
                    "scope": r["scope"],
                    "share": float(r["share_pct"]),
                    "note": r.get("note", ""),
                }
                if r.get("cagefree_birds"):
                    rec["birds"] = int(r["cagefree_birds"])
                if r.get("total_birds"):
                    rec["total"] = int(r["total_birds"])
                out["estimates"].append(with_source(rec, r))
        out["estimates"].sort(key=lambda e: (e["source"], e["year"]))

    type_path = DATA_DIR / "cagefree_types.csv"
    if type_path.exists():
        with open(type_path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out["types"].append(with_source({
                    "source": r["source"],
                    "year": int(r["year"]),
                    "type": r["type"],
                    "birds": int(r["birds"]),
                    "farms": int(r["farms"]) if r.get("farms") else None,
                }, r))
        out["types"].sort(key=lambda t: -t["birds"])

    return out


def read_cagefree_world() -> list[dict]:
    """各国のケージフリー割合（羽数ベース）。

    出典は、鶏鳴新聞（2026年11月15日）が載せた世界鶏卵機関（WEO）の統計。各国のレポーターが
    WEO に報告した飼養システム別の羽数割合のうち「ケージ」の割合（cage_pct）を持ち、
    ケージフリーの割合は 100 − cage_pct で求める。2025年の報告がない国は2024年の値。
    WEO の年次統計は会員向けで取り直せないので、行は手で直す（data/README.md）。
    """
    path = DATA_DIR / "cagefree_world.csv"
    if not path.exists():
        return []
    out = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            cage = float(r["cage_pct"])
            if not 0 <= cage <= 100:
                raise SystemExit(f"cagefree_world.csv: {r['country']} の cage_pct が 0〜100 の外です（{cage}）")
            out.append(with_source({
                "country": r["country"],
                "code": r["code"],
                "year": int(r["year"]),
                "cage": cage,
                "share": round(100 - cage, 2),
                "source": r["source"],
            }, r))
    out.sort(key=lambda c: -c["share"])
    return out


def read_cagefree_sea() -> list[dict]:
    """東南アジア6か国の採卵鶏羽数と、企業のケージフリー宣言の数。

    この地域には羽数ベースのケージフリー割合の公表統計がないため、
    割合の代わりに「規模」と「企業の宣言」を並べる。
    出典: Welfare Matters「State of Animal Farming in Southeast Asia」(2023.6)。
    羽数は FAO(2021)、宣言数は Chicken Watch。
    """
    path = DATA_DIR / "cagefree_sea.csv"
    if not path.exists():
        return []
    out = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out.append(with_source({
                "country": r["country"],
                "code": r["code"],
                "hens": int(r["layer_hens"]),
                "commitments": int(r["commitments_total"]),
                "local": int(r["commitments_local"]),
                "intl": int(r["commitments_intl"]),
            }, r))
    out.sort(key=lambda c: -c["hens"])
    return out


def read_rows(name: str, ints=(), floats=(), bools=()) -> list[dict]:
    """図表用の小さな表をそのまま読む（列の型だけ整える）。

    値の書き換えはスプレッドシート側で行い、ここでは加工しない。
    空欄は None のまま残す（グラフ側で「データなし」として扱う）。
    """
    path = DATA_DIR / name
    if not path.exists():
        return []
    out = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rec: dict = {}
            for k, v in r.items():
                v = (v or "").strip()
                if k in bools:
                    rec[k] = v in ("1", "true", "TRUE", "yes")
                elif k in ints:
                    rec[k] = int(v) if v else None
                elif k in floats:
                    rec[k] = float(v) if v else None
                else:
                    rec[k] = v
            out.append(rec)
    return out


def read_sow_cycle() -> dict[str, float]:
    """母豚の繁殖サイクルのパラメータ（広岡 2018 のベース条件）。

    生涯タイムラインの図は、ここの値から組み立てる。淘汰日齢は同論文の
    式(1) D_c = 初回交配日齢 + 妊娠期間 + (繁殖サイクル数 - 1) × 分娩間隔
    + 授乳期間 で計算する。
    """
    path = DATA_DIR / "sow_cycle.csv"
    if not path.exists():
        return {}
    out: dict[str, float] = {}
    src = ""
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out[r["parameter"]] = float(r["value"])
            src = src or r.get("source_url", "")
    if src:
        out["source_url"] = src
    if out:
        out["cull_age_days"] = (
            out["first_mating_age_days"] + out["gestation_days"]
            + (out["breeding_cycles"] - 1) * out["farrowing_interval_days"]
            + out["lactation_days"]
        )
    return out


def check_bindings() -> dict[str, str]:
    """主張が述べている数値を、実データと突き合わせる。食い違う主張のIDと理由を返す。

    統計値は e-Stat API から毎月取り直すので、ボランティアが確認したあとで値が改定
    されたり、新しい年が加わってサイトの表示が次の年に進んだりする。そのとき
    「確認済み」のマークが別の数字に付いたまま残らないよう、data/claim_bindings.csv に
    「この主張は、どのCSVのどの値のことか」を書いておき、ここで照らし合わせる。

      key     行を1つに決める条件（例: year=2024、species=layer;year=2022）
      column  値の列
      value   主張が述べている値（CSVと同じ単位）
      latest  1 なら「その系列の最新年の値」として述べている主張。
              より新しい年がCSVに入ったら、サイトの表示が変わるので食い違いとする
    """
    path = DATA_DIR / "claim_bindings.csv"
    if not path.exists():
        return {}
    tables: dict[str, list[dict]] = {}
    stale: dict[str, str] = {}
    with open(path, newline="", encoding="utf-8") as f:
        bindings = list(csv.DictReader(f))
    for b in bindings:
        cid = b["claim_id"]
        if cid in stale:
            continue
        name = b["file"]
        if name not in tables:
            with open(DATA_DIR / name, newline="", encoding="utf-8") as f:
                tables[name] = list(csv.DictReader(f))
        cond = dict(kv.split("=", 1) for kv in b["key"].split(";") if kv)
        col = b["column"]
        hits = [r for r in tables[name] if all(r.get(k, "") == v for k, v in cond.items())]
        actual = _parse_number(hits[0].get(col)) if len(hits) == 1 else None
        want = float(b["value"])
        label = "・".join(cond.values())
        if actual is None:
            stale[cid] = f"データに {label} の値がありません（{name} の {col}）"
        elif abs(actual - want) > 1e-6 * max(1.0, abs(want)):
            stale[cid] = (f"データが更新されています（{label}: 台帳の値 {want:g} → 現在 {actual:g}）。"
                          "主張を直して確認し直す必要があります")
        elif b.get("latest", "").strip() == "1" and "year" in cond:
            others = {k: v for k, v in cond.items() if k != "year"}
            years = [int(r["year"]) for r in tables[name]
                     if all(r.get(k, "") == v for k, v in others.items())
                     and _parse_number(r.get(col)) is not None]
            if years and max(years) > int(cond["year"]):
                stale[cid] = (f"より新しい {max(years)} 年のデータが入っています（主張は {cond['year']} 年の値）。"
                              "主張を直して確認し直す必要があります")
    return stale


def _parse_number(raw: object) -> float | None:
    try:
        return float(str(raw).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def still_valid(status_row: dict, definition: dict, watch: list[str]) -> bool:
    """チェックが今の文面に対するものか。

    data/*_status.csv の sig は、そのチェックが対象にした文面の指紋（sync_claims.py が書く）。
    台帳の文面をあとから直した場合、次の書き出しまでは古いチェックがファイルに残るので、
    ここで今の文面の指紋と比べ、違えば未確認として扱う。sig の無い古いファイルはそのまま通す。
    """
    sig = status_row.get("sig")
    if not sig:
        return True
    now = signature(definition, watch)
    # 引き継ぎ（check_carryover.csv）: リンクだけ替えて値は変わらない、と人が判断したもの
    key = definition.get("claim_id") or definition.get("statement_id")
    return sig == now or (key, sig, now) in read_carryover()


def carryover_notes() -> dict[tuple[str, str], str]:
    """引き継いだチェックに添える説明。（ID, 今の文面の指紋）→ 説明。"""
    if not CARRYOVER.exists():
        return {}
    with open(CARRYOVER, newline="", encoding="utf-8") as f:
        return {(r["id"], r["to_sig"]): r["note"] for r in csv.DictReader(f) if r.get("note")}


def read_claims() -> dict[str, dict]:
    """主張の台帳と、人による確認の状態。

    1行は1つの主張と1つの出典。kind が「計算」の主張は derived_from に材料を持つ。
    サイトの文末マーク（人が確認済みか）とその吹き出しに使う。確認状態は
    sync_claims.py export-status がシートから写した data/claim_status.csv による。
    氏名は持たない。
    """
    status: dict[str, dict] = {}
    status_path = DATA_DIR / "claim_status.csv"
    if status_path.exists():
        with open(status_path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                status[r["claim_id"]] = r
    titles: dict[str, str] = {}
    sources_path = DATA_DIR / "sources.csv"
    if sources_path.exists():
        with open(sources_path, newline="", encoding="utf-8") as f:
            titles = {r["source_id"]: r["title"] for r in csv.DictReader(f)}
    stale = check_bindings()
    notes = carryover_notes()
    out: dict[str, dict] = {}
    with open(DATA_DIR / "claims.csv", newline="", encoding="utf-8") as f:
        definitions = list(csv.DictReader(f))
    # 計算の主張は、材料の値から機械で計算し直す（scripts/claim_calcs.py）。
    # 人のチェックは見ず、「計算が合っていて、材料がすべて確認済み」なら確認済みとする
    # （材料の確認はサイト側 docs/app.js がたどる）
    calcs = check_calcs({r["claim_id"]: r for r in definitions})
    for r in definitions:
        st = status.get(r["claim_id"], {})
        rec = {"claim": r["claim"], "kind": r.get("kind") or "事実",
               "checked": st.get("checked", "").upper() == "TRUE"
                          and still_valid(st, r, CLAIM_WATCH)}
        if r["claim_id"] in stale:
            # 実データと食い違う主張は、シートにチェックがあっても確認済みとして扱わない
            rec["checked"] = False
            rec["stale"] = stale[r["claim_id"]]
            # GitHub Actions のログで目に付くようにする
            print(f"::warning::主張 {r['claim_id']} は実データと食い違うため未確認として扱います: "
                  f"{stale[r['claim_id']]}")
        if r.get("source_url"):
            rec["source_url"] = r["source_url"].strip()
        if titles.get(r.get("source_id", "")):
            rec["source_title"] = titles[r["source_id"]]
        if r.get("location") and rec["kind"] == "事実":
            rec["location"] = r["location"]
        if (r.get("derived_from") or "").split():
            rec["derived_from"] = r["derived_from"].split()
        if r["claim_id"] in calcs:
            rec["calc"] = calcs[r["claim_id"]]
            if not rec["calc"]["ok"]:
                print(f"::warning::主張 {r['claim_id']} は{rec['calc']['note']}")
        if rec["checked"] and st.get("checked_on"):
            rec["checked_on"] = st["checked_on"]
        # 確認したときの資料と今のリンク先が違う場合は、そのことを吹き出しに出す
        note = notes.get((r["claim_id"], signature(r, CLAIM_WATCH)))
        if rec["checked"] and note:
            rec["note"] = note
        out[r["claim_id"]] = rec
    return out


def read_statements() -> dict[str, dict]:
    """サイトの記述（文末マーク1つ）ごとの、人による確認の状態。

    記述の一覧は data/statements.csv（scripts/extract_statements.mjs がサイトから作る）、
    確認状態は sync_claims.py export-status がシートの statement タブから写した
    data/statement_status.csv による。2026年12月から、マークの色には使っていない
    （緑になる条件は、含まれる主張すべてが確認済みであること。docs/app.js を参照）。
    """
    status: dict[str, dict] = {}
    status_path = DATA_DIR / "statement_status.csv"
    if status_path.exists():
        with open(status_path, newline="", encoding="utf-8") as f:
            status = {r["statement_id"]: r for r in csv.DictReader(f)}
    out: dict[str, dict] = {}
    path = DATA_DIR / "statements.csv"
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            st = status.get(r["statement_id"], {})
            rec = {"checked": st.get("checked", "").upper() == "TRUE"
                              and still_valid(st, r, STATEMENT_WATCH)}
            if rec["checked"] and st.get("checked_on"):
                rec["checked_on"] = st["checked_on"]
            out[r["statement_id"]] = rec
    return out


def total_series(table: dict[int, dict[str, float]]) -> list[list[float]]:
    """犬猫殺処分の合計系列。total 列があればそれを、無ければ dogs+cats を使う。"""
    out = []
    for y in sorted(table):
        row = table[y]
        if "total" in row:
            out.append([y, row["total"]])
        elif "dogs" in row or "cats" in row:
            out.append([y, row.get("dogs", 0) + row.get("cats", 0)])
    return out


def main() -> None:
    livestock = read_csv("livestock.csv")
    slaughter = read_csv("slaughter.csv")
    population = read_csv("population.csv")
    euthanasia = read_csv("euthanasia.csv")
    meta = json.loads((DATA_DIR / "meta.json").read_text(encoding="utf-8"))

    data = {
        "meta": meta,
        # 飼養数（千羽・千頭・千人）
        "inventory": {
            "layers": series(livestock, "layers_thousand"),
            "broilers": series(livestock, "broilers_thousand"),
            "pigs": series(livestock, "pigs_thousand"),
            "sows": series(livestock, "sows_thousand"),
            "population": series(population, "population_thousand"),
        },
        # 年間屠殺数（千羽・千頭）
        "slaughter": {
            "broilers": series(slaughter, "broilers_slaughtered_thousand"),
            "layers_culled": series(slaughter, "layers_culled_thousand"),
            "pigs": series(slaughter, "pigs_slaughtered_thousand"),
        },
        # 犬猫の殺処分数（実数・頭）— 環境省。合計と、判明している年の犬・猫内訳
        "euthanasia": {
            "total": total_series(euthanasia),
            "dogs": series(euthanasia, "dogs"),
            "cats": series(euthanasia, "cats"),
        },
        # 1戸（経営体）当たり飼養数（羽・頭）
        "per_farm": {
            "layers": ratio_series(livestock, "layers_thousand", livestock, "layer_farms", 1000),
            "broilers": ratio_series(livestock, "broilers_thousand", livestock, "broiler_farms", 1000),
            "pigs": ratio_series(livestock, "pigs_thousand", livestock, "pig_farms", 1000),
        },
        # 飼養戸数
        "farms": {
            "layers": series(livestock, "layer_farms"),
            "broilers": series(livestock, "broiler_farms"),
            "pigs": series(livestock, "pig_farms"),
        },
        # 労働力（FTE）当たり飼養頭数・羽数 — 農業経営統計調査「営農類型別経営統計」
        "fte": read_fte(),
        # ケージフリー（非ケージ）飼育の割合 — 政府統計に系列がないため民間・大学の推計
        "cagefree": read_cagefree(),
        # 各国のケージフリー割合 — Our World in Data（CC BY）。日本のみ ARC 調査
        "cagefree_world": read_cagefree_world(),
        # アジア各国のケージフリー率 — GCAW の集計（日本の値は国内調査と食い違う）
        "cagefree_asia": read_rows("cagefree_asia.csv", floats=("share_pct",)),
        # 母豚の繁殖サイクル — 広岡（2018）のシミュレーションモデルのベース条件
        "sow_cycle": read_sow_cycle(),
        # 1羽当たり飼養面積（実面積比の図）
        "space_per_hen": read_rows(
            "space_per_hen.csv",
            floats=("cm2", "width_cm", "height_cm"), bools=("outline",)),
        # 鶏が動作に使う床面積の平均 — Mench & Blatchford (2014)
        "space_needs": read_rows("space_needs.csv", ints=("cm2",)),
        # ケージフリーへの移行で減る痛みの時間 — Welfare Footprint Institute
        "pain_hours": read_rows(
            "pain_hours.csv", ints=("vs_conventional", "vs_enriched", "reduction_pct"),
            floats=("conventional", "furnished", "aviary")),
        # 成長の遅い品種に替えると減る痛みの時間（ブロイラー） — Welfare Footprint Institute
        "broiler_pain": read_rows(
            "broiler_pain.csv", floats=("fast", "slower"), ints=("reduction_pct",)),
        # ブロイラーの飼養密度
        "broiler_density": read_rows("broiler_density.csv", floats=("kg_per_m2", "birds_per_m2")),
        # 一生の年表（採卵鶏・ブロイラー）
        "hen_timeline": read_rows("hen_timeline.csv", ints=("day",)),
        "broiler_timeline": read_rows("broiler_timeline.csv", ints=("day",)),
        "broiler_growth": read_rows("broiler_growth.csv", ints=("day", "body_weight_g", "strain")),
        # 主張の台帳と人による確認の状態（文末のマーク用）
        "claims": read_claims(),
        "statements": read_statements(),
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    n = sum(len(v) for group in data.values() if isinstance(group, dict)
            for v in group.values() if isinstance(v, list))
    print(f"docs/data/data.json を生成しました（{n} データ点）")


if __name__ == "__main__":
    main()
