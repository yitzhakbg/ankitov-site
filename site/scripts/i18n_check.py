#!/usr/bin/env python3
"""Stale-locale gate for the ankitov.org site (T-192).

Fails when the English copy and the 12 translated locales have drifted apart:

  * ``stale``       an English key changed after the locale was translated
  * ``missing``     an English key has no translation in a locale bundle
  * ``edited``      a locale value was changed outside the pipeline (no record)
  * ``untracked``   the key/page has no manifest record at all
  * ``stale_pages`` a pre-rendered locale page predates the English page
  * ``mismatch``    a locale page's static text differs from its bundle value —
                    no-JS and JS visitors would read different copy
  * ``page_missing``a data-i18n key exists in English but not on a locale page

Fix: ``python3 scripts/i18n_translate.py --openrouter`` (needs
``OPENROUTER_API_KEY``), review ``locales/review/<date>-diff.md``, then
``python3 scripts/i18n_manifest.py --write``.

Exit codes: 0 clean, 1 findings, 2 the manifest is missing.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import i18n_lib as lib  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(lib.SITE), help="site directory (default: site/)")
    ap.add_argument("--quiet", action="store_true", help="only print failing locales")
    args = ap.parse_args()
    site = Path(args.site).resolve()
    if not lib.MANIFEST_PATH.exists() and not (site / "locales" / "i18n-manifest.json").exists():
        print("✋ i18n gate: no i18n-manifest.json — run scripts/i18n_manifest.py --write", file=sys.stderr)
        return 2
    report = lib.analyse(lib.load_manifest(site), site)
    source = report["_source"]["keys"]

    failures: list[str] = []
    for lc in lib.LOCALES:
        entry = report[lc]
        page = site / lc / "index.html"
        page_keys = lib.extract_keys(page.read_text(encoding="utf-8")) if page.exists() else {}
        # Dynamic keys (dl.*) are written by JS at runtime and never appear as
        # data-i18n nodes in a static page, so they cannot be "missing" there.
        entry["page_missing"] = sorted(set(source) - set(page_keys) - set(lib.DYNAMIC_KEYS))
        problems = {k: v for k, v in entry.items() if v}
        if not problems:
            if not args.quiet:
                print(f"  {lc:3s} ok")
            continue
        failures.append(lc)
        print(f"  {lc:3s} FAIL " + " ".join(f"{k}={len(v)}" for k, v in problems.items()))
        for bucket, items in problems.items():
            if isinstance(items, dict):
                # mismatch / og carry {key: (have, want)} pairs
                for key, pair in sorted(items.items())[:5]:
                    have, want = pair if isinstance(pair, tuple) else (pair, "")
                    print(f"      {bucket} {key}: have={str(have)[:50]!r} want={str(want)[:50]!r}")
                if len(items) > 5:
                    print(f"      {bucket}: … (+{len(items) - 5})")
            else:
                shown = ", ".join(map(str, items[:5]))
                more = "" if len(items) <= 5 else f" … (+{len(items) - 5})"
                print(f"      {bucket}: {shown}{more}")

    if failures:
        print()
        print(f"✋ i18n gate FAILED — {len(failures)}/{len(lib.LOCALES)} locales stale: {', '.join(failures)}")
        print("   An English copy change must land with its translations in the same change.")
        print("   Run: python3 scripts/i18n_translate.py --openrouter && python3 scripts/i18n_manifest.py --write")
        return 1
    print(f"✓ i18n gate clean — {len(lib.LOCALES)} locales in sync with {len(source)} English keys")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
