# ankitov-site

Source of truth for the **ankitov.org** marketing site — a Cloudflare Workers
static-assets deployment (Worker `white-rice-9fa6`, custom domains
`ankitov.org` + `www.ankitov.org`).

## Layout

| Path | What it is |
|------|------------|
| `site/` | The real site (homepage, 12 pre-rendered locale copies, about/blog/community, assets, tooling). This is what deploys. |
| `site/locales/<lc>.json` | **Single source of truth for translations** (13 locales, 104 keys each). |
| `site/locales/i18n-manifest.json` | Content-hash record of what was translated from which English text (T-192). |
| `site/locales/review/` | Per-run translation diffs for the content review lane. |
| `site/scripts/check-orphans.py` | Orphaned-word gate (T-188): a block text element whose last rendered line is exactly one word is a deploy blocker. Widths 390/768/1024/1280/1440. |
| `site/scripts/check-links.py` | Link checker: internal links/anchors must resolve; external links probed (warnings only unless `--strict-external`). |
| `site/scripts/i18n_*.py` | The 13-locale translation pipeline (T-192) — see below. |
| `waiting/` | Retired pre-launch "Coming soon" overlay. Kept for reference; no longer deployed. |

## Deploy doctrine

The community site has been **live since 2026-11-12** (worker
`white-rice-9fa6`). Deploys are gated:

- **Every push to `main` runs CI** (orphan gate, link check, i18n gate).
- **Deploy** runs only when the repo variable `SITE_LAUNCH_ENABLED=='true'`;
  it executes `site/deploy.sh`, which fails closed on orphaned words, stale
  locales, or pre-rendered pages that disagree with `site/locales/*.json`,
  then `wrangler deploy` and curl-verifies the live domain.
- Deploy credentials live only as the `CLOUDFLARE_API_TOKEN` **GitHub Actions
  secret**. No credential is ever committed to this repo.

## CI (`.github/workflows/ci.yml`)

`checks` job, on every push and PR:

1. **Orphan gate** — detector selftest + all `site/*.html` + `waiting/*.html`
   at widths 390/768/1024/1280/1440 (T-188 doctrine: `text-wrap: pretty`
   globally + `<span class="nb">` hard bindings; never bare `&nbsp;` —
   Chromium breaks lines at `&nbsp;` under `text-wrap: pretty`).
2. **Link check** — internal links/anchors hard-fail; external links warn.
3. **i18n gate** — `i18n_check.py` (13 locales in sync with English) and
   `i18n_apply.py --check` (pre-rendered pages match the bundles).

`deploy` job (push to `main`, `SITE_LAUNCH_ENABLED=true`) then deploys
`site/` and curl-verifies `/`, `/deck-packs/` → 200, `/deploy.sh` → 404,
`www` → 301.

## Multilingual pipeline (T-192)

**The problem it solves:** a page carries *four* copies of every translated
string —

1. the rendered text of a `data-i18n="key"` node in `site/index.html` and in
   each pre-rendered `site/<lc>/index.html` (what no-JS visitors read),
2. the runtime bundle `site/locales/<lc>.json` (what `site-i18n.js` swaps in),
3. an inline `const BUNDLE = {…}` map on every page (the in-place language
   switcher),
4. the static `og:title` / `og:description` attributes (social cards).

They drift independently unless one copy is generated from another.
**`site/locales/<lc>.json` is the source of truth; `i18n_apply.py` generates
(1), (3) and (4) from it.**

### The four scripts

| Script | Role |
|--------|------|
| `i18n_lib.py` | Shared library: locale list, RTL set, key extraction, inline-BUNDLE read/write, og read/write, hashing, `analyse()` (the staleness report). |
| `i18n_manifest.py` | `--rebuild-bundles` (regenerate bundles from the locale pages), `--write` (refresh the manifest); with no flag it prints the staleness report (`--strict` exits non-zero on findings). |
| `i18n_check.py` | The CI/deploy **gate**. Exit 0 clean, 1 findings, 2 no manifest. |
| `i18n_translate.py` | OpenRouter translation runner (JSON mode, glossary-aware, tier-aware). Writes bundles + a review artifact. |
| `i18n_apply.py` | The build-time **writer**: pushes bundles into the pages, the inline BUNDLEs and the og tags. `--check` verifies without writing. |

### Manifest contract

`site/locales/i18n-manifest.json`:

```jsonc
{
  "source":  { "keys":  { "<key>":  {"hash", "text"} },
               "pages": { "<page>": {"hash"} } },
  "locales": { "<lc>": { "keys":  { "<key>":  {"en": <hash>, "val": <hash>} },
                         "pages": { "<page>": {"en": <hash>} } } }
}
```

`en` is the English-source hash the translation was made from; `val` is the
hash of the stored translation. Comparing them is the whole staleness test.

### Buckets reported by the gate

| Bucket | Meaning |
|--------|---------|
| `stale` | English text changed after the translation was made |
| `missing` | English key has no translation in the bundle |
| `edited` | A bundle value was changed outside the pipeline |
| `untracked` | No manifest record for the key/page |
| `stale_pages` | A pre-rendered locale page predates the English page |
| `mismatch` | A page's static text differs from the bundle (JS vs no-JS divergence) |
| `og` | `og:title`/`og:description` differ from `site.title`/`site.description` |
| `page_missing` | A `data-i18n` key exists in English but not on a locale page |

`en` is exempt from `stale`/`edited`/`stale_pages` — it *is* the reference.

### Transcreation tiers

`i18n_translate.py` classifies each key:

- **Tier 1 — transcreate** (hero, headings, CTA, `site.title`, teaser title):
  re-express the intent for the locale, never word-for-word.
- **Tier 2 — adapt** (body copy): natural, idiomatic, meaning-preserving.
- **Tier 3 — faithful** (`privacy.*`, `footer.*`, `dl.*`, `site.description`):
  legal/meta text; translate precisely, change nothing.

`product_name` (AnkiTov) is never translated — spoken "AnkiTove".
`premium_name` is "AnkiTov Scholar", never "Plus".

### Glossary

`AnkiTov-C/specs/localization/glossary.csv` — 17 terms × 13 locale columns.
`i18n_translate.py` loads it automatically and injects the relevant terms into
every request; `product_name`/`premium_name` are enforced in validation.

### Adding or changing English copy

```bash
cd site
# 1. edit site/index.html (and the EN bundle value if the key is JS-only)
python3 scripts/i18n_manifest.py               # → prints every affected locale
# 2. translate only the keys that moved (needs OPENROUTER_API_KEY)
python3 scripts/i18n_translate.py --openrouter
# 3. review site/locales/review/<timestamp>-i18n-review.md (tier + old → new per locale)
#    current state across all 13 locales, any key, no model call:
#    python3 scripts/i18n_translate.py --dump-review --keys site.title,teaser.title
python3 scripts/i18n_apply.py                  # write pages + inline BUNDLE + og
python3 scripts/i18n_manifest.py --write       # bless the new translations
python3 scripts/i18n_check.py && python3 scripts/i18n_apply.py --check
```

Step 3 of the loop — `i18n_check.py` after step 1 — is the gate that refuses to
let an English change land without its translations.

### Out of scope

`deck-packs/` pages are pre-rendered upstream by
`AnkiTov-C/scripts/site/gen_deckpacks.py` (from the pack manifest) and are not
part of this key-based pipeline; they carry their own 13-locale copy.

## Relationship to the upstream staging copy

`AnkiTov-C/specs/launch/site-org/` was the staging ground (no-cache preview
server on `:8098`). Since B-0084 (2026-12-11) **this repo is the source of
truth**; the staging tree is a snapshot that may lag. Develop here.

## License

AGPL-3.0 — same as the main AnkiTov project (see `LICENSE`).
