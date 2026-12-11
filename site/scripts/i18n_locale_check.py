#!/usr/bin/env python3
"""Locale integrity gate for the ankitov.org site (T-192).

The i18n gate (``i18n_check.py``) proves the *translations* are in sync with
English. This gate proves the *delivery* of those translations is correct for
all 13 locales:

  * ``lang-dir``   ``<html lang="<lc>" dir="ltr|rtl">`` — rtl exactly for he/ar
  * ``hreflang``   the page advertises the full cluster (13 locales + x-default)
                   and its own alternate points at its own URL
  * ``canonical``  rel=canonical and og:url are the locale's own URL
  * ``digits``     Western digits only (policy: whole product surface, ar too —
                   see specs/design/2026-10-15-cultural-localization.md), and
                   every numeral the English copy carries survives translation
  * ``brand``      the product name is never translated, ``Plus`` is never used
                   (premium tier is ``AnkiTov Scholar``)
  * ``video``      the teaser ``OK`` map covers all 13 locales, every locale it
                   claims has its ``/video/teaser-<lc>.mp4`` on disk, and the
                   script keeps its English fallback (never a silent mismatch)
  * ``og``         og:title/og:description exist on every locale page

Exit codes: 0 clean, 1 findings, 2 usage/IO.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import i18n_lib as lib  # noqa: E402

BASE = "https://ankitov.org"
EASTERN_DIGITS = re.compile(r"[\u0660-\u0669\u06F0-\u06F9]")
WESTERN_DIGIT = re.compile(r"\d")
HTML_TAG = re.compile(r"<html\b([^>]*)>", re.IGNORECASE)
ATTR = re.compile(r'(\w[\w:-]*)\s*=\s*"([^"]*)"')
HREFLANG = re.compile(r'<link\b[^>]*rel="alternate"[^>]*hreflang="([^"]+)"[^>]*href="([^"]+)"', re.IGNORECASE)
CANONICAL = re.compile(r'<link\b[^>]*rel="canonical"[^>]*href="([^"]+)"', re.IGNORECASE)
VIDEO_OK = re.compile(r"var OK=\{([^}]*)\}")
VIDEO_PICK = re.compile(r'var src\s*=\s*([^;]+);')


def locale_url(lc: str) -> str:
    return BASE + "/" if lc == "en" else f"{BASE}/{lc}/"


def page_path(site: Path, lc: str) -> Path:
    return site / "index.html" if lc == "en" else site / lc / "index.html"


def check_page(site: Path, lc: str) -> dict[str, list[str]]:
    problems: dict[str, list[str]] = {
        "lang-dir": [], "hreflang": [], "canonical": [], "digits": [],
        "brand": [], "video": [], "og": [], "page": [],
    }
    path = page_path(site, lc)
    if not path.exists():
        problems["page"].append(f"{path} missing")
        return problems
    html = path.read_text(encoding="utf-8")

    # --- lang / dir ------------------------------------------------------
    m = HTML_TAG.search(html)
    if not m:
        problems["lang-dir"].append('no <html> tag')
    else:
        attrs = dict(ATTR.findall(m.group(1)))
        if attrs.get("lang") != lc:
            problems["lang-dir"].append(f'lang="{attrs.get("lang")}" (want "{lc}")')
        want_dir = "rtl" if lc in lib.RTL else "ltr"
        if attrs.get("dir") != want_dir:
            problems["lang-dir"].append(f'dir="{attrs.get("dir")}" (want "{want_dir}")')

    # --- hreflang cluster ------------------------------------------------
    alts = dict(HREFLANG.findall(html))
    missing = [x for x in lib.LOCALES + ["x-default"] if x not in alts]
    if missing:
        problems["hreflang"].append(f"missing alternates: {', '.join(missing)}")
    own = alts.get(lc)
    if own and own != locale_url(lc):
        problems["hreflang"].append(f'own alternate is {own} (want {locale_url(lc)})')
    if alts.get("x-default") not in (None, locale_url("en")):
        problems["hreflang"].append(f"x-default is {alts['x-default']} (want {locale_url('en')})")

    # --- canonical / og:url ---------------------------------------------
    canon = CANONICAL.findall(html)
    if not canon:
        problems["canonical"].append("no rel=canonical")
    elif canon[0] != locale_url(lc):
        problems["canonical"].append(f"canonical is {canon[0]} (want {locale_url(lc)})")
    og_url = re.search(r'<meta\b[^>]*property="og:url"[^>]*content="([^"]*)"', html, re.IGNORECASE)
    if not og_url:
        problems["canonical"].append("no og:url")
    elif og_url.group(1) != locale_url(lc):
        problems["canonical"].append(f"og:url is {og_url.group(1)}")

    # --- digits ----------------------------------------------------------
    if EASTERN_DIGITS.search(html):
        bad = sorted(set(EASTERN_DIGITS.findall(html)))
        problems["digits"].append(f"Eastern-Arabic digits present: {''.join(bad)}")
    # numeral preservation: the locale bundle must carry a numeral for every
    # key whose English source carries one
    bundle = lib.read_json(lib.bundle_path(lc, site)) if lib.bundle_path(lc, site).exists() else {}
    source = lib.en_surface(site)
    for key, en_text in source.items():
        if not WESTERN_DIGIT.search(en_text):
            continue
        value = str(bundle.get(key, ""))
        if value and not WESTERN_DIGIT.search(value):
            problems["digits"].append(f"{key}: English has a numeral, {lc} dropped it")

    # --- brand -----------------------------------------------------------
    title = str(bundle.get("site.title", ""))
    if "AnkiTov" not in title:
        problems["brand"].append("site.title does not carry the untranslated product name")
    if re.search(r"\bPlus\b", html):
        problems["brand"].append("'Plus' appears — the premium tier is 'AnkiTov Scholar'")

    # --- og ---------------------------------------------------------------
    og = lib.og_values(html)
    if not og.get("og:title", "").strip():
        problems["og"].append("og:title empty")
    if not og.get("og:description", "").strip():
        problems["og"].append("og:description empty")

    # --- video wiring ----------------------------------------------------
    ok = VIDEO_OK.search(html)
    if not ok:
        problems["video"].append("no teaser OK map")
    else:
        claimed = {pair.split(":")[0].strip().strip('"\'') for pair in ok.group(1).split(",")}
        unclaimed = [x for x in lib.LOCALES if x not in claimed]
        if unclaimed:
            problems["video"].append(f"OK map omits {', '.join(unclaimed)}")
        # Only this page's own asset matters: a page never selects another
        # locale's video (it falls back to English).
        asset = site / "img" / "teaser.mp4" if lc == "en" else site / "video" / f"teaser-{lc}.mp4"
        if lc in claimed and not asset.exists():
            problems["video"].append(f"OK claims {lc} but {asset.relative_to(site)} is missing")
    pick = VIDEO_PICK.search(html)
    if not pick:
        problems["video"].append("no swap() source selection")
    else:
        expr = pick.group(1)
        if "/img/teaser.mp4" not in expr:
            problems["video"].append("swap() has no English fallback source")
        if "/video/teaser-" not in expr:
            problems["video"].append("swap() never selects a localized video")
    compact = re.sub(r"\s+", "", html)
    if "location.pathname.match" not in compact or "[a-z]{2}" not in compact:
        problems["video"].append("swap() does not derive the locale from the path")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(lib.SITE), help="site directory (default: site/)")
    ap.add_argument("--verbose", action="store_true", help="print a per-locale video/locale summary")
    args = ap.parse_args()
    site = Path(args.site).resolve()
    if not (site / "index.html").exists():
        print(f"error: {site}/index.html not found", file=sys.stderr)
        return 2

    total = 0
    for lc in lib.LOCALES:
        problems = check_page(site, lc)
        failing = {k: v for k, v in problems.items() if v}
        total += sum(len(v) for v in failing.values())
        if failing:
            print(f"  {lc:3s} FAIL " + " ".join(f"{k}={len(v)}" for k, v in failing.items()))
            for bucket, items in failing.items():
                for item in items[:6]:
                    print(f"      {bucket}: {item}")
        elif args.verbose:
            print(f"  {lc:3s} ok   lang={lc} dir={'rtl' if lc in lib.RTL else 'ltr'} "
                  f"video={'/img/teaser.mp4' if lc == 'en' else f'/video/teaser-{lc}.mp4'}")

    if total:
        print()
        print(f"✋ locale integrity gate FAILED — {total} finding(s)")
        return 1
    print(f"✓ locale integrity gate clean — {len(lib.LOCALES)} locales: "
          f"lang/dir, hreflang, canonical, digits, brand, video wiring, og")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
