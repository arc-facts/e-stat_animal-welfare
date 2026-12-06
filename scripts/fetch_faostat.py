#!/usr/bin/env python3
"""FAOSTAT の API から統計を取得し data/faostat.csv を更新する。

論文や報告書に引かれた FAO の数値は、そこから写さず、ここで FAOSTAT から直接取る。
取る系列は SERIES に並べる。

使い方:
    python scripts/fetch_faostat.py            # 取得して CSV を更新
    python scripts/fetch_faostat.py --dry-run  # 取得して表示するだけ
    python scripts/fetch_faostat.py --peek QCL --peek-params "area=101&item=1062&year=2021"
                                               # 任意の問い合わせの応答の先頭を見る

認証:
    FAOSTAT_USERNAME / FAOSTAT_PASSWORD
                   FAOSTAT に登録したメールアドレスとパスワード。この2つがあれば、実行のたびに
                   ログインしてアクセストークンを取り直す（トークンは約1時間で切れるため）
                       POST https://faostatservices.fao.org/api/v1/auth/login
                       （username と password をフォームで送る）
    FAOSTAT_TOKEN  開発者ポータルで得たアクセストークン（Authorization: Bearer で送る）。
                   上の2つが無いとき、またはログインに失敗したときに使う
    どれもリポジトリには置かない。GitHub Actions では Secrets、手元では環境変数か .env。

トークンやパスワードの値は表示しない。JWT なら期限（exp）だけを表示する。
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


def token_exp(token: str) -> float | None:
    """JWT の期限（exp、UNIX 秒）。JWT でない・読めないときは None。"""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        pad = parts[1] + "=" * (-len(parts[1]) % 4)
        exp = json.loads(base64.urlsafe_b64decode(pad)).get("exp")
    except Exception:
        return None
    return float(exp) if exp else None


def token_expiry(token: str) -> str:
    """期限を言葉で返す（値そのものは出さない）。"""
    exp = token_exp(token)
    if exp is None:
        return "期限は分からない（JWT でないか、exp の記載なし）"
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


def login(username: str, password: str) -> list[str]:
    """ログインしてトークンを得る。Bearer に使える候補を、試す順に返す（失敗なら空）。

    応答は Amazon Cognito の形（AuthenticationResult.AccessToken / IdToken）。
    どちらを API が受け付けるかは応答からは分からないので、両方を候補にする。
    """
    body = urllib.parse.urlencode({"username": username, "password": password}).encode()
    status, text = request(f"{BASE}/auth/login", data=body)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = {}
    if status != 200:
        # 応答の本文はそのまま出さない。エラーの種類だけを出す
        kind = data.get("__type", "") if isinstance(data, dict) else ""
        print(f"ログインに失敗（HTTP {status} {kind}）", file=sys.stderr)
        return []
    result = data.get("AuthenticationResult", data) if isinstance(data, dict) else {}
    tokens = [result[k] for k in ("AccessToken", "IdToken", "access_token", "id_token", "token")
              if isinstance(result, dict) and isinstance(result.get(k), str) and result[k]]
    if not tokens:
        print("ログインの応答にトークンが無い", file=sys.stderr)
    return tokens


def get_tokens() -> list[str]:
    """使えるトークンの候補を、試す順に返す。"""
    user, pw = os.environ.get("FAOSTAT_USERNAME", "").strip(), os.environ.get("FAOSTAT_PASSWORD", "")
    stored = os.environ.get("FAOSTAT_TOKEN", "").strip()
    tokens: list[str] = []
    if user and pw:
        tokens = login(user, pw)
        if tokens:
            print("ログインしてトークンを取得した:", token_expiry(tokens[0]))
    if stored:
        exp = token_exp(stored)
        if exp is not None and exp <= time.time():
            print("FAOSTAT_TOKEN:", token_expiry(stored), "→ 使わない")
        else:
            if not tokens:
                print("FAOSTAT_TOKEN:", token_expiry(stored))
            tokens.append(stored)
    return tokens


def working_token(tokens: list[str]) -> str | None:
    """候補を順に小さな問い合わせで試し、受け付けられた最初のものを返す。"""
    probe = {"area": "101", "item": "1062", "year": "2021", "area_cs": "FAO", "item_cs": "FAO"}
    for i, token in enumerate(tokens, 1):
        status, _ = query("QCL", probe, token)
        if status == 200:
            return token
        print(f"トークンの候補 {i}/{len(tokens)} は受け付けられなかった（HTTP {status}）", file=sys.stderr)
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
    tokens = get_tokens()
    if not tokens:
        print("使えるトークンが無い。FAOSTAT_USERNAME と FAOSTAT_PASSWORD（または期限内の "
              "FAOSTAT_TOKEN）を設定してください。", file=sys.stderr)
        return 1
    token = working_token(tokens)
    if not token:
        print("どのトークンも FAOSTAT の API に受け付けられなかった。", file=sys.stderr)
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
