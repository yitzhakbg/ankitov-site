#!/usr/bin/env python3
"""Orphaned-word gate for the AnkiTov site (T-188).

An "orphan" is a block text element whose last rendered line is exactly one
word — the classic typographic wart that reads as sloppy on a marketing site.

Scope (T-188):
  * every ``*.html`` page in the site root x viewport widths 390/768/1024/
    1280/1440 (a page that only misbehaves at one width is still broken)
  * served by the site's own ``serve-nocache.py`` (Range support), falling
    back to stdlib ``http.server`` if it is missing
  * wired as a pre-deploy gate in ``deploy.sh``: a deploy is REFUSED while
    findings exist; ``./deploy.sh --force-orphans`` overrides with a loud
    warning. CI gate on ``*.html``/``styles.css`` PRs rides T-189 (the site's
    future repo home).

Hyphen-split compounds (owner amendment 2026-10-26): a hyphenated word
  ("word-word") rendering across 2+ lines is a finding — hyphenated words
  never split; bind with ``<span class="nb">``.

Doctrine for FIXING orphans — do not fight this gate by other means:
  * ``text-wrap: pretty`` globally (already in ``styles.css``)
  * ``<span class="nb">...</span>`` nowrap spans for fragile phrases
  * NEVER bare ``&nbsp;`` — Chromium breaks AT nbsp under ``text-wrap:pretty``
    (verified 2026-10-25)

SVG foreign-content guard (T-198):
  The HTML parser ejects HTML-namespace tags (``<span>``, ``<div>``, ``<p>``,
  ...) out of SVG foreign content — everything after them inside the ``<svg>``
  silently becomes ordinary HTML, destroying the chart (P0-1, site critique
  2026-10-26: ``<span class="nb">`` inside ``<svg><text>`` ejected all six
  ``.decay-label`` annotations). Two independent layers:
    * static source scan — any HTML breakout tag inside ``<svg>`` source is a
      finding. A DOM-only check cannot see the cause: after parsing, the
      offending tag is an ordinary HTML sibling of the ``<svg>``. Content
      inside ``<foreignObject>`` is a legal HTML integration point and is
      exempt; comments and CDATA sections are skipped.
    * DOM check per page x width — every ``.decay-label`` must live inside an
      ``<svg>`` (``ownerSVGElement`` set) and render within its bounding box,
      and no HTML-namespace span/div/p may sit inside an ``<svg>`` outside a
      ``<foreignObject>``.

Self-test (proves the detector without touching the real site):
  python3 scripts/check-orphans.py --selftest
  Serves ``tests/fixtures/orphan-fixture.html`` — an intentional orphan plus a
  control paragraph — and expects exactly one finding (the orphan, at every
  tested width) and nothing else. Also serves
  ``tests/fixtures/svg-breakout-fixture.html`` (T-198): the ``<span>`` inside
  ``<svg>`` must be flagged by the static layer, the ejected ``.decay-label``s
  by the DOM layer, and the control ``<svg>`` must stay clean.
  Exit 0 = detector sane.

Runtime: playwright + Chromium. If this python lacks playwright and ``uv`` is
available, the script re-execs itself under ``uv run --with playwright``
(browser binaries come from the shared ms-playwright cache). A gate that
cannot run must fail CLOSED.

Exit codes: 0 = clean pass | 1 = findings (or selftest mismatch) |
2 = gate could not run (environment error).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

WIDTHS_DEFAULT = [390, 768, 1024, 1280, 1440]

# HTML-namespace tags that break out of SVG foreign content when the HTML
# parser meets them inside <svg> (P0-1 class). Everything AFTER such a tag
# inside the <svg> silently becomes ordinary HTML.
SVG_BREAKOUT_TAGS = ("span", "div", "p")

# Detector: ported from the 2026-10-25 orphan sweep (/tmp/orphan-sweep.py),
# minus its dead selector variable, with a guard for elements whose words all
# report null rects. Semantics are unchanged: cluster word rects into lines by
# top coordinate (3px), flag an element when its LAST rendered line holds
# exactly one word and the element renders at least two lines.
DETECT_JS = r"""
() => {
  const out = [];
  const els = document.querySelectorAll(
    'p, h1,h2,h3,h4,h5,h6, li, blockquote, figcaption, dt, dd, summary, td, th, label');
  for (const el of els) {
    if (!(el.offsetWidth > 0 && el.offsetHeight > 0)) continue;
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    // Text nodes this element renders directly (skip nested block children).
    const textNodes = [];
    const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
      acceptNode(n) {
        let p = n.parentElement;
        while (p && p !== el) {
          const d = getComputedStyle(p).display;
          if (d === 'block' || d === 'flex' || d === 'list-item' || d === 'table-cell') {
            return NodeFilter.FILTER_REJECT;
          }
          p = p.parentElement;
        }
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    let n;
    while ((n = tw.nextNode())) textNodes.push(n);
    const words = [];
    for (const node of textNodes) {
      const re = /\S+/g;
      let m;
      while ((m = re.exec(node.textContent))) {
        words.push({node, start: m.index, end: m.index + m[0].length, t: m[0]});
      }
    }
    if (words.length < 2) continue;
    const range = document.createRange();
    const tops = [];
    for (const w of words) {
      range.setStart(w.node, w.start);
      range.setEnd(w.node, w.end);
      const rects = range.getClientRects();
      if (!rects.length) { tops.push(null); w.top = null; continue; }
      tops.push(rects[0].top);
      w.top = rects[0].top;
      w.left = rects[0].left;
      w.right = rects[0].right;
      w.width = rects[0].width;
    }
    // Cluster word tops into rendered lines (within 3px).
    const lines = [];
    // Line-grouping tolerance: inline children with their own font metrics
    // (<code>, <sub>, <sup>…) render on the SAME visual line but their
    // client-rect tops sit a few px below the surrounding text (T-198: a
    // <code> inside an nb-bound tail fragmented into its own "line" and
    // looked like a single-word last line). Scale the tolerance with the
    // element's line-height — real distinct lines are a full line-height
    // apart, so this can never merge two real lines.
    const lhPx = parseFloat(style.lineHeight);
    const groupTol = Math.max(3, (isNaN(lhPx) ? 24 : lhPx) * 0.35);
    for (const t of tops) {
      if (t === null) continue;
      const line = lines.find(L => Math.abs(L.top - t) < groupTol);
      if (line) line.count++;
      else lines.push({top: t, count: 1});
    }
    lines.sort((a, b) => a.top - b.top);
    if (lines.length < 2) continue;
    const lineIdxOf = w => (w.top === null ? -1 : lines.findIndex(L => Math.abs(L.top - w.top) < groupTol));

    // ---- Class 3: sentence-split orphan (owner rule 2026-11-05) ----
    // A sentence that starts partway along a line, spills onto the next
    // line, and would fit entirely on a single line — it should have
    // started on the next line. Fix doctrine: wrap the whole sentence in
    // <span class="nb"> (nowrap) so it moves to the next line as a unit.
    {
      const contentW = el.clientWidth
        - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0);
      // space-width estimate: first measurable same-line adjacent gap
      let space = 0;
      for (let i = 0; i + 1 < words.length; i++) {
        if (words[i].top === null || words[i + 1].top === null) continue;
        if (lineIdxOf(words[i]) === lineIdxOf(words[i + 1]) && words[i + 1].left > words[i].right) {
          space = words[i + 1].left - words[i].right;
          break;
        }
      }
      if (!space) space = (parseFloat(style.fontSize) || 16) * 0.25;
      const pushSentence = (a, b) => {
        if (b - a < 1) return;                                    // need >= 2 words
        if (lineIdxOf(words[a]) === lineIdxOf(words[b])) return;  // already one line
        if (a === 0 || lineIdxOf(words[a - 1]) !== lineIdxOf(words[a])) return; // must start mid-line
        let wsum = 0;
        for (let i = a; i <= b; i++) wsum += (words[i].width || 0);
        if (wsum + (b - a) * space > contentW) return;            // would not fit on one line
        range.setStart(words[a].node, words[a].start);
        range.setEnd(words[b].node, words[b].end);
        out.push({
          kind: 'sentence-split',
          tag: el.tagName.toLowerCase(),
          cls: (el.className || '').toString().slice(0, 80),
          text: el.textContent.trim().replace(/\s+/g, ' ').slice(0, 140),
          orphan: range.toString().trim().replace(/\s+/g, ' ').slice(0, 90)
        });
      };
      let s = 0;
      for (let i = 0; i < words.length; i++) {
        if (/[.!?…]["')\]]?$/.test(words[i].t) || i === words.length - 1) {
          pushSentence(s, i);
          s = i + 1;
        }
      }
    }

    // ---- Class 4: hyphen-split compound (owner amendment 2026-10-26) ----
    // A hyphenated word — letters/digits joined by hyphens ("word-word",
    // "state-of-the-art") — must NEVER render across 2+ lines: Chromium
    // happily breaks after the hyphen. Fix doctrine: bind with
    // <span class="nb">...</span> so it moves to the next line as a unit.
    // Token pattern deliberately EXCLUDES URLs, timestamps and dotted
    // handles (anything with '.', '/', ':') — only pure word-word forms.
    for (const w of words) {
      if (w.top === null) continue;
      if (!/^[\p{L}\p{N}]+(?:[-\u2010\u2011][\p{L}\p{N}]+)+$/u.test(w.t)) continue;
      range.setStart(w.node, w.start);
      range.setEnd(w.node, w.end);
      const hrects = range.getClientRects();
      const htops = [];
      for (const r of hrects) {
        if (!htops.some(t => Math.abs(t - r.top) < groupTol)) htops.push(r.top);
      }
      if (htops.length < 2) continue;
      out.push({
        kind: 'hyphen-split',
        tag: el.tagName.toLowerCase(),
        cls: (el.className || '').toString().slice(0, 80),
        text: el.textContent.trim().replace(/\s+/g, ' ').slice(0, 140),
        orphan: w.t
      });
    }

    // ---- Class 1/2: single-word last rendered line ----
    const last = lines[lines.length - 1];
    if (last.count !== 1) continue;
    let idx = 0;
    const lastWords = [];
    for (const w of words) {
      const t = tops[idx++];
      if (t !== null && Math.abs(t - last.top) < groupTol) lastWords.push(w);
    }
    if (!lastWords.length) continue;
    range.setStart(lastWords[0].node, lastWords[0].start);
    range.setEnd(lastWords[0].node, lastWords[0].end);
    out.push({
      tag: el.tagName.toLowerCase(),
      cls: (el.className || '').toString().slice(0, 80),
      text: el.textContent.trim().replace(/\s+/g, ' ').slice(0, 140),
      orphan: range.toString()
    });
  }
  return out;
}
"""


def _blank_regions(text: str, pattern: str, flags: int = 0) -> str:
    """Replace regex matches with same-length whitespace (offsets/lines preserved)."""
    return re.sub(pattern, lambda m: " " * (m.end() - m.start()), text, flags=flags)


def _svg_blocks(text: str) -> list[tuple[int, int]]:
    """(start, end) offsets of each top-level <svg>...</svg> block in `text`.

    Depth-tracked so nested <svg> (rare, but legal) does not terminate the
    outer block early. Offsets refer to `text` as given.
    """
    blocks: list[tuple[int, int]] = []
    depth = 0
    start = 0
    for m in re.finditer(r"<svg\b[^>]*>|</svg\s*>", text, re.I):
        if m.group(0).startswith("</"):
            depth -= 1
            if depth == 0:
                blocks.append((start, m.end()))
        elif depth == 0:
            start = m.start()
            depth = 1
        else:
            depth += 1
    return blocks


def static_svg_findings(site: Path, pages: list[str]) -> list[dict]:
    """Static source scan (T-198 layer 1): HTML breakout tags inside <svg>.

    A DOM-only check cannot see the cause — after parsing, the offending tag
    is an ordinary HTML sibling of the <svg>. This scan reads the SOURCE:
    any <span>/<div>/<p> opening tag inside an <svg> block is a finding.
    Exempt: content inside <foreignObject> (the legal HTML integration
    point), comments, and CDATA sections.
    """
    findings: list[dict] = []
    breakout_re = re.compile(r"<(" + "|".join(SVG_BREAKOUT_TAGS) + r")(?=[\s>/])", re.I)
    for pg in pages:
        path = site / pg
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            findings.append({"page": pg, "kind": "svg-static-error",
                             "tag": "file", "cls": "", "orphan": "",
                             "text": f"unreadable: {e}"})
            continue
        # Neutralise comments / CDATA with same-length whitespace so that
        # reported line numbers stay true.
        text = _blank_regions(raw, r"<!--.*?-->", re.S)
        text = _blank_regions(text, r"<!\[CDATA\[.*?\]\]>", re.S)
        for start, end in _svg_blocks(text):
            block = text[start:end]
            # Blank foreignObject regions (same-length) — legal HTML there.
            block = _blank_regions(block, r"<foreignObject\b.*?</foreignObject\s*>",
                                   re.I | re.S)
            for m in breakout_re.finditer(block):
                line = text.count("\n", 0, start + m.start()) + 1
                findings.append({
                    "page": pg,
                    "kind": "svg-static-breakout",
                    "tag": m.group(1).lower(),
                    "cls": "",
                    "orphan": "",
                    "text": f"{path.name}:{line} <{m.group(1).lower()}> inside <svg>",
                })
    return findings


SVG_DOM_JS = r"""
() => {
  const out = [];
  const TOL = 2; // px slack for sub-pixel rounding
  const XHTML = 'http://www.w3.org/1999/xhtml';
  // 1) Every .decay-label must live inside an <svg> and render within its
  //    bounding box (T-198 layer 2 — catches the EJECTED-label symptom).
  document.querySelectorAll('.decay-label').forEach(el => {
    const svg = el.ownerSVGElement;
    const info = {
      tag: el.tagName.toLowerCase(),
      cls: (el.getAttribute('class') || ''),
      text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 140),
      orphan: ''
    };
    if (!svg) {
      out.push({kind: 'svg-label-ejected', ...info});
      return;
    }
    const sr = svg.getBoundingClientRect();
    if (!(sr.width > 0 && sr.height > 0)) return; // svg not rendered
    const lr = el.getBoundingClientRect();
    if (lr.width > 0 && lr.height > 0 &&
        (lr.left < sr.left - TOL || lr.right > sr.right + TOL ||
         lr.top < sr.top - TOL || lr.bottom > sr.bottom + TOL)) {
      out.push({kind: 'svg-label-outside', ...info});
    }
  });
  // 2) No HTML-namespace span/div/p inside an <svg> outside <foreignObject>
  //    (catches breakouts that reach the DOM by any route).
  document.querySelectorAll('svg span, svg div, svg p').forEach(el => {
    if (el.namespaceURI !== XHTML) return;
    if (el.closest('foreignObject')) return;
    out.push({
      kind: 'svg-html-breakout',
      tag: el.tagName.toLowerCase(),
      cls: (el.getAttribute('class') || ''),
      text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 140),
      orphan: ''
    });
  });
  return out;
}
"""


def die(msg: str, code: int = 2) -> "None":
    print(f"check-orphans: {msg}", file=sys.stderr)
    sys.exit(code)


def bootstrap_playwright() -> None:
    """Ensure playwright is importable; re-exec under uv if needed (fail closed)."""
    try:
        import playwright  # noqa: F401
        return
    except ModuleNotFoundError:
        pass
    if os.environ.get("ORPHANS_NO_UV") != "1" and shutil.which("uv"):
        os.execvp("uv", ["uv", "run", "--with", "playwright",
                         sys.executable, __file__, *sys.argv[1:]])
        # execvp never returns
    die("playwright is not installed for this python and no 'uv' fallback.\n"
        "  install once:   python3 -m pip install playwright\n"
        "                  python3 -m playwright install chromium\n"
        "  or rely on uv:  ensure 'uv' is on PATH (gate self-bootstraps via it)\n"
        "  (deploy.sh refuses to deploy while the gate cannot run — override\n"
        "   with ./deploy.sh --force-orphans if you truly must)", 2)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_server(site: Path, port: int) -> subprocess.Popen:
    """Serve `site` on 127.0.0.1:port, preferring the site's own no-cache server."""
    serve = site / "serve-nocache.py"
    cmd = ([sys.executable, str(serve), str(port), "127.0.0.1"]
           if serve.exists() else
           [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"])
    return subprocess.Popen(cmd, cwd=str(site),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_healthy(port: int, first_page: str, timeout_s: float = 10.0) -> bool:
    url = f"http://127.0.0.1:{port}/{first_page}"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    return False


async def sweep(site: Path, pages: list[str], widths: list[int], port: int) -> list[dict]:
    from playwright.async_api import async_playwright

    findings: list[dict] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            for width in widths:
                page = await browser.new_page(viewport={"width": width, "height": 900})
                for pg in pages:
                    await page.goto(f"http://127.0.0.1:{port}/{pg}",
                                    wait_until="networkidle", timeout=30_000)
                    await page.wait_for_timeout(300)
                    for hit in await page.evaluate(DETECT_JS):
                        findings.append({"page": pg, "width": width, **hit})
                    for hit in await page.evaluate(SVG_DOM_JS):
                        findings.append({"page": pg, "width": width, **hit})
                await page.close()
        finally:
            await browser.close()
    return findings


def merge(findings: list[dict]) -> list[dict]:
    """Dedupe identical findings, unioning the widths each one appears at."""
    merged: dict[tuple, dict] = {}
    for f in findings:
        key = (f["page"], f.get("kind", ""), f["tag"], f["cls"], f["text"], f["orphan"])
        entry = merged.setdefault(key, {**f, "widths": set()})
        entry["widths"].add(f["width"])
    return sorted(merged.values(), key=lambda e: (e["page"], min(e["widths"]), e["orphan"]))


def report(findings: list[dict], widths: list[int], pages: list[str]) -> None:
    if not findings:
        print(f"NO ORPHANS — {len(pages)} page(s) x {widths} widths: clean")
        return
    print(f"ORPHANS FOUND: {len(findings)} finding(s) (single-word last line / sentence-split / hyphen-split)\n")
    for e in findings:
        w = ",".join(str(x) for x in sorted(e["widths"]))
        kind = e.get("kind", "")
        if kind == "svg-static-breakout":
            print(f"{e['page']} [{w}px] SVG BREAKOUT (source): {e['text']}")
        elif kind == "svg-html-breakout":
            print(f"{e['page']} [{w}px] SVG BREAKOUT (DOM): <{e['tag']} class={e['cls']!r}> "
                  f"inside <svg> outside <foreignObject>: {e['text']!r}")
        elif kind == "svg-label-ejected":
            print(f"{e['page']} [{w}px] SVG LABEL EJECTED: .{e['cls']} not inside any <svg>: "
                  f"{e['text']!r}")
        elif kind == "svg-label-outside":
            print(f"{e['page']} [{w}px] SVG LABEL OUTSIDE <svg> BOX: .{e['cls']} "
                  f"renders outside its parent <svg>: {e['text']!r}")
        elif kind == "svg-static-error":
            print(f"{e['page']} [{w}px] SVG SCAN ERROR: {e['text']}")
        elif kind == "hyphen-split":
            print(f"{e['page']} [{w}px] HYPHEN-SPLIT: {e['orphan']!r} renders across "
                  f"2+ lines in <{e['tag']} class={e['cls']!r}>")
            print(f"   text: {e['text']}")
        else:
            print(f"{e['page']} [{w}px] <{e['tag']} class={e['cls']!r}> orphan={e['orphan']!r}")
            print(f"   text: {e['text']}")
    print("\nFix doctrine: text-wrap: pretty (global) + <span class=\"nb\"> "
          "nowrap spans for fragile phrases. NEVER bare &nbsp;.")
    print("SVG doctrine (T-198): never put HTML tags inside <svg> — use SVG "
          "elements or <foreignObject>.")


def selftest(site: Path, widths: list[int], port: int) -> int:
    """Gate must fail on each fixture exactly as specified, and only there."""
    problems: list[str] = []

    # ---- Fixture 1: intentional orphan (T-188) --------------------------
    fixture = "tests/fixtures/orphan-fixture.html"
    if not (site / fixture).exists():
        die(f"selftest fixture missing: {site / fixture}")
    merged = merge(asyncio.run(sweep(site, [fixture], widths, port)))
    if len(merged) != 1:
        problems.append(f"orphan fixture: expected exactly 1 finding, got {len(merged)}: {merged!r}")
    else:
        e = merged[0]
        if e["orphan"] != "orphan":
            problems.append(f"orphan fixture: flagged wrong orphan word: {e['orphan']!r}")
        if e["tag"] != "p":
            problems.append(f"orphan fixture: flagged wrong element: <{e['tag']}>")
        if sorted(e["widths"]) != sorted(widths):
            problems.append(f"orphan fixture: not detected at all widths: {sorted(e['widths'])}")

    # ---- Fixture 2: hyphen-split compound (T-188 amendment 2026-10-26) --
    # The narrow-container compound MUST split at a hyphen and be flagged at
    # every width; the same compound bound in <span class="nb"> must stay
    # clean (and the control's two-word last line keeps Class 1/2 silent).
    hyphen_fixture = "tests/fixtures/hyphen-fixture.html"
    if not (site / hyphen_fixture).exists():
        die(f"selftest fixture missing: {site / hyphen_fixture}")
    hmerged = merge(asyncio.run(sweep(site, [hyphen_fixture], widths, port)))
    hsplits = [f for f in hmerged if f.get("kind") == "hyphen-split"]
    if len(hsplits) != 1:
        problems.append(f"hyphen fixture: expected exactly 1 hyphen-split, got {len(hsplits)}: {hmerged!r}")
    else:
        e = hsplits[0]
        if e["orphan"] != "state-of-the-art":
            problems.append(f"hyphen fixture: flagged wrong compound: {e['orphan']!r}")
        if sorted(e["widths"]) != sorted(widths):
            problems.append(f"hyphen fixture: not detected at all widths: {sorted(e['widths'])}")
    h_other = [f for f in hmerged if f.get("kind") != "hyphen-split"]
    if h_other:
        problems.append(f"hyphen fixture: control or unrelated classes fired: {h_other!r}")

    # ---- Fixture 3: SVG breakout (T-198) --------------------------------
    # The <span class="nb"> inside <svg><text> must be flagged by the STATIC
    # layer (source cause); the six .decay-label <text> elements that the
    # HTML parser ejects out of the <svg> must be flagged by the DOM layer
    # (rendered symptom); the control <svg> and the <foreignObject> span
    # must stay clean.
    svg_fixture = "tests/fixtures/svg-breakout-fixture.html"
    if not (site / svg_fixture).exists():
        die(f"selftest fixture missing: {site / svg_fixture}")
    static = static_svg_findings(site, [svg_fixture])
    static_breakouts = [f for f in static if f["kind"] == "svg-static-breakout"]
    if len(static_breakouts) != 1:
        problems.append(f"svg fixture: static layer expected exactly 1 breakout, "
                        f"got {len(static_breakouts)}: {static_breakouts!r}")
    elif static_breakouts[0]["tag"] != "span":
        problems.append(f"svg fixture: static layer flagged wrong tag: "
                        f"<{static_breakouts[0]['tag']}>")
    dom = merge(asyncio.run(sweep(site, [svg_fixture], widths, port)))
    ejected = [f for f in dom if f.get("kind") == "svg-label-ejected"]
    dom_breakouts = [f for f in dom if f.get("kind") == "svg-html-breakout"]
    outside = [f for f in dom if f.get("kind") == "svg-label-outside"]
    if len(ejected) != 6:
        problems.append(f"svg fixture: DOM layer expected exactly 6 ejected .decay-label, "
                        f"got {len(ejected)}: {ejected!r}")
    elif [sorted(e["widths"]) for e in ejected] != [sorted(widths)] * 6:
        problems.append("svg fixture: ejected labels not flagged at all widths")
    if dom_breakouts:
        problems.append(f"svg fixture: DOM layer must not flag breakouts the parser "
                        f"already ejected (static layer's job): {dom_breakouts!r}")
    if outside:
        problems.append(f"svg fixture: control label flagged outside its <svg>: {outside!r}")

    if problems:
        for p in problems:
            print(f"SELFTEST FAIL: {p}", file=sys.stderr)
        print("selftest: FAIL (detector did not behave as specified)", file=sys.stderr)
        return 1
    print(f"selftest: PASS — orphan flagged at {widths} (control clean); "
          f"hyphen-split flagged at {widths} (nb-bound control clean); "
          f"SVG breakout flagged statically, 6 ejected .decay-label flagged "
          f"in DOM at {widths} (control + foreignObject clean)")
    return 0


def main() -> None:
    site_default = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(
        description="Orphaned-word gate: block text whose last rendered line is one word.")
    ap.add_argument("--site", type=Path, default=site_default,
                    help=f"site root (default: {site_default})")
    ap.add_argument("--widths", default=",".join(map(str, WIDTHS_DEFAULT)),
                    help="comma-separated viewport widths (default 390,768,1024,1280,1440)")
    ap.add_argument("--pages", default="",
                    help="comma-separated page paths relative to --site "
                         "(default: every *.html in the site root)")
    ap.add_argument("--port", type=int, default=0,
                    help="local server port (default: ephemeral)")
    ap.add_argument("--json", action="store_true",
                    help="machine-readable findings on stdout (for CI)")
    ap.add_argument("--selftest", action="store_true",
                    help="run against tests/fixtures/ and verify gate behavior")
    args = ap.parse_args()

    bootstrap_playwright()  # after parse so --help works without playwright

    site = args.site.resolve()
    if not site.is_dir():
        die(f"site dir not found: {site}")
    try:
        widths = [int(w) for w in str(args.widths).split(",") if w.strip()]
    except ValueError:
        die(f"bad --widths: {args.widths!r}")
    if not widths:
        die("no widths given")

    if args.pages:
        pages = [p.strip() for p in args.pages.split(",") if p.strip()]
    else:
        pages = sorted(p.name for p in site.glob("*.html"))
    if not pages:
        die(f"no *.html pages found in {site}")

    port = args.port or free_port()
    server = start_server(site, port)
    try:
        if not wait_healthy(port, pages[0]):
            die(f"local server did not come up on 127.0.0.1:{port}", 2)
        if args.selftest:
            sys.exit(selftest(site, widths, port))
        findings = merge(asyncio.run(sweep(site, pages, widths, port))
                         + static_svg_findings(site, pages))
        if args.json:
            print(json.dumps({"findings": [
                {**{k: v for k, v in e.items() if k != "widths"},
                 "widths": sorted(e["widths"])} for e in findings],
                "pages": pages, "widths": widths}, indent=2))
        else:
            report(findings, widths, pages)
        sys.exit(1 if findings else 0)
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    main()
