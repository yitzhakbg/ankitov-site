#!/usr/bin/env python3
"""Write the translation bundles back into the pages (T-192).

The bundles in ``site/locales/<lc>.json`` are the single source of truth for
translated copy. Two things embed that copy, and both are generated from the
bundles by this script:

  * the PRE-RENDERED locale pages (``site/<lc>/index.html``) — every element
    with ``data-i18n`` gets the bundle value written in statically, so a no-JS
    visitor and a JS visitor read the same text;
  * the INLINE ``const BUNDLE`` map present in every page — the on-page
    language switcher translates in place from it without fetching a file.

Both are regenerated, never hand-edited. ``data-i18n-placeholder`` nodes are
left alone: placeholders are UI chrome (search boxes) and are not part of the
copy surface the bundles track.

Orphan bindings (``<span class="nb">``) survive a rewrite: when the element's
current inner text ends in an nb-wrapped suffix and the new value ends in that
same suffix, the suffix is re-wrapped with the new prefix in front of it.

Usage::

    python3 scripts/i18n_apply.py            # pages + inline bundles
    python3 scripts/i18n_apply.py --pages    # pre-rendered locale pages only
    python3 scripts/i18n_apply.py --inline   # inline const BUNDLE only
    python3 scripts/i18n_apply.py --check    # report drift, write nothing
"""

from __future__ import annotations

import argparse
import html as html_mod
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import i18n_lib as lib  # noqa: E402

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
NB_RE = re.compile(r"(?P<lead>\s*)(?P<pre>[^<]*)<span class=\"nb\">(?P<nb>[^<]*)</span>(?P<tail>\s*)$", re.DOTALL)


def _tag_end(src: str, pos: int) -> int:
    """Index of the ``>`` closing the tag starting at ``pos`` (quote-aware)."""
    quote = ""
    i = pos
    while i < len(src):
        ch = src[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == ">":
            return i
        i += 1
    raise ValueError("unterminated tag")


def _find_close(src: str, start: int, tag: str) -> tuple[int, int]:
    """Locate the matching ``</tag>`` for a tag whose content starts at ``start``.

    Returns ``(content_end, tag_end)``. Same-name nesting is counted.
    """
    opener = re.compile(rf"<{re.escape(tag)}(?=[\s/>])", re.IGNORECASE)
    closer = re.compile(rf"</{re.escape(tag)}\s*>", re.IGNORECASE)
    depth, pos = 1, start
    while pos < len(src):
        nxt_open = opener.search(src, pos)
        nxt_close = closer.search(src, pos)
        if not nxt_close:
            raise ValueError(f"unclosed <{tag}>")
        if nxt_open and nxt_open.start() < nxt_close.start():
            depth += 1
            pos = nxt_open.end()
            continue
        depth -= 1
        if depth == 0:
            return nxt_close.start(), nxt_close.end()
        pos = nxt_close.end()
    raise ValueError(f"unclosed <{tag}>")


def element_spans(src: str) -> list[dict]:
    """Every element carrying ``data-i18n`` — its key and inner-content range."""
    out, pos = [], 0
    needle = 'data-i18n="'
    while True:
        at = src.find(needle, pos)
        if at < 0:
            return out
        key_start = at + len(needle)
        key_end = src.index('"', key_start)
        key = src[key_start:key_end]
        pos = key_end
        tag_start = src.rfind("<", 0, at)
        if tag_start < 0:
            continue
        m = re.match(r"<([a-zA-Z][\w:-]*)", src[tag_start:])
        if not m:
            continue
        tag = m.group(1).lower()
        gt = _tag_end(src, tag_start)
        if src[tag_start:gt].rstrip().endswith("/") or tag in VOID:
            # Void/self-closing node: the translation lives in content="…".
            tag_text = src[tag_start:gt + 1]
            cm = re.search(r'content="([^"]*)"', tag_text)
            span = {"key": key, "tag": tag, "from": gt + 1, "to": gt + 1, "empty": True}
            if cm:
                span["attr_from"] = tag_start + cm.start(1)
                span["attr_to"] = tag_start + cm.end(1)
            out.append(span)
            continue
        content_end, _ = _find_close(src, gt + 1, tag)
        out.append({"key": key, "tag": tag, "from": gt + 1, "to": content_end, "empty": False})
        pos = content_end


def render_inner(old_inner: str, value: str) -> str:
    """Replacement inner HTML for one element, preserving an nb suffix."""
    m = NB_RE.match(old_inner)
    if m:
        suffix = m.group("nb").strip()
        if suffix and value.endswith(suffix):
            prefix = value[: -len(suffix)]
            return (
                f"{m.group('lead')}{html_mod.escape(prefix, quote=False)}"
                f'<span class="nb">{html_mod.escape(suffix, quote=False)}</span>{m.group("tail")}'
            )
    return html_mod.escape(value, quote=False)


def apply_page_text(page: Path, bundle: dict) -> int:
    """Write bundle values into one page's data-i18n nodes. Returns change count."""
    src = page.read_text(encoding="utf-8")
    spans = element_spans(src)
    edits: list[tuple[int, int, str]] = []
    for span in spans:
        key = span["key"]
        value = bundle.get(key)
        if not value:
            continue
        if span["empty"]:
            if "attr_from" not in span:
                continue  # void node without a content attribute (e.g. img alt)
            current = src[span["attr_from"]:span["attr_to"]]
            if lib.clean(html_mod.unescape(current)) == lib.clean(str(value)):
                continue
            edits.append((span["attr_from"], span["attr_to"],
                          html_mod.escape(lib.clean(str(value)), quote=True)))
            continue
        old_inner = src[span["from"]:span["to"]]
        old_text = lib.clean(html_mod.unescape(re.sub(r"<[^>]+>", "", old_inner)))
        if old_text == lib.clean(str(value)):
            continue  # equal as text; only entity/markup encoding differs
        edits.append((span["from"], span["to"], render_inner(old_inner, lib.clean(str(value)))))
    for start, end, new in sorted(edits, reverse=True):
        src = src[:start] + new + src[end:]
    if edits:
        page.write_text(src, encoding="utf-8")
    return len(edits)


def inline_drift(page: Path, bundles: dict) -> dict:
    """``{lc: [key…]}`` where a page's inline BUNDLE disagrees with the bundles."""
    data = lib.inline_bundle(page.read_text(encoding="utf-8"))
    if data is None:
        return {}
    out: dict = {}
    for lc, bundle in bundles.items():
        section = data.get(lc) or {}
        bad = [k for k, v in bundle.items() if lib.clean(str(section.get(k, ""))) != lib.clean(str(v))]
        if bad or set(bundle) - set(section):
            out[lc] = sorted(set(bad) | (set(bundle) - set(section)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(lib.SITE))
    ap.add_argument("--pages", action="store_true", help="pre-rendered locale pages only")
    ap.add_argument("--inline", action="store_true", help="inline const BUNDLE only")
    ap.add_argument("--check", action="store_true", help="report drift, write nothing")
    ap.add_argument("--locales", default="", help="comma-separated subset (default: all)")
    args = ap.parse_args()
    site = Path(args.site).resolve()
    do_pages = args.pages or not args.inline
    do_inline = args.inline or not args.pages
    wanted = [lc for lc in (args.locales.split(",") if args.locales else lib.LOCALES) if lc]
    bundles = lib.all_bundles(site)

    drift: list[str] = []
    if do_pages:
        for lc in wanted:
            # en/index.html is a pre-rendered copy too — rebuild-bundles reads
            # the EN source from site/index.html, so writing it from en.json
            # keeps the copy in step with no risk of a feedback loop.
            page = site / lc / "index.html"
            if not page.exists() or lc not in bundles:
                drift.append(f"{lc}: no page or bundle")
                continue
            if args.check:
                page_html = page.read_text(encoding="utf-8")
                current = lib.extract_keys(page_html)
                bad = [k for k, v in bundles[lc].items()
                       if current.get(k, "").strip() and lib.clean(current[k]) != lib.clean(v)]
                if bad:
                    drift.append(f"{lc}: {len(bad)} page nodes differ — {', '.join(bad[:6])}")
                og = lib.og_values(page_html)
                for prop, key in lib.OG_META.items():
                    want = bundles[lc].get(key, "")
                    if want.strip() and prop in og and lib.clean(og[prop]) != lib.clean(want):
                        drift.append(f"{lc}: {prop} differs from {key}")
            else:
                n = apply_page_text(page, bundles[lc])
                html = page.read_text(encoding="utf-8")
                og_n = 0
                for prop, key in lib.OG_META.items():
                    want = bundles[lc].get(key, "")
                    if not want.strip():
                        continue
                    updated = lib.replace_og(html, prop, lib.clean(want))
                    if updated != html:
                        html, og_n = updated, og_n + 1
                if og_n:
                    page.write_text(html, encoding="utf-8")
                print(f"{lc}: {n} node(s), {og_n} og tag(s) rewritten")

    if do_inline:
        # The landing page at site/index.html is served at "/" and carries the
        # full 13-locale BUNDLE for its in-place switcher. It is NOT a
        # per-locale page, so it must be refreshed (and checked) explicitly —
        # otherwise it keeps serving the translations it was built with while
        # locales/<lc>.json move on (T-192: this exact page went stale).
        check_pages = [site / "index.html"] + [site / lc / "index.html" for lc in wanted]
        for page in check_pages:
            if not page.exists():
                continue
            if args.check:
                bad = inline_drift(page, bundles)
                rel = page.relative_to(site)
                for other, keys in bad.items():
                    drift.append(f"{rel} vs {other}.json: {len(keys)} key(s) — {', '.join(keys[:6])}")
            else:
                src = page.read_text(encoding="utf-8")
                new = lib.replace_inline_bundle(src, bundles)
                if new != src:
                    page.write_text(new, encoding="utf-8")
                    print(f"{page.relative_to(site)}: inline BUNDLE refreshed")

    if args.check:
        if drift:
            print(f"✋ i18n apply drift — {len(drift)} finding(s):", file=sys.stderr)
            for line in drift[:40]:
                print(f"   {line}", file=sys.stderr)
            return 1
        print("✓ pages and inline bundles match locales/*.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
