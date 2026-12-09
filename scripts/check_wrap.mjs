#!/usr/bin/env node
/*
 * サイトを描画して、和文が「まだ入るのに早く改行している」行が無いかを調べる。
 *
 *     node scripts/check_wrap.mjs
 *
 * 画面幅 375・768・1280px のそれぞれで、本文のすべての行について次を確かめる。
 *
 * 1. 早すぎる改行が無いこと。行の右に空きがあり、次の行の先頭のひとかたまり
 *    （禁則で切り離せない文字の並び、英単語、数値）がその空きに入るのに改行していたら失敗。
 *    word-break: auto-phrase や text-wrap: balance を本文に掛けたとき、文の途中に <br> を
 *    入れたとき、和文を nowrap で囲みすぎたときに、これで見つかる。
 * 2. 両端揃えの段落で、字間が開きすぎる行が無いこと。左揃えにしたときの空きが
 *    行の長さの STRETCH_LIMIT を超える行は、両端揃えにすると字間が目立って開く。
 * 3. word-break: auto-phrase が見出し（HEADINGS）以外に掛かっていないこと。
 * 4. 折り返している段落が、親の幅いっぱいまで広がっていること。段落に max-width を掛けると、
 *    上下の罫線やカードより手前で折り返し、右が空く。
 *
 * 必要なもの: Node.js と Playwright（scripts/extract_statements.mjs と同じ）。
 * ソースの書き方の検査は scripts/check_page_text.py が行う。
 */
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const DOCS = join(ROOT, "docs");
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json" };
const WIDTHS = [375, 768, 1280];

const server = createServer(async (req, res) => {
  let path = normalize(decodeURIComponent(req.url.split("?")[0])).replace(/^(\.\.[/\\])+/, "");
  if (path.endsWith("/")) path += "index.html";
  try {
    const body = await readFile(join(DOCS, path));
    res.writeHead(200, { "content-type": TYPES[extname(path)] || "application/octet-stream" });
    res.end(body);
  } catch {
    res.writeHead(404);
    res.end();
  }
});
await new Promise((ok) => server.listen(0, "127.0.0.1", ok));
const url = `http://127.0.0.1:${server.address().port}/`;

const browser = await chromium.launch();
let failed = 0;

for (const width of WIDTHS) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  await page.goto(url, { waitUntil: "networkidle" });
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(500);

  const result = await page.evaluate(() => {
    const HEADINGS = "h1, h2, h3, summary, .thesis, .fact-big";
    const STRETCH_LIMIT = 0.2;
    // 行頭に置けない文字・行末に置けない文字（禁則）。前後の文字と切り離せない。
    const NO_START = "、。，．,.・：；:;？！?!）)］｝」』】〉》〕’”ゝゞ々ーぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ%％‰°′″℃〜～…‥–—-/";
    const NO_END = "（([［｛「『【〈《〔‘“¥￥$＄#＃〒";
    const isCJK = (c) => /[぀-ヿ㐀-鿿ｦ-ﾟ]/.test(c);
    const isWord = (c) => /[A-Za-z0-9À-ɏ.,'’%:+\-–\/²³&@_~=<>]/.test(c);

    document.querySelectorAll("details").forEach((d) => (d.open = true));

    // 段落ごとの揃え方を、上書きの前に控えておく
    const blockOf = (el) => {
      while (el && el !== document.body) {
        const d = getComputedStyle(el).display;
        if (d !== "inline" && d !== "contents") return el;
        el = el.parentElement;
      }
      return document.body;
    };
    // 文字ではないが行の中で幅を取るもの（確認マークのボタンなど）
    const ATOMIC = "button, img, svg, input";
    const blocks = new Map();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    let t;
    while ((t = walker.nextNode())) {
      const p = t.parentElement;
      if (!p || p.closest("script, style, noscript, select, textarea, " + ATOMIC)) continue;
      if (t.nodeType === 1) {
        if (!t.matches(ATOMIC)) continue;
      } else if (!t.nodeValue.trim()) continue;
      const b = blockOf(p);
      if (!blocks.has(b)) blocks.set(b, []);
      blocks.get(b).push(t);
    }
    const info = new Map();
    for (const b of blocks.keys()) {
      const cs = getComputedStyle(b);
      info.set(b, { align: cs.textAlign, phrase: cs.wordBreak === "auto-phrase", ws: cs.whiteSpace });
    }

    const st = document.createElement("style");
    st.textContent = "body { text-align: left !important; }";
    document.head.appendChild(st);

    const problems = [];
    let lines = 0;
    const label = (b) => (b.id ? "#" + b.id : b.tagName.toLowerCase() + (b.className ? "." + String(b.className).split(" ")[0] : ""));

    for (const [b, nodes] of blocks) {
      const meta = info.get(b);
      if (!b.offsetParent && getComputedStyle(b).position !== "fixed") continue;
      if (meta.phrase) {
        if (!b.matches(HEADINGS) && !b.closest(HEADINGS)) {
          problems.push({ kind: "auto-phrase", where: label(b), text: b.textContent.trim().slice(0, 30) });
        }
        continue; // 見出しは文節で折り返すので、行の長さは調べない
      }
      if (b.closest(HEADINGS)) continue;
      if (/nowrap|pre/.test(meta.ws) || meta.align === "right" || meta.align === "center") continue;

      const cs = getComputedStyle(b);
      const fs = parseFloat(cs.fontSize);
      const box = b.getBoundingClientRect();
      const edge = box.right - parseFloat(cs.paddingRight) - parseFloat(cs.borderRightWidth);
      const chars = [];
      if (!nodes.some((n) => n.nodeType === 3)) continue;
      for (const node of nodes) {
        if (node.nodeType === 1) {
          const q = node.getBoundingClientRect();
          if (q.width < 0.3 || q.height < 1) continue;
          // 直前の文字に付いているものとして扱う（c は行頭禁則の文字と同じ扱い）
          chars.push({ c: "\u2060", atom: true, left: q.left, right: q.right, top: q.top, bottom: q.bottom, nowrap: false, node, i: 0 });
          continue;
        }
        const nowrap = /nowrap/.test(getComputedStyle(node.parentElement).whiteSpace);
        const v = node.nodeValue;
        for (let i = 0; i < v.length; i++) {
          const r = document.createRange();
          r.setStart(node, i);
          r.setEnd(node, i + 1);
          const q = r.getBoundingClientRect();
          if (q.width < 0.3 || q.height < 1) continue;
          chars.push({ c: v[i], left: q.left, right: q.right, top: q.top, bottom: q.bottom, nowrap, node, i });
        }
      }
      let wrapped = false;
      for (let k = 1; k < chars.length; k++) {
        const a = chars[k - 1], c = chars[k];
        if (!(c.top > a.top + fs * 0.6 && c.left < a.right - 1)) continue; // 改行ではない
        lines++;
        wrapped = true;
        // 英単語の途中でハイフンを入れて折り返した行は、右端まで詰まっている
        if (!a.atom && !c.atom && a.node === c.node && a.i + 1 === c.i && isWord(a.c) && isWord(c.c)) continue;
        // 単語の間で折り返したときは、行末の空白が消えている。続けて置くならその幅が要る
        let spaced = false;
        if (!a.atom && !c.atom) {
          const between = document.createRange();
          between.setStart(a.node, a.i + 1);
          between.setEnd(c.node, c.i);
          spaced = /\s/.test(between.toString());
        }
        const gap = edge - a.right - (spaced ? fs * 0.3 : 0);
        const lineLen = edge - box.left - parseFloat(cs.paddingLeft);
        // 次の行の先頭の、切り離せないひとかたまり
        let j = k;
        while (j + 1 < chars.length) {
          const x = chars[j], y = chars[j + 1];
          if (y.top > x.top + fs * 0.6) break;
          const glued =
            y.atom || NO_START.includes(y.c) || NO_END.includes(x.c) ||
            (isWord(x.c) && isWord(y.c)) || (x.nowrap && y.nowrap) ||
            (!isCJK(x.c) && !isCJK(y.c) && x.c !== " " && y.c !== " ");
          if (!glued) break;
          j++;
        }
        const unit = chars[j].right - c.left;
        const ctx = () => {
          const before = chars.slice(Math.max(0, k - 10), k).map((z) => z.c).join("");
          const after = chars.slice(k, k + 12).map((z) => z.c).join("");
          return before + "⏎" + after;
        };
        if (gap - unit > 2) {
          // 文の途中に <br> がある場合もここに来る
          const r = document.createRange();
          if (a.atom) r.setStartAfter(a.node); else r.setStart(a.node, a.i + 1);
          if (c.atom) r.setEndBefore(c.node); else r.setEnd(c.node, c.i);
          const br = !!r.cloneContents().querySelector("br");
          problems.push({
            kind: br ? "br" : "early-break", where: label(b),
            gap: (gap / fs).toFixed(1) + "em（次のかたまり " + (unit / fs).toFixed(1) + "em）", text: ctx(),
          });
        } else if (meta.align === "justify" && lineLen > 0 && gap / lineLen > STRETCH_LIMIT) {
          problems.push({
            kind: "stretch", where: label(b),
            gap: Math.round((gap / lineLen) * 100) + "%", text: ctx(),
          });
        }
      }
      // 折り返している段落が、親の幅より狭く抑えられていないか
      const parent = b.parentElement;
      if (wrapped && parent && cs.maxWidth !== "none" && cs.float === "none" && cs.position !== "absolute") {
        const pcs = getComputedStyle(parent);
        const avail = parent.clientWidth - parseFloat(pcs.paddingLeft) - parseFloat(pcs.paddingRight) -
          parseFloat(cs.marginLeft) - parseFloat(cs.marginRight);
        if (/^(block|list-item)$/.test(cs.display) && !/flex|grid/.test(pcs.display) && box.width < avail - 2) {
          problems.push({
            kind: "narrow", where: label(b),
            gap: Math.round(box.width) + "px / " + Math.round(avail) + "px", text: b.textContent.trim().slice(0, 24),
          });
        }
      }
    }
    return { lines, problems };
  });

  console.log(`幅 ${width}px: ${result.lines} 行を調べた。問題 ${result.problems.length} 件`);
  if (result.problems.length > 20) console.log("  （先頭の20件だけ示す）");
  for (const p of result.problems.slice(0, 20)) {
    const what = {
      "early-break": "早すぎる改行",
      br: "文の途中の <br>",
      stretch: "両端揃えで字間が開きすぎる",
      narrow: "段落が親の幅より狭い（max-width）",
      "auto-phrase": "見出し以外に auto-phrase",
    }[p.kind];
    console.log(`  [${what}] ${p.where} ${p.gap || ""} … ${p.text}`);
  }
  failed += result.problems.length;
  await page.close();
}

await browser.close();
server.close();
if (failed) {
  console.error(`check_wrap: ${failed} 件の問題`);
  process.exit(1);
}
console.log("check_wrap: OK");
