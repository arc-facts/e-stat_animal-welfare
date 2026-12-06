#!/usr/bin/env python3
"""Our World in Data（OWID）の Charts API から、各国のケージフリー割合を取り直す。

    python scripts/fetch_owid.py            # 取得して CSV を更新
    python scripts/fetch_owid.py --dry-run  # 取得して差を表示するだけ

取るのはグラフ「Share of egg-laying hens in cage-free systems」のデータ。
    https://ourworldindata.org/grapher/eggs-cage-free
Charts API は、グラフのアドレスに .csv / .metadata.json を付けるだけで使え、キーは要らない。
    https://docs.owid.io/projects/etl/api/

書き出すもの:
    data/owid_cagefree.csv        OWID の全系列（国・年・割合）。取得したそのままの値
    data/owid_cagefree_meta.json  OWID 側の更新日・次回更新予定・出典の表記
    data/cagefree_world.csv       source が owid の行だけ、year と share_pct を最新年の値に直す

cagefree_world.csv の source が owid でない行（日本＝ARC の調査、韓国＝検疫本部、
イギリス＝Defra から計算）には触れない。国名（日本語）や出典の説明も書き換えない。
OWID に新しい国が加わったときは、警告を出すだけで行は足さない（国名と出典の説明は人が書く）。

値が変わると、その値に結び付けた主張（data/claim_bindings.csv）は build_site_data.py が
未確認として扱う。主張の文を直して確かめ直すまで、確認済みのマークは付かない。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CHART = "https://ourworldindata.org/grapher/eggs-cage-free"
CSV_URL = CHART + ".csv?v=1&csvType=full&useColumnShortNames=true"
META_URL = CHART + ".metadata.json?v=1&csvType=full&useColumnShortNames=true"
VALUE = "share_of_hens_cage_free"
UA = "e-stat-animal-welfare-site/1.0 (python-urllib)"

SERIES_OUT = DATA / "owid_cagefree.csv"
META_OUT = DATA / "owid_cagefree_meta.json"
WORLD = DATA / "cagefree_world.csv"


def get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as res:
        return res.read().decode("utf-8")


def fmt(value: float) -> str:
    """サイトで使う桁（小数第1位）にそろえる。100.0 は 100 と書く。"""
    return f"{round(value, 1):g}"


def fetch() -> tuple[list[dict], dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(get(CSV_URL))):
        raw = (r.get(VALUE) or "").strip()
        if not raw or not r.get("code"):
            continue          # 値の無い行と、国コードの無い集計行は使わない
        rows.append({"entity": r["entity"], "code": r["code"],
                     "year": int(r["year"]), "share_pct": raw})
    if len(rows) < 100:
        raise ValueError(f"行が少なすぎる（{len(rows)} 行）。応答の形が変わった可能性がある")
    rows.sort(key=lambda r: (r["entity"], r["year"]))

    meta = json.loads(get(META_URL))
    col = next(iter(meta.get("columns", {}).values()), {})
    kept = {
        "chart": CHART,
        "title": meta.get("chart", {}).get("title", ""),
        "citation": col.get("citationShort", ""),
        "last_updated": col.get("lastUpdated", ""),
        "next_update": col.get("nextUpdate", ""),
        "timespan": col.get("timespan", ""),
        "processing": col.get("descriptionProcessing", ""),
    }                         # 取得日は入れない（毎回差分になるため）
    return rows, kept


def update_world(latest: dict[str, dict], dry_run: bool) -> int:
    with open(WORLD, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        world = list(reader)
    changed = 0
    seen = {r["code"] for r in world}     # 別の出典で載せている国（イギリスなど）も「行がある」と数える
    for r in world:
        if r["source"] != "owid":
            continue
        new = latest.get(r["code"])
        if new is None:
            print(f"::warning::{r['country']}（{r['code']}）が OWID のデータに無い。行はそのまま残す")
            continue
        year, share = str(new["year"]), fmt(float(new["share_pct"]))
        if (r["year"], r["share_pct"]) != (year, share):
            print(f"  {r['country']}（{r['code']}）: {r['year']}年 {r['share_pct']}% → {year}年 {share}%")
            r["year"], r["share_pct"] = year, share
            changed += 1
    for code, new in sorted(latest.items()):
        if code not in seen:
            print(f"::warning::OWID に {new['entity']}（{code}）があるが、cagefree_world.csv に行が無い。"
                  "載せるなら国名と出典の説明を付けて行を足す")
    if changed and not dry_run:
        with open(WORLD, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
            w.writeheader()
            w.writerows(world)
    return changed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="取得して差を表示するだけで、何も書き換えない")
    args = ap.parse_args()

    try:
        rows, meta = fetch()
    except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError) as e:
        print(f"OWID からの取得に失敗: {e}", file=sys.stderr)
        return 1

    latest: dict[str, dict] = {}
    for r in rows:
        if r["code"] not in latest or r["year"] > latest[r["code"]]["year"]:
            latest[r["code"]] = r
    print(f"OWID: {len(rows)} 行・{len(latest)} か国。"
          f"OWID 側の更新日 {meta['last_updated']}、次回更新予定 {meta['next_update']}")

    changed = update_world(latest, args.dry_run)
    print(f"cagefree_world.csv: {changed} 行が変わ{'る' if args.dry_run else 'った'}")
    if args.dry_run:
        return 0

    with open(SERIES_OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["entity", "code", "year", "share_pct"], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    META_OUT.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{SERIES_OUT.name}・{META_OUT.name} を書き出した")
    return 0


if __name__ == "__main__":
    sys.exit(main())
