#!/usr/bin/env python3
"""Build/refresh the i18n bookkeeping for the ankitov.org site (T-192).

Three jobs, all deterministic and offline:

  ``--rebuild-bundles``  Regenerate ``site/locales/<lc>.json`` from each locale's
                         own pre-rendered page (the authentic, already-reviewed
                         translation) unioned with the English key surface.
                         ``en.json`` is regenerated from the English source.
  ``--write``            Refresh ``i18n-manifest.json`` from the current tree.
                         New keys/pages are recorded; an existing record whose
                         English hash moved is NOT overwritten unless ``--force``
                         (baselining a stale translation would hide it forever).
  ``--report``           Print the staleness report (default; no writes).

Exit codes: 0 ok, 1 findings in ``--report`` (with ``--strict``), 2 usage/IO.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import i18n_lib as lib  # noqa: E402


def rebuild_bundles(site: Path) -> int:
    source = lib.en_surface(site)
    lib.write_json(lib.bundle_path("en", site), source)
    print(f"en: {len(source)} keys from the English homepage")
    rc = 0
    for lc in lib.LOCALES:
        if lc == "en":
            continue
        page = site / lc / "index.html"
        if not page.exists():
            print(f"{lc}: MISSING {page}")
            rc = 1
            continue
        page_html = page.read_text(encoding="utf-8")
        page_keys = lib.extract_keys(page_html)
        inline = (lib.inline_bundle(page_html) or {}).get(lc) or {}
        current = lib.read_json(lib.bundle_path(lc, site)) if lib.bundle_path(lc, site).exists() else {}
        values, from_page, kept, from_inline = {}, 0, 0, 0
        for key in source:
            if page_keys.get(key, "").strip():
                values[key] = lib.clean(page_keys[key])
                from_page += 1
            elif key in lib.DYNAMIC_KEYS and str(inline.get(key, "")).strip():
                # JS-only key: its only translation lives in the inline BUNDLE.
                values[key] = lib.clean(str(inline[key]))
                from_inline += 1
            elif str(current.get(key, "")).strip():
                values[key] = current[key]
                kept += 1
        missing = sorted(set(source) - set(values))
        lib.write_json(lib.bundle_path(lc, site), values)
        note = f"{lc}: {len(values)} keys ({from_page} page, {from_inline} inline, {kept} kept)"
        if missing:
            note += f" — NEEDS TRANSLATION: {', '.join(missing)}"
            rc = 1
        print(note)
    return rc


def refresh_manifest(site: Path, force: bool) -> int:
    manifest = lib.load_manifest(site)
    manifest.setdefault("version", 1)
    manifest.setdefault("source", {}).setdefault("keys", {})
    manifest.setdefault("source", {}).setdefault("pages", {})
    manifest.setdefault("locales", {})
    source = {k: lib.clean(v) for k, v in lib.en_surface(site).items()}
    pages = lib.page_hashes(site)
    blessed, refused = [], []

    for key, text in source.items():
        digest = lib.text_hash(text)
        manifest["source"]["keys"][key] = {"hash": digest, "text": text}
        for lc in lib.LOCALES:
            rec = manifest["locales"].setdefault(lc, {}).setdefault("keys", {})
            path = lib.bundle_path(lc, site)
            bundle = lib.read_json(path) if path.exists() else {}
            value = str(bundle.get(key, ""))
            if not value.strip():
                refused.append(f"{lc}:{key} (missing from bundle)")
                continue
            if lc == "en":
                # English is the source: its own record can never be "stale",
                # it just tracks the current hash.
                rec[key] = {"en": digest, "val": lib.text_hash(value)}
                blessed.append(f"{lc}:{key}")
                continue
            tracked = rec.get(key)
            if tracked and tracked.get("en") != digest and not force:
                refused.append(f"{lc}:{key} (would bless a stale translation)")
                continue
            rec[key] = {"en": digest, "val": lib.text_hash(value)}
            blessed.append(f"{lc}:{key}")

    for page, digest in pages.items():
        manifest["source"]["pages"][page] = {"hash": digest}
        for lc in lib.LOCALES:
            rec = manifest["locales"].setdefault(lc, {}).setdefault("pages", {})
            tracked = rec.get(page)
            if tracked and tracked.get("en") != digest and not force and lc != "en":
                refused.append(f"{lc}:page:{page} (locale copy predates the EN change)")
                continue
            rec[page] = {"en": digest}
            blessed.append(f"{lc}:page:{page}")

    manifest["generated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    lib.write_json(lib.MANIFEST_PATH, manifest)
    print(f"manifest: {len(blessed)} records written, {len(refused)} refused")
    for line in refused[:40]:
        print(f"  refused {line}")
    if len(refused) > 40:
        print(f"  … {len(refused) - 40} more")
    return 1 if refused else 0


def print_report(site: Path, strict: bool) -> int:
    report = lib.analyse(lib.load_manifest(site), site)
    bad = 0
    for lc in lib.LOCALES:
        entry = report[lc]
        counts = {k: len(v) for k, v in entry.items() if isinstance(v, (list, dict))}
        state = "OK" if not any(counts.values()) else "STALE"
        if state != "OK":
            bad += 1
        print(f"{lc:3s} {state:5s} " + " ".join(f"{k}={v}" for k, v in counts.items() if v))
        for bucket in ("stale", "missing", "edited", "untracked", "stale_pages"):
            if entry[bucket]:
                shown = ", ".join(map(str, entry[bucket][:6]))
                more = "" if len(entry[bucket]) <= 6 else f" … (+{len(entry[bucket]) - 6})"
                print(f"      {bucket}: {shown}{more}")
        if entry["mismatch"]:
            key = sorted(entry["mismatch"])[0]
            static, bundle = entry["mismatch"][key]
            print(f"      mismatch: {key} — page={static[:60]!r} bundle={bundle[:60]!r}")
    return 1 if (strict and bad) else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(lib.SITE), help="site directory (default: site/)")
    ap.add_argument("--rebuild-bundles", action="store_true", help="regenerate locales/*.json from the locale pages")
    ap.add_argument("--write", action="store_true", help="refresh i18n-manifest.json from the current tree")
    ap.add_argument("--force", action="store_true", help="with --write: overwrite records whose EN hash moved")
    ap.add_argument("--strict", action="store_true", help="with --report: exit 1 on any finding")
    args = ap.parse_args()
    site = Path(args.site).resolve()
    if not (site / "index.html").exists():
        print(f"error: {site}/index.html not found", file=sys.stderr)
        return 2
    rc = 0
    if args.rebuild_bundles:
        rc |= rebuild_bundles(site)
    if args.write:
        rc |= refresh_manifest(site, args.force)
    if not args.rebuild_bundles and not args.write:
        rc |= print_report(site, args.strict)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
