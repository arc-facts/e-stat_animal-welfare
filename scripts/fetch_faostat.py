#!/usr/bin/env python3
"""FAOSTAT の API から統計を取得し data/faostat.csv を更新する。

論文や報告書に引かれた FAO の数値は、そこから写さず、ここで FAOSTAT から直接取る。
取る系列は SERIES に並べる。

使い方:
    FAOSTAT_TOKEN=xxxx python scripts/fetch_faostat.py            # 取得して CSV を更新
    FAOSTAT_TOKEN=xxxx python scripts/fetch_faostat.py --dry-run  # 取得して表示するだけ
    FAOSTAT_TOKEN=xxxx python scripts/fetch_faostat.py --peek QCL --peek-params "area=101&item=1062&year=2021"
                                                                  # 任意の問い合わせの応答の先頭を見る

認証:
    FAOSTAT_TOKEN  開発者ポータルで得たアクセストークン（Authorization: Bearer で送る）
    FAOSTAT_USERNAME / FAOSTAT_PASSWORD
                   トークンが無いとき・期限切れのときは、この2つがあればログインして取り直す
    どれもリポジトリには置かない。GitHub Actions では Secrets、手元では環境変数か .env。

トークンの値は表示しない。JWT なら期限（exp）だけを表示する。
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "faostat.csv"
BASE = "https://faostatservices.fao.org/api/v1"
UA = "e-stat-animal-welfare-site/1.0 (python-urllib)"
COLUMNS = ["series", "domain", "area_code", "area", "item_code", "item", "element_code",
           "element", "year", "unit", "value", "flag"]

# 東南アジア6か国（FAO の地域コード）
SEA6 = {"101": "Indonesia", "131": "Malaysia", "171": "Philippines",
        "200": "Singapore", "216": "Thailand", "237": "Viet Nam"}

# 取る系列。element は応答の Element 名で絞る（問い合わせ用のコードと表示用のコードが違うため）
SERIES = [
    {
        "series": "sea6_laying_hens",          # 主張 c213: 東南アジア6か国の採卵鶏羽数
        "domain": "QCL",                       # Crops and livestock products
        "params": {"area": ",".join(SEA6), "item": "1062", "year": "2021,2022,2023,2024",
                   "area_cs": "FAO", "item_cs": "FAO"},
        "element_name": "Laying",              # 「Hen eggs in shell, fresh」の Laying＝採卵鶏羽数
    },
]


def load_dotenv() -> None:
    """リポジトリ直下の .env（git 管理外）があれば読む。既にある環境変数は上書きしない。"""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def token_expiry(token: str) -> str:
    """JWT なら期限を返す（値そのものは出さない）。"""
    parts = token.split(".")
    if len(parts) != 3:
        return "JWT ではない（期限は分からない）"
    try:
        pad = parts[1] + "=" * (-len(parts[1]) % 4)
        exp = json.loads(base64.urlsafe_b64decode(pad)).get("exp")
    except Exception:
        return "JWT の中身を読めない"
    if not exp:
        return "期限（exp）の記載なし"
    left = int(exp - time.time())
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(exp))
    return f"期限 {when}（{'残り' if left > 0 else '切れてから'} {abs(left) // 60} 分）"


def request(url: str, token: str | None = None, data: bytes | None = None) -> tuple[int, str]:
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            return res.status, res.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def login(username: str, password: str) -> str | None:
    body = urllib.parse.urlencode({"username": username, "password": password}).encode()
    status, text = request(f"{BASE}/auth/login", data=body)
    if status != 200:
        print(f"ログインに失敗（HTTP {status}）", file=sys.stderr)
        return None
    try:
        return json.loads(text)["AuthenticationResult"]["AccessToken"]
    except Exception:
        print("ログインの応答にアクセストークンが無い", file=sys.stderr)
        return None


def get_token() -> str | None:
    token = os.environ.get("FAOSTAT_TOKEN", "").strip()
    if token:
        print("FAOSTAT_TOKEN:", token_expiry(token))
        return token
    user, pw = os.environ.get("FAOSTAT_USERNAME", "").strip(), os.environ.get("FAOSTAT_PASSWORD", "")
    if user and pw:
        return login(user, pw)
    return None


def query(domain: str, params: dict, token: str) -> tuple[int, str]:
    q = dict(params)
    q.setdefault("show_codes", "true")
    q.setdefault("show_unit", "true")
    q.setdefault("show_flags", "true")
    q.setdefault("null_values", "false")
    q.setdefault("output_type", "objects")
    return request(f"{BASE}/en/data/{domain}?{urllib.parse.urlencode(q)}", token)


def pick(row: dict, *names: str) -> str:
    """応答の列名は版によって揺れるので、候補を順に探す。"""
    low = {k.lower(): v for k, v in row.items()}
    for n in names:
        if n.lower() in low and low[n.lower()] is not None:
            return str(low[n.lower()])
    return ""


def fetch_series(s: dict, token: str) -> list[dict] | None:
    status, text = query(s["domain"], s["params"], token)
    if status != 200:
        print(f"{s['series']}: HTTP {status} {text[:300]}", file=sys.stderr)
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        print(f"{s['series']}: JSON でない応答 {text[:300]}", file=sys.stderr)
        return None
    rows = data.get("data", data) if isinstance(data, dict) else data
    out = []
    for r in rows:
        element = pick(r, "Element")
        if s.get("element_name") and s["element_name"].lower() not in element.lower():
            continue
        out.append({
            "series": s["series"], "domain": s["domain"],
            "area_code": pick(r, "Area Code", "Area Code (FAO)"), "area": pick(r, "Area"),
            "item_code": pick(r, "Item Code", "Item Code (FAO)"), "item": pick(r, "Item"),
            "element_code": pick(r, "Element Code"), "element": element,
            "year": pick(r, "Year"), "unit": pick(r, "Unit"),
            "value": pick(r, "Value"), "flag": pick(r, "Flag"),
        })
    out.sort(key=lambda r: (r["year"], r["area"]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="取得して表示するだけで、CSV を書き換えない")
    ap.add_argument("--peek", metavar="DOMAIN", help="このドメインへの問い合わせの応答の先頭を表示する")
    ap.add_argument("--peek-params", default="", help='--peek の問い合わせ（例: "area=101&item=1062&year=2021"）')
    args = ap.parse_args()

    load_dotenv()
    token = get_token()
    if not token:
        print("FAOSTAT_TOKEN（または FAOSTAT_USERNAME / FAOSTAT_PASSWORD）が未設定です。", file=sys.stderr)
        return 1

    if args.peek:
        params = dict(urllib.parse.parse_qsl(args.peek_params))
        status, text = query(args.peek, params, token)
        print(f"HTTP {status}")
        print(text[:3000])
        return 0 if status == 200 else 1

    rows, failed = [], []
    for s in SERIES:
        got = fetch_series(s, token)
        if got is None:
            failed.append(s["series"])
            continue
        print(f"{s['series']}: {len(got)} 行")
        for r in got:
            print("  ", r["year"], r["area"], r["element"], r["value"], r["unit"], r["flag"])
        rows += got

    if failed:
        print("取得に失敗した系列:", ", ".join(failed), file=sys.stderr)
    if args.dry_run or not rows:
        return 1 if failed else 0

    # 失敗した系列は、前回の CSV の行を残す
    if failed and OUT.exists():
        with open(OUT, newline="", encoding="utf-8") as f:
            rows += [r for r in csv.DictReader(f) if r["series"] in failed]
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    print(f"{OUT} を書き出した（{len(rows)} 行）")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
