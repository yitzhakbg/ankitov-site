#!/usr/bin/env python3
"""Shared helpers for the site i18n pipeline (T-192).

The landing pages are static with a runtime bundle overlay:

  * every translatable node carries ``data-i18n`` (or ``data-i18n-placeholder``);
  * ``site/locales/<lc>.json`` is fetched at runtime by ``site-i18n.js`` and
    replaces the node's text — the English template text is the no-JS fallback;
  * ``/he/``, ``/de/`` … are pre-rendered copies of the English template with
    the bundle values written in statically (what a no-JS visitor sees).

Nothing in that design records *which* English string a translation was made
from, so an English copy change silently leaves 12 locales showing stale text.
This module is the missing bookkeeping: a content-hash per English key, and a
per-locale record of the English hash each translation corresponds to.

Contract (see ``i18n-manifest.json``):

  ``source.keys[k]      = {"hash": <hash of current EN text>, "text": <EN text>}``
  ``source.pages[p]     = {"hash": <hash of the EN page skeleton>}``
  ``locales[lc].keys[k] = {"en": <EN hash at translation time>, "val": <hash of the locale value>}``
  ``locales[lc].pages[p]= {"en": <EN page hash the locale copy was made from>}``

A key is STALE when ``locales[lc].keys[k]["en"] != source.keys[k]["hash"]``;
EDITED when the value hash no longer matches the recorded one (the bundle was
changed outside the pipeline); MISSING when the key is absent from the bundle.
"""

from __future__ import annotations

import hashlib
import html as html_mod
import json
import re
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

SITE = Path(__file__).resolve().parents[1]
LOCALES_DIR = SITE / "locales"
MANIFEST_PATH = LOCALES_DIR / "i18n-manifest.json"

#: Locale codes, in the order the switcher lists them.
LOCALES = ["en", "fr", "he", "es", "de", "it", "pt", "ru", "zh", "ja", "ko", "ar", "hi"]
RTL = {"he", "ar"}

#: The English template pages that every locale mirrors.
#: index.html drives the runtime bundle; the rest are pre-rendered per locale.
TEMPLATE_PAGES = [
    "index.html",
    "privacy.html",
    "services.html",
    "continuity.html",
    "self-register.html",
]

#: Keys that exist only in the bundle (consumed by inline JS, not by a
#: data-i18n attribute), so they never appear on a static page. Their English
#: source is ``locales/en.json``, which is seeded from the page's inline
#: ``const BUNDLE`` map the first time (see ``i18n_manifest.py --rebuild-bundles``).
DYNAMIC_KEYS = [
    "dl.primary.macos",
    "dl.primary.windows",
    "dl.primary.linux",
    "dl.primary.mobile",
    "deckpacks.count.math",
    "deckpacks.count.science",
    "deckpacks.count.history",
    "deckpacks.count.languages",
]


class _KeyText(HTMLParser):
    """Collect the text content of every element carrying ``data-i18n``.

    ``textContent`` semantics: a nested element's text also belongs to its
    ancestor's key, which is exactly what the runtime swap writes back.
    Void elements (``<meta>``) take their text from ``content``/``placeholder``.
    """

    VOID = {
        "meta", "link", "img", "input", "br", "hr", "source", "area",
        "base", "col", "embed", "param", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str | None]] = []
        self.buffers: list[list[str]] = []
        self.keys: list[str] = []
        self.out: dict[str, str] = {}

    # -- elements ---------------------------------------------------------
    def handle_starttag(self, tag, attrs):  # noqa: D102
        attr = dict(attrs)
        key = attr.get("data-i18n")
        if tag in self.VOID:
            if key:
                self.out[key] = clean(attr.get("content") or attr.get("placeholder") or "")
            return
        self.stack.append((tag, key))
        self.buffers.append([])
        if key:
            self.keys.append(key)

    def handle_startendtag(self, tag, attrs):  # noqa: D102
        self.handle_starttag(tag, attrs)
        if self.stack and self.stack[-1][0] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):  # noqa: D102
        idx = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                idx = i
                break
        if idx is None:
            return
        while len(self.stack) > idx:
            open_tag, key = self.stack.pop()
            buf = self.buffers.pop()
            if key:
                text = clean("".join(buf))
                # Keep the first occurrence: a key duplicated on a page must
                # not silently shadow the earlier text.
                self.out.setdefault(key, text)

    def handle_data(self, data):  # noqa: D102
        for buf in self.buffers:
            buf.append(data)


def clean(text: str) -> str:
    """Normalise text the way the runtime bundle stores it."""
    text = unicodedata.normalize("NFC", text)
    return re.sub(r"\s+", " ", text).strip()


def text_hash(text: str) -> str:
    """Short content hash of normalised text."""
    return hashlib.sha256(clean(text).encode("utf-8")).hexdigest()[:12]


def extract_keys(html: str) -> dict[str, str]:
    """Return ``{data-i18n key: text}`` for one page."""
    parser = _KeyText()
    parser.feed(html)
    parser.close()
    return parser.out


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data: dict) -> None:
    """Write deterministic, diff-friendly JSON (sorted keys, 2-space)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


def en_surface(site: Path = SITE) -> dict[str, str]:
    """The English source of truth for the runtime bundle.

    Data-i18n keys from the English homepage plus the bundle-only dynamic keys
    whose English source is ``locales/en.json``.
    """
    html = (site / "index.html").read_text(encoding="utf-8")
    keys = extract_keys(html)
    en_bundle = read_json(site / "locales" / "en.json")
    inline = (inline_bundle(html) or {}).get("en") or {}
    for key in DYNAMIC_KEYS:
        value = en_bundle.get(key) or inline.get(key)
        if isinstance(value, str) and value.strip():
            keys[key] = clean(value)
    return keys


#: Pages tracked by whole-file hash only (they carry no data-i18n keys). The
#: landing page is tracked key-by-key instead, so hashing it too would flag
#: every copy change as a "page predates the EN change" on top of the real key
#: report.
HASHED_PAGES = [p for p in TEMPLATE_PAGES if p != "index.html"]


def page_hashes(site: Path = SITE) -> dict[str, str]:
    """Content hash per English template page (whole file, whitespace-normalised)."""
    out = {}
    for page in HASHED_PAGES:
        path = site / page
        if path.exists():
            out[page] = text_hash(path.read_text(encoding="utf-8"))
    return out


OG_META = {"og:title": "site.title", "og:description": "site.description"}


def og_values(html: str) -> dict:
    """``{"og:title": text, "og:description": text}`` from a page's meta tags."""
    out = {}
    for prop in OG_META:
        m = re.search(rf'<meta[^>]*property="{re.escape(prop)}"[^>]*content="([^"]*)"', html)
        if m:
            out[prop] = html_mod.unescape(m.group(1))
    return out


def replace_og(html: str, key: str, value: str) -> str:
    """Set one og:* meta tag's content (both attribute orders tolerated)."""
    esc = html_mod.escape(value, quote=True)  # keeps &amp; &#x27; &quot; style
    pattern = rf'(<meta[^>]*property="{re.escape(key)}"[^>]*content=")[^"]*(")'
    if re.search(pattern, html):
        return re.sub(pattern, lambda m: m.group(1) + esc + m.group(2), html, count=1)
    return html


def bundle_path(lc: str, site: Path = SITE) -> Path:
    return site / "locales" / f"{lc}.json"


def load_manifest(site: Path = SITE) -> dict:
    path = site / "locales" / "i18n-manifest.json"
    if not path.exists():
        return {"version": 1, "source": {"keys": {}, "pages": {}}, "locales": {}}
    return read_json(path)


def analyse(manifest: dict, site: Path = SITE) -> dict:
    """Compare the bundles/pages against the manifest.

    Returns ``{locale: {"stale": [...], "missing": [...], "edited": [...],
    "untracked": [...], "stale_pages": [...], "mismatch": {key: (bundle, page)}}}``
    plus the computed English surface under ``"_source"``.
    """
    source_keys = {k: clean(v) for k, v in en_surface(site).items()}
    source_hash = {k: text_hash(v) for k, v in source_keys.items()}
    source_pages = page_hashes(site)
    report: dict = {"_source": {"keys": source_keys, "hashes": source_hash, "pages": source_pages}}

    for lc in LOCALES:
        path = bundle_path(lc, site)
        bundle = read_json(path) if path.exists() else {}
        rec = (manifest.get("locales") or {}).get(lc) or {}
        rec_keys = rec.get("keys") or {}
        rec_pages = rec.get("pages") or {}
        entry = {"stale": [], "missing": [], "edited": [], "untracked": [], "stale_pages": [], "mismatch": {}, "og": {}}
        is_source = lc == "en"  # English is the reference, never "stale"
        for key, en_text in source_keys.items():
            if key not in bundle or not str(bundle[key]).strip():
                entry["missing"].append(key)
                continue
            current = text_hash(en_text)
            tracked = rec_keys.get(key)
            if not tracked:
                entry["untracked"].append(key)
            elif is_source:
                pass  # the source bundle always matches itself
            elif tracked.get("en") != current:
                entry["stale"].append(key)
            elif tracked.get("val") != text_hash(bundle[key]):
                entry["edited"].append(key)
        for page, digest in source_pages.items():
            tracked = rec_pages.get(page)
            if not tracked:
                entry["untracked"].append(f"page:{page}")
            elif tracked.get("en") != digest and not is_source:
                entry["stale_pages"].append(page)
        # Static locale page vs bundle: the pre-rendered copy must show the
        # bundle value, otherwise JS and no-JS visitors see different copy.
        page_file = site / lc / "index.html"
        if page_file.exists():
            page_keys = extract_keys(page_file.read_text(encoding="utf-8"))
            for key, value in bundle.items():
                if key in page_keys and page_keys[key] and clean(page_keys[key]) != clean(str(value)):
                    entry["mismatch"][key] = (clean(page_keys[key]), clean(str(value)))
        # Social-card metadata is a separate static copy of site.title /
        # site.description and drifts the same way.
        if page_file.exists():
            html = page_file.read_text(encoding="utf-8")
            og = og_values(html)
            entry["og"] = {}
            for prop, key in OG_META.items():
                want = bundle.get(key)
                have = og.get(prop)
                if isinstance(want, str) and want.strip() and have is not None and clean(have) != clean(want):
                    entry["og"][prop] = (clean(have), clean(want))
        report[lc] = entry
    return report


def stale_keys(report: dict, lc: str) -> list[str]:
    """Keys a translator run must (re)produce for one locale."""
    entry = report[lc]
    return sorted(set(entry["stale"]) | set(entry["missing"]) | set(entry["edited"]))


# --------------------------------------------------------------------------
# Inline in-page bundle
# --------------------------------------------------------------------------
# Every page also carries a ``const BUNDLE = {...}`` map of all 13 locales so
# the on-page language switcher can translate in place without navigating.
# That is a THIRD copy of the translations (page text, locales/<lc>.json, and
# this inline map) and it drifts the same way. It is generated from
# locales/<lc>.json, which is the single source of truth.

_INLINE_BUNDLE_RE = re.compile(r"^([ \t]*)const BUNDLE = \{.*\};[ \t]*$", re.MULTILINE)


def inline_bundle(html: str) -> dict | None:
    """Return the page's inline ``const BUNDLE`` map, or None if absent."""
    m = _INLINE_BUNDLE_RE.search(html)
    if not m:
        return None
    body = m.group(0).split("=", 1)[1].strip()
    body = body.rstrip(";").strip()
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return None


def replace_inline_bundle(html: str, data: dict) -> str:
    """Rewrite the inline ``const BUNDLE`` line from ``data`` (no-op if absent)."""
    m = _INLINE_BUNDLE_RE.search(html)
    if not m:
        return html
    # Merge INTO the existing key order so a value change is a one-token diff
    # instead of a 130 KB line churn that hides the real edit in review.
    existing = inline_bundle(html) or {}
    merged: dict = {}
    for lc in list(existing) + [k for k in data if k not in existing]:
        src_map = data.get(lc) or {}
        sec = {}
        for key in list((existing.get(lc) or {})) + [k for k in src_map if k not in (existing.get(lc) or {})]:
            if key in src_map:
                sec[key] = src_map[key]
        if sec:
            merged[lc] = sec
    payload = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
    line = f"{m.group(1)}const BUNDLE = {payload};"
    return html[: m.start()] + line + html[m.end():]


def all_bundles(site: Path = SITE) -> dict:
    """``{lc: {key: value}}`` for every locale bundle on disk."""
    out: dict = {}
    for lc in LOCALES:
        path = bundle_path(lc, site)
        if path.exists():
            out[lc] = {k: str(v) for k, v in read_json(path).items()}
    return out
