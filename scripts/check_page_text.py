#!/usr/bin/env python3
"""ページの和文に、不自然なすき間や早すぎる改行を生む書き方が入っていないかを調べる。

    python scripts/check_page_text.py          # 調べるだけ（問題があれば失敗）
    python scripts/check_page_text.py --fix    # index.html の改行を取り除いて直す

調べること:
1. docs/index.html の和文の途中に、ソース上の改行が無いこと。
   ブラウザはソースの改行を空白1つとして表示するので、和文の文中で折り返してあると
   「物差しで 比べた」のようなすき間が出る。段落の文は1行に続けて書く。
   欧文の単語にかかる改行（単語の間の空白になる）は対象にしない。
2. docs/style.css で word-break: auto-phrase を本文に使っていないこと。
   文節ごとに折り返すので、行が右端に届く前に改行され、行の長さがばらつく。
   使ってよいのは見出しと大きな一文（HEADING_SELECTORS）だけ。
3. 同じ理由で、text-wrap: balance / pretty を本文に使っていないこと。

描画した結果の検査（行が早く終わっていないか）は scripts/check_wrap.mjs が行う。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = ROOT / "docs" / "index.html"
CSS = ROOT / "docs" / "style.css"

CJK = re.compile(r"[　-ヿ㐀-鿿＀-￯—]")
INLINE = {"strong", "em", "a", "span", "b", "i", "sup", "sub", "small", "cite", "q", "mark"}
TAG_END = re.compile(r"<(/?)([a-zA-Z0-9]+)[^<>]*>$")
TAG_START = re.compile(r"^<(/?)([a-zA-Z0-9]+)[^<>]*>")
# 改行を残してよい範囲（リンクを1行ずつ並べた目次など、文ではないもの）
SKIP_BLOCKS = re.compile(r"<nav\b.*?</nav>|<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->", re.S)

HEADING_SELECTORS = {"h1", "h2", "h3", "summary", ".thesis", ".fact-big", ".fact .fact-big"}


def find_breaks(s):
    """和文の途中にある改行の (開始, 終了) を返す。"""
    skip = [(m.start(), m.end()) for m in SKIP_BLOCKS.finditer(s)]

    def skipped(i):
        return any(a <= i < b for a, b in skip)

    def left_char(i):
        while i > 0:
            if s[i - 1] == ">":
                m = TAG_END.search(s[max(0, i - 800):i])
                if not m or m.group(2).lower() not in INLINE:
                    return None
                i -= len(m.group(0))
                continue
            return s[i - 1]
        return None

    def right_char(j):
        while j < len(s):
            if s[j] == "<":
                m = TAG_START.match(s[j:j + 800])
                if not m or m.group(2).lower() not in INLINE:
                    return None
                j += len(m.group(0))
                continue
            return s[j]
        return None

    found = []
    for m in re.finditer(r"[ \t]*\n[ \t\n]*", s):
        if skipped(m.start()):
            continue
        left, right = left_char(m.start()), right_char(m.end())
        if left is None or right is None:
            continue
        lc, rc = CJK.match(left), CJK.match(right)
        if (lc and (rc or right.isdigit())) or (rc and (left.isdigit() or left in "%)")):
            found.append((m.start(), m.end()))
    return found


def check_css(css):
    errors = []
    body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", body):
        selectors = [x.strip() for x in m.group(1).split(",") if x.strip()]
        decl = m.group(2)
        if re.search(r"word-break\s*:\s*auto-phrase", decl):
            bad = [x for x in selectors if x not in HEADING_SELECTORS]
            if bad:
                errors.append("word-break: auto-phrase を見出し以外に使っている: " + ", ".join(bad))
        if re.search(r"text-wrap\s*:\s*(balance|pretty)", decl):
            bad = [x for x in selectors if x not in HEADING_SELECTORS]
            if bad:
                errors.append("text-wrap: balance / pretty を見出し以外に使っている: " + ", ".join(bad))
    return errors


def main():
    fix = "--fix" in sys.argv[1:]
    s = HTML.read_text(encoding="utf-8")
    breaks = find_breaks(s)
    errors = []
    if breaks and fix:
        out, pos = [], 0
        for a, b in breaks:
            out.append(s[pos:a])
            pos = b
        out.append(s[pos:])
        HTML.write_text("".join(out), encoding="utf-8")
        print(f"index.html: 和文の途中の改行を {len(breaks)} か所取り除いた")
    elif breaks:
        for a, b in breaks[:20]:
            line = s.count("\n", 0, a) + 1
            ctx = (s[max(0, a - 18):a] + "⏎" + s[b:b + 18]).replace("\n", " ")
            errors.append(f"index.html:{line}: 和文の途中で改行している … {ctx}")
        if len(breaks) > 20:
            errors.append(f"（ほか {len(breaks) - 20} か所）")
        errors.append("→ python scripts/check_page_text.py --fix で直せる")
    errors += check_css(CSS.read_text(encoding="utf-8"))
    if errors:
        print("\n".join(errors))
        sys.exit(1)
    print("check_page_text: OK")


if __name__ == "__main__":
    main()
