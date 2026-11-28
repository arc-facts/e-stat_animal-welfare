#!/usr/bin/env python3
"""e-Stat API から畜産・人口の時系列を取得し data/*.csv を更新する。

使い方:
    ESTAT_APP_ID=xxxx python scripts/fetch_estat.py            # 全系列を更新
    ESTAT_APP_ID=xxxx python scripts/fetch_estat.py --dry-run  # 取得して現在のCSVとの差だけを表示
    ESTAT_APP_ID=xxxx python scripts/fetch_estat.py --only pigs_thousand
    ESTAT_APP_ID=xxxx python scripts/fetch_estat.py --discover # 統計表の候補を表示

e-Stat API の利用登録（無料）: https://www.e-stat.go.jp/api/
取得対象の統計表・系列は config/tables.toml で定義する。

1つの系列は、複数の統計表（sources）を重ねて作る。e-Stat の統計表は
  - 長期累年表        … 過去のある年で更新が止まっている（IDは固定）
  - 確報の累年統計表  … 毎年の確報ごとに新しいIDで出し直される
  - 各年の確報の表    … 1年分（または数年分）だけを持ち、毎年増える
という形で提供されており、IDを1つ固定するだけではいずれ古くなる。
そこで後ろの2種類は検索条件と題名で指定し、実行のたびに最新の表を探す。
sources は書いた順に重ね、同じ年の値は後ろの表（新しい公表）で上書きする。

方針: 取得できた系列だけ CSV に反映し、失敗した系列は既存値を残す。
1系列でも失敗があれば終了コード 1（CI で気付けるように）。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import tomllib
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from pyestat import EstatClient, EstatError

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG = ROOT / "config" / "tables.toml"

YEAR_RE = re.compile(r"(?<!\d)(19|20)\d{2}(?!\d)")
ERA_BASE = {"明治": 1867, "大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018,
            "昭": 1925, "平": 1988, "令": 2018}
# 「令和6年」「平成元年」のほか、累年表の「昭.35」「平.元」のような略記も読む。
# 略記は1文字なので、「平均」などを年と読み違えないよう「.」が続くものに限る。
WAREKI_RE = re.compile(r"(明治|大正|昭和|平成|令和)\s*(元|\d{1,2})\s*年|(昭|平|令)\.\s*(元|\d{1,2})(?!\d)")

# e-Stat の単位表記 → 目標単位（千羽・千頭・千人・戸）への換算係数
UNIT_SCALE = {
    ("羽", "千羽"): 0.001,
    ("千羽", "千羽"): 1,
    ("百羽", "千羽"): 0.1,
    ("万羽", "千羽"): 10,
    ("頭", "千頭"): 0.001,
    ("千頭", "千頭"): 1,
    ("万頭", "千頭"): 10,
    ("人", "千人"): 0.001,
    ("千人", "千人"): 1,
    ("万人", "千人"): 10,
    ("戸", "戸"): 1,
    ("千戸", "戸"): 1000,
}

# pyestat の変換方式。既定の "auto" は表によって年や地域を列に展開する（横持ちにする）ため、
# 表ごとに行の形が変わる。"heuristic" はどの表も「1行＝1つの値」の縦持ちで返す。
DEFAULT_RULE = "heuristic"

# sources の各要素が、系列の定義から引き継ぐ項目
SOURCE_KEYS = ("match", "exclude", "labels", "title_regex", "title_exclude",
               "select", "year_from", "rule")


def load_config() -> dict:
    with open(CONFIG, "rb") as f:
        return tomllib.load(f)


def norm(text: object) -> str:
    """表記ゆれを吸収する。同じ項目でも公表年によって「６か月」「6ヶ月」、
    「（種鶏を除く）」「(種鶏を除く。)」のように全角・半角や句点が変わるため、
    題名や行ラベルを条件と比べる前にそろえる。"""
    t = unicodedata.normalize("NFKC", str(text))
    t = re.sub(r"(\d)\s*[ヶヵケカか]\s*月", r"\1か月", t)
    t = t.replace("。", "")
    return re.sub(r"\s+", " ", t).strip()


def year_from_text(text: object) -> int | None:
    """文字列から西暦年を読む。西暦が書かれていればそれを、無ければ和暦を換算する。"""
    t = norm(text)
    m = YEAR_RE.search(t)
    if m:
        return int(m.group(0))
    m = WAREKI_RE.search(t)
    if m:
        era, n = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return ERA_BASE[era] + (1 if n == "元" else int(n))
    return None


def is_year_column(key: str) -> bool:
    """横持ちの表（年が列になっている表）の年の列か。"""
    if key.endswith(("_label", "_code", "_unit", "_granularity")):
        return False
    return year_from_text(key) is not None


def row_text(flat_row: dict) -> str:
    """行のコードとラベルを連結した、条件照合用の文字列。値・単位・年の列は含めない。"""
    parts = []
    for key, val in flat_row.items():
        if key in ("value", "unit") or key.endswith("_unit") or is_year_column(key):
            continue
        parts.append(str(val))
    return norm(" ".join(parts))


def row_label_text(flat_row: dict) -> str:
    """--peek 表示用。行の全ラベル・コードをそのまま連結する。"""
    return " ".join(str(v) for k, v in flat_row.items() if k not in ("value", "unit"))


def row_labels(flat_row: dict) -> set[str]:
    return {norm(v) for k, v in flat_row.items() if k.endswith("_label")}


def extract_year(flat_row: dict) -> int | None:
    """行のラベルから年を読む。コード（"2001" のような分類番号）は年と紛れるので見ない。"""
    for key, val in flat_row.items():
        if key.endswith("_label"):
            y = year_from_text(val)
            if y is not None:
                return y
    for key, val in flat_row.items():
        if "time" in key.lower() and not key.endswith(("_code", "_granularity")):
            y = year_from_text(val)
            if y is not None:
                return y
    return None


def iter_points(flat_row: dict):
    """1行から (年 or None, 値, 単位) を取り出す。
    縦持ちの表は1件、横持ちの表（年が列）は年の数だけ返す。"""
    if "value" in flat_row:
        yield extract_year(flat_row), flat_row.get("value"), str(flat_row.get("unit", "") or "")
        return
    for key, val in flat_row.items():
        if is_year_column(key):
            yield year_from_text(key), val, str(flat_row.get(f"{key}_unit", "") or "")


def to_number(raw: object) -> float | None:
    """e-Stat の値文字列を数値化。秘匿記号や欠測（- … *** X nc）は None。"""
    s = str(raw).replace(",", "").strip()
    if not s or s in {"-", "…", "***", "X", "x", "nc", "None"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def scale_value(value: float, unit_label: str, target_unit: str) -> float | None:
    unit_label = unit_label.strip()
    factor = UNIT_SCALE.get((unit_label, target_unit))
    if factor is None:
        # 単位表記が「千羽」など目標単位そのものならそのまま
        if unit_label == target_unit:
            factor = 1
        else:
            return None
    return value * factor


# ---------------------------------------------------------------- 統計表を探す

# 同じ検索・同じ表を複数の系列が使う（飼養羽数と飼養戸数は同じ表から取る）ので、
# 1回の実行のなかでは e-Stat への問い合わせを使い回す。
_LIST_CACHE: dict[str, list[dict]] = {}
_DATA_CACHE: dict[str, tuple] = {}


def list_tables(client: EstatClient, search: dict) -> list[dict]:
    """getStatsList の結果をすべて読む（100件ずつ、最大1,000件）。"""
    key = json.dumps(search, sort_keys=True, ensure_ascii=False)
    if key in _LIST_CACHE:
        return _LIST_CACHE[key]
    out: list[dict] = []
    seen: set[str] = set()
    for page in range(10):
        try:
            resp = client.list_stats(**search, limit=100, startPosition=page * 100 + 1)
        except AttributeError:
            # 該当0件のとき e-Stat は DATALIST_INF を空文字で返し、pyestat がそこで落ちる
            break
        for table in resp.tables:
            table_id = str(table.get("@id", ""))
            if table_id and table_id not in seen:
                seen.add(table_id)
                out.append(table)
        if len(resp.tables) < 100:
            break
    _LIST_CACHE[key] = out
    return out


def table_meta(table: dict) -> dict:
    title = table.get("TITLE")
    if isinstance(title, dict):
        title = title.get("$", "")
    stat = str(table.get("STATISTICS_NAME", "") or "")
    survey = str(table.get("SURVEY_DATE", "") or "")
    m = re.match(r"(19|20)\d{2}", survey)
    return {
        "id": str(table.get("@id", "")),
        "title": f"{stat} / {title}",
        "year": int(m.group(0)) if m else None,
        "open": str(table.get("OPEN_DATE", "") or ""),
    }


def resolve_tables(client: EstatClient, src: dict, name: str) -> list[dict]:
    """source 1つが指す統計表を、古い順に返す。"""
    if src.get("id"):
        return [{"id": src["id"], "title": src.get("note", ""), "year": src.get("year"), "open": ""}]

    search = src.get("search") or {}
    if not search:
        raise EstatError(f"{name}: 統計表IDも検索条件もありません。config/tables.toml を確認してください。")
    try:
        tables = [table_meta(t) for t in list_tables(client, search)]
    except Exception as e:  # pyestat/e-Stat 側の想定外レスポンス形状も系列単位で吸収する
        raise EstatError(f"{name}: 統計表の検索に失敗しました（{type(e).__name__}: {e}）") from e

    pattern = re.compile(src.get("title_regex", ""))
    excludes = [norm(e) for e in src.get("title_exclude", [])]
    since = src.get("min_table_year")
    found = []
    for t in tables:
        title = norm(t["title"])
        if not pattern.search(title) or any(e in title for e in excludes):
            continue
        if since and (t["year"] is None or t["year"] < since):
            continue
        found.append(t)
    if not found:
        recent = sorted(tables, key=lambda t: (t["year"] or 0, t["open"], t["id"]))[-8:]
        for t in recent:
            print(f"      候補: {t['id']} 調査{t['year'] or '----'} {t['title']}", file=sys.stderr)
        raise EstatError(
            f"{name}: 題名が /{src.get('title_regex', '')}/ に合う統計表が見つかりません"
            f"（検索 {search} の結果 {len(tables)} 件）。--discover で候補を確認してください。"
        )
    found.sort(key=lambda t: (t["year"] or 0, t["open"], t["id"]))

    pick = src.get("pick", "first")
    if pick == "all":
        return found
    if pick == "latest":
        return found[-1:]
    # 旧形式（IDを書かずに検索だけで指す系列）。「長期累年」表があればそれを使う
    for t in found:
        if "長期累年" in t["title"]:
            return [t]
    return found[:1]


def series_sources(spec: dict) -> list[dict]:
    """系列の定義から sources の一覧を作る。sources が無い旧形式は1表だけを指す。"""
    inherited = {k: spec[k] for k in SOURCE_KEYS if k in spec}
    if "sources" in spec:
        return [{**inherited, **src} for src in spec["sources"]]
    src = dict(inherited)
    if spec.get("stats_data_id"):
        src["id"] = spec["stats_data_id"]
    else:
        src["search"] = spec.get("search", {})
    return [src]


# ---------------------------------------------------------------- 値を取り出す

def read_table(client: EstatClient, table: dict, src: dict, target_unit: str, name: str,
               lo: int | None = None, hi: int | None = None) -> dict[int, float]:
    """統計表1つから、条件に合う行の値を年ごとに取り出す。lo〜hi の外の年は読まない。"""
    kwargs = {"rule": src.get("rule", DEFAULT_RULE)}
    if src.get("select"):
        kwargs["select"] = src["select"]
    cache_key = json.dumps([table["id"], kwargs], sort_keys=True, ensure_ascii=False)
    if cache_key not in _DATA_CACHE:
        try:
            _DATA_CACHE[cache_key] = client.get_stats_data(table["id"], **kwargs).to_flat()
        except Exception as e:
            raise EstatError(f"{name}: 表 {table['id']} の取得に失敗しました（{type(e).__name__}: {e}）") from e
    rows = _DATA_CACHE[cache_key]

    match = [norm(m) for m in src.get("match", [])]
    exclude = [norm(e) for e in src.get("exclude", [])]
    labels = [norm(x) for x in src.get("labels", [])]
    use_table_year = src.get("year_from") == "table"
    if use_table_year and table.get("year") is None:
        raise EstatError(f"{name}: 表 {table['id']} の調査年が分かりません（year_from = \"table\"）。")

    by_year: dict[int, float] = {}
    ambiguous: dict[int, list[str]] = {}
    skipped_units: set[str] = set()
    for row in rows:
        text = row_text(row)
        if not all(m in text for m in match) or any(e in text for e in exclude):
            continue
        if labels and not all(x in row_labels(row) for x in labels):
            continue
        for year, raw, unit_label in iter_points(row):
            if use_table_year or year is None:
                year = table.get("year")
            if year is None or (lo is not None and year < lo) or (hi is not None and year > hi):
                continue
            value = to_number(raw)
            if value is None:
                continue
            scaled = scale_value(value, unit_label or target_unit, target_unit)
            if scaled is None:
                # 同じ条件に「構成比(%)」など別の測定列がぶら下がっている表が多いため、
                # 単位が目標と違う行は無視して他の候補行を探す。
                skipped_units.add(unit_label)
                continue
            if year in by_year and by_year[year] != scaled:
                ambiguous.setdefault(year, []).append(text)
                continue
            by_year[year] = scaled

    if ambiguous:
        examples = "\n    ".join(list(ambiguous.values())[0][:5])
        raise EstatError(
            f"{name}: 表 {table['id']} で同じ年に複数の行が条件に合いました。config/tables.toml の"
            f" match / exclude / labels を絞り込んでください。例:\n    {examples}"
        )
    if not by_year:
        hint = f"（見つかった単位: {', '.join(sorted(skipped_units))}）" if skipped_units else ""
        raise EstatError(f"{name}: 表 {table['id']} に条件に合う行がありません（{len(rows)} 行）{hint}。")
    return by_year


def check_plausible(name: str, by_year: dict[int, float]) -> None:
    """隣接年の急激な跳躍（単位の混在を示唆）を検知して採用を拒否する。

    畜産統計は年10%前後の変動が普通で、年ギャップが空いていても実際の
    水準は大きく変わらない。数十〜数百倍の跳躍は「累年統計表の途中で
    単位表記（千羽/万羽など）が変わっている」典型的な事故なので、
    黙って公開データに混ぜないようここで弾く。調査対象の定義変更による
    本物の段差がある系列は、min_year で段差より後だけを使う。
    """
    years = sorted(by_year)
    for a, b in zip(years, years[1:]):
        va, vb = by_year[a], by_year[b]
        if not va or not vb:
            continue
        ratio = vb / va
        bound = 1.8 ** max(b - a, 1)
        if ratio > bound or ratio < 1 / bound:
            raise EstatError(
                f"{name}: {a}年→{b}年で {va:.4g} → {vb:.4g}（比率 {ratio:.3g}）という"
                " 不自然な跳躍があり、統計表内で単位が変わっている疑いがあるため採用を"
                " 見送ります。config/tables.toml の match/exclude を見直すか、"
                " min_year で対象期間を絞ってください。"
            )


def fetch_series(client: EstatClient, name: str, spec: dict) -> tuple[dict[int, float], list[dict]]:
    """系列を取得する。値（年→数値）と、実際に使った統計表の一覧を返す。"""
    target_unit = spec.get("unit", "")
    merged: dict[int, float] = {}
    used: list[dict] = []
    for src in series_sources(spec):
        lows = [v for v in (spec.get("min_year"), src.get("min_year")) if v is not None]
        highs = [v for v in (spec.get("max_year"), src.get("max_year")) if v is not None]
        lo, hi = (max(lows) if lows else None), (min(highs) if highs else None)
        for table in resolve_tables(client, src, name):
            try:
                by_year = read_table(client, table, src, target_unit, name, lo, hi)
            except EstatError as e:
                if "条件に合う行がありません" in str(e) and (lo is not None or hi is not None):
                    # その表が対象期間の年を持っていないだけのことが多いが、条件の書き間違いでも
                    # ここに来るので、黙って飛ばさず表示する
                    print(f"    表 {table['id']}: 対象期間（{lo or ''}〜{hi or ''}年）に条件の合う値なし")
                    continue
                raise
            merged.update(by_year)   # 後ろの表（新しい公表）が同じ年を上書きする
            if by_year:
                used.append({"id": table["id"], "title": table["title"],
                             "years": [min(by_year), max(by_year)]})
                print(f"    表 {table['id']}: {min(by_year)}〜{max(by_year)}年（{len(by_year)} 年分）"
                      f" {table['title'][:60]}")

    if not merged:
        raise EstatError(f"{name}: 取得できた値がありません。")
    check_plausible(name, merged)
    return merged, used


# ---------------------------------------------------------------- CSV

def read_column(path: Path, column: str) -> dict[int, float]:
    out: dict[int, float] = {}
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            v = to_number(r.get(column, ""))
            if v is not None:
                out[int(r["year"])] = v
    return out


def update_csv(path: Path, column: str, series: dict[int, float]) -> None:
    """既存CSVに系列をマージ（年の追加・値の上書き。他列は保持）。"""
    rows: dict[int, dict[str, str]] = {}
    fieldnames = ["year"]
    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            fieldnames = list(reader.fieldnames or ["year"])
            for r in reader:
                rows[int(r["year"])] = r
    if column not in fieldnames:
        fieldnames.append(column)
    for year, value in series.items():
        row = rows.setdefault(year, {"year": str(year)})
        row[column] = format(value, ".10g")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for year in sorted(rows):
            writer.writerow({k: rows[year].get(k, "") for k in fieldnames})


def describe_diff(name: str, current: dict[int, float], series: dict[int, float]) -> list[int]:
    """現在のCSVと取得値の差を表示し、APIに無くCSVにだけある年（手入力の値）を返す。"""
    added = sorted(y for y in series if y not in current)
    changed = sorted(y for y in series if y in current and abs(current[y] - series[y]) > 1e-6)
    manual = sorted(y for y in current if y not in series)
    same = len(series) - len(added) - len(changed)
    print(f"  {name}: API {min(series)}〜{max(series)}年 {len(series)} 年分"
          f" / 一致 {same}・変更 {len(changed)}・追加 {len(added)}・APIに無い年 {len(manual)}")
    for y in changed:
        print(f"      変更 {y}: {current[y]:.10g} → {series[y]:.10g}")
    if added:
        print("      追加 " + ", ".join(f"{y}={series[y]:.10g}" for y in added))
    if manual:
        print("      APIに無い年（CSVの値を残す）: " + ", ".join(str(y) for y in manual))
    return manual


# ---------------------------------------------------------------- 調査用コマンド

def run_discover(client: EstatClient, config: dict) -> None:
    seen = set()
    for name, spec in config["series"].items():
        for src in series_sources(spec):
            search = src.get("search") or spec.get("search") or {}
            key = json.dumps(search, sort_keys=True, ensure_ascii=False)
            if not search or key in seen:
                continue
            seen.add(key)
            print(f"\n=== {name}: {search} ===")
            try:
                tables = [table_meta(t) for t in list_tables(client, search)]
            except Exception as e:  # 1系列の検索失敗で残りの--discoverを止めない
                print(f"  検索失敗: {type(e).__name__}: {e}", file=sys.stderr)
                continue
            for t in sorted(tables, key=lambda t: (t["year"] or 0, t["id"])):
                print(f"  {t['id']}  調査{t['year'] or '----'} 公開{t['open'] or '-'}  {t['title']}")


def run_search(client: EstatClient, keyword: str, survey_years: str | None = None) -> None:
    """config/tables.toml に系列を定義する前に、任意のキーワードで統計表を
    探索するための使い捨てコマンド（新しい統計調査の実在確認・表ID特定用）。
    """
    params = {"searchWord": keyword}
    if survey_years:
        params["surveyYears"] = survey_years
    print(f"\n=== 検索: {keyword!r} (surveyYears={survey_years!r}) ===")
    try:
        tables = [table_meta(t) for t in list_tables(client, params)]
    except Exception as e:
        print(f"  検索失敗: {type(e).__name__}: {e}", file=sys.stderr)
        return
    if not tables:
        print("  該当なし")
    for t in tables[:60]:
        print(f"  {t['id']}  調査{t['year'] or '----'} 公開{t['open'] or '-'}  {t['title']}")


def run_peek_table(client: EstatClient, table_id: str, limit: int, grep: str | None = None,
                   rule: str | None = None) -> None:
    """config/tables.toml に系列を定義する前に、任意の表IDの生の行を見る。

    grep を指定すると、行数の多い表で目的の項目（例: "自営農業労働時間"）を
    探すために、その文字列を含む行だけを表示する（--peek-limit の制限を受けない）。
    """
    resp = client.get_stats_data(table_id, rule=rule or DEFAULT_RULE)
    rows = resp.to_flat()
    print(f"\n=== 表 {table_id}、{len(rows)} 行{'（grep: ' + grep + '）' if grep else ''}"
          f"{'（rule: ' + rule + '）' if rule else ''} ===")
    seen_combo = set()
    shown = 0
    for row in rows:
        text = row_label_text(row)
        if grep and norm(grep) not in norm(text):
            continue
        unit = str(row.get("unit", ""))
        value = row.get("value")
        combo = (text, unit, value)
        if combo in seen_combo:
            continue
        seen_combo.add(combo)
        print(f"  [{unit}]={value!r} {text[:300]}  RAW={str(row)[:600]}")
        shown += 1
        if not grep and shown >= limit:
            print(f"  …以下省略（--peek-limit で表示件数を増やせます、重複除去後 {len(seen_combo)}+ 件）")
            break


def run_peek_meta(client: EstatClient, table_id: str, limit: int, grep: str | None = None) -> None:
    """表の軸（select に書くID）と、各軸のコード・名称を表示する。データは取得しない。"""
    meta = client.get_meta_info(table_id)
    title = meta.table_inf.get("TITLE")
    if isinstance(title, dict):
        title = title.get("$", "")
    print(f"\n=== 表 {table_id} の軸: {meta.table_inf.get('STATISTICS_NAME', '')} / {title} ===")
    for obj in meta.class_objs:
        print(f"  軸 {obj.id}（{obj.name}）: {len(obj.classes)} 項目")
        shown = 0
        for c in obj.classes:
            line = f"{c.get('code')}  {c.get('name')}" + (f"  [{c.get('unit')}]" if c.get("unit") else "")
            if grep and norm(grep) not in norm(line):
                continue
            print(f"      {line}")
            shown += 1
            if shown >= limit:
                print("      …以下省略")
                break


def run_peek(client: EstatClient, config: dict, name: str, limit: int) -> None:
    """指定した系列が使う表を実際に取得し、行ラベル・単位の実物を表示する。

    match/exclude を無視して生の行を見るためのデバッグ用。config/tables.toml の
    match/exclude/title_regex を正しく書くために、まずこれで実際の語彙を確認する。
    """
    spec = config["series"].get(name)
    if spec is None:
        print(f"未知の系列名: {name}。config/tables.toml の [series.*] を確認してください。", file=sys.stderr)
        return
    for src in series_sources(spec):
        try:
            tables = resolve_tables(client, src, name)
        except EstatError as e:
            print(f"  {e}", file=sys.stderr)
            continue
        for table in tables[-2:]:
            kwargs = {"rule": src.get("rule", DEFAULT_RULE)}
            if src.get("select"):
                kwargs["select"] = src["select"]
            rows = client.get_stats_data(table["id"], **kwargs).to_flat()
            print(f"\n=== {name} ({spec.get('description', '')}) — 表 {table['id']}、{len(rows)} 行"
                  f" {table['title'][:60]} ===")
            seen_combo = set()
            for row in rows:
                combo = (row_label_text(row)[:200], str(row.get("unit", "")))
                if combo in seen_combo:
                    continue
                seen_combo.add(combo)
                print(f"  [{combo[1]}] {combo[0]}")
                if len(seen_combo) >= limit:
                    print("  …以下省略（--peek-limit で表示件数を増やせます）")
                    break


# ---------------------------------------------------------------- main

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="取得して現在のCSVとの差を表示するだけで、何も書き換えない")
    parser.add_argument("--discover", action="store_true", help="統計表の候補一覧を表示して終了")
    parser.add_argument("--only", action="append", help="指定した系列のみ更新（複数可）")
    parser.add_argument("--peek", action="append", help="指定した系列の表を実際に取得し行ラベル・単位を表示して終了（複数可）")
    parser.add_argument("--peek-limit", type=int, default=60, help="--peek で表示する行数の上限（重複除去後）")
    parser.add_argument("--search", action="append", help="任意のキーワードで統計表を検索して終了（config未定義の調査用、複数可）")
    parser.add_argument("--search-year", help="--search と併用し、e-Stat の surveyYears で調査年を絞り込む（例: 2004）")
    parser.add_argument("--peek-table", action="append", help="任意の表IDの生の行ラベル・単位を表示して終了（config未定義の調査用、複数可）")
    parser.add_argument("--peek-meta", action="append", help="任意の表IDの軸とコードの一覧を表示して終了（select を書くための調査用、複数可）")
    parser.add_argument("--peek-grep", help="--peek-table / --peek-meta と併用し、この文字列を含む行だけを表示する")
    parser.add_argument("--rule", help="--peek-table と併用し、pyestat の変換方式を指定する（既定は heuristic。比較用に auto）")
    args = parser.parse_args()

    app_id = os.environ.get("ESTAT_APP_ID", "").strip()
    if not app_id:
        print("ESTAT_APP_ID が未設定です。https://www.e-stat.go.jp/api/ で利用登録し、", file=sys.stderr)
        print("環境変数 ESTAT_APP_ID（GitHub Actions では Secrets）に設定してください。", file=sys.stderr)
        return 2

    config = load_config()
    client = EstatClient(app_id=app_id)

    if args.discover:
        run_discover(client, config)
        return 0

    if args.peek:
        for name in args.peek:
            run_peek(client, config, name, args.peek_limit)
        return 0

    if args.search:
        for keyword in args.search:
            run_search(client, keyword, args.search_year)
        return 0

    if args.peek_meta:
        for table_id in args.peek_meta:
            run_peek_meta(client, table_id, args.peek_limit, args.peek_grep)
        return 0

    if args.peek_table:
        for table_id in args.peek_table:
            run_peek_table(client, table_id, args.peek_limit, args.peek_grep, args.rule)
        return 0

    failures = []
    fetched: dict[str, dict] = {}
    for name, spec in config["series"].items():
        if args.only and name not in args.only:
            continue
        print(f"取得中: {name} — {spec.get('description', '')}")
        try:
            series, used = fetch_series(client, name, spec)
        except EstatError as e:
            print(f"  失敗: {e}", file=sys.stderr)
            failures.append(name)
            continue
        except Exception as e:  # 1系列の想定外エラーで残りの系列取得を止めない
            print(f"  失敗（想定外のエラー）: {type(e).__name__}: {e}", file=sys.stderr)
            failures.append(name)
            continue
        path = DATA_DIR / spec["file"]
        manual = describe_diff(name, read_column(path, name), series)
        if not args.dry_run:
            update_csv(path, name, series)
        fetched[name] = {"tables": used, "years": [min(series), max(series)], "manual_years": manual}

    if args.dry_run:
        print("\n--dry-run のため、CSV と meta.json は書き換えていません。")
    elif fetched:
        meta_path = DATA_DIR / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["provisional"] = bool(failures)
        meta["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        meta["fetched_series"] = sorted(set(meta.get("fetched_series", [])) - set(failures) | set(fetched)
                                        if args.only else fetched)
        meta["failed_series"] = sorted(set(meta.get("failed_series", [])) - set(fetched) | set(failures)
                                       if args.only else failures)
        # どの統計表から取ったか、APIに無く手入力のまま残っている年はどれかを残す
        api = meta.get("api", {}) if args.only else {}
        api.update(fetched)
        meta["api"] = api
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if failures:
        print(f"\n{len(failures)} 系列が失敗: {', '.join(failures)}", file=sys.stderr)
        return 1
    if not args.dry_run:
        print("\nすべての系列を更新しました。scripts/build_site_data.py を実行してください。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
