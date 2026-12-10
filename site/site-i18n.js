/**
 * AnkiTov Landing — zero-dependency static i18n loader.
 *
 * The marketing landing is a static site on Cloudflare Pages (one directory per
 * language), so it cannot use the dashboard's runtime fetch-on-switch i18n the
 * same way — but it reuses the SAME contract so the "every GUI change is
 * auto-translated into all languages" rule is enforced structurally:
 *
 *   - every translatable node carries a data-i18n key (or data-i18n-placeholder)
 *   - the page's own directory name selects the locale: /fr/ → fr, /he/ → he …
 *   - we fetch locales/{locale}.json and fill every node; on a miss we fall back
 *     to the node's existing text (the English template), so a missing key never
 *     shows an empty page.
 *   - RTL locales (he, ar) flip <html dir> and load rtl.css.
 *
 * The node's pre-existing inner text is the EN fallback; the CSV → per-locale
 * JSON is the source of truth. If you add a data-i18n key to the template, add
 * its key to EVERY locale JSON (the build script warns on missing keys).
 */
(() => {
  'use strict';

  const LOCALES = [
    { code: 'en', native: 'English' },
    { code: 'fr', native: 'Français' },
    { code: 'he', native: 'עברית' },
    { code: 'es', native: 'Español' },
    { code: 'de', native: 'Deutsch' },
    { code: 'it', native: 'Italiano' },
    { code: 'pt', native: 'Português' },
    { code: 'ru', native: 'Русский' },
    { code: 'zh', native: '中文' },
    { code: 'ja', native: '日本語' },
    { code: 'ko', native: '한국어' },
    { code: 'ar', native: 'العربية' },
    { code: 'hi', native: 'हिन्दी' },
  ];
  const RTL = new Set(['he', 'ar']);

  // Derive the current locale from the URL path: /, /en/… → en, /fr/… → fr.
  function currentLocale() {
    const seg = location.pathname.split('/').filter(Boolean)[0];
    if (seg && LOCALES.some((l) => l.code === seg)) return seg;
    return 'en';
  }

  function t(messages, key) {
    const v = messages ? messages[key] : undefined;
    return typeof v === 'string' ? v : undefined;
  }

  // ${param} interpolation, dashboard-compatible.
  function interpolate(str, params) {
    if (!params) return str;
    return str.replace(/\$\{(\w+)\}/g, (_, k) =>
      k in params ? params[k] : ''
    );
  }

      // Orphan guard (T-188 doctrine, measure-based): the i18n swap uses
  // textContent, which destroys source-level <span class="nb"> bindings — so
  // bindings are re-applied AFTER the full swap (sweepOrphans, twice, so
  // layout-shift cascades converge), for every locale, measured against the
  // live layout: (1) sentence-split — a sentence starting mid-line that spills
  // onto the next line but would fit entirely on one line gets wrapped whole;
  // (2) single-word last line — the final two words get bound. Works across
  // child elements (links etc.) via Range extract/insert. CJK no-ops naturally.
  function bindOrphans(el) {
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
    let tn;
    while ((tn = tw.nextNode())) textNodes.push(tn);
    const words = [];
    for (const node of textNodes) {
      const re = /\S+/g;
      let m;
      while ((m = re.exec(node.textContent))) words.push({ node, start: m.index, end: m.index + m[0].length, t: m[0] });
    }
    if (words.length < 2) return;
    const style = getComputedStyle(el);
    const contentW = el.clientWidth
      - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0);
    const range = document.createRange();
    for (const w of words) {
      range.setStart(w.node, w.start);
      range.setEnd(w.node, w.end);
      const r = range.getClientRects();
      if (!r.length) { w.top = null; continue; }
      w.top = r[0].top; w.left = r[0].left; w.right = r[0].right; w.width = r[0].width;
    }
    const lines = [];
    for (const w of words) {
      if (w.top === null) continue;
      const L = lines.find(x => Math.abs(x.top - w.top) < 3);
      if (L) L.count++; else lines.push({ top: w.top, count: 1 });
    }
    lines.sort((a, b) => a.top - b.top);
    if (lines.length < 2) return;
    const lineIdx = w => (w.top === null ? -1 : lines.findIndex(L => Math.abs(L.top - w.top) < 3));
    let space = 0;
    for (let i = 0; i + 1 < words.length; i++) {
      if (words[i].top === null || words[i + 1].top === null) continue;
      if (lineIdx(words[i]) === lineIdx(words[i + 1]) && words[i + 1].left > words[i].right) {
        space = words[i + 1].left - words[i].right; break;
      }
    }
    if (!space) space = (parseFloat(style.fontSize) || 16) * 0.25;
    const cands = [];
    let s = 0;
    for (let i = 0; i < words.length; i++) {
      if (/[.!?…]["')\]]?$/.test(words[i].t) || i === words.length - 1) {
        if (i > s) {
          const spansLines = lineIdx(words[s]) !== lineIdx(words[i]);
          const startsMid = s > 0 && lineIdx(words[s - 1]) === lineIdx(words[s]);
          let wsum = 0;
          for (let k = s; k <= i; k++) wsum += (words[k].width || 0);
          if (spansLines && startsMid && wsum + (i - s) * space <= contentW) cands.push([s, i]);
        }
        s = i + 1;
      }
    }
    const last = lines[lines.length - 1];
    if (last.count === 1) {
      let k = -1;
      for (let i = 0; i < words.length; i++) {
        if (words[i].top !== null && Math.abs(words[i].top - last.top) < 3) { k = i; break; }
      }
      if (k > 0 && !cands.some(([a, b]) => k - 1 >= a && k <= b)) cands.push([k - 1, k]);
    }
    if (!cands.length) return;
    const inNb = w => {
      let p = w.node.parentElement;
      while (p && p !== el) {
        if (p.classList && p.classList.contains('nb')) return true;
        p = p.parentElement;
      }
      return false;
    };
    cands.sort((p, q) => q[0] - p[0]);
    for (const [a, b] of cands) {
      const wa = words[a], wb = words[b];
      if (inNb(wa) || inNb(wb)) continue;
      const r = document.createRange();
      r.setStart(wa.node, wa.start);
      r.setEnd(wb.node, wb.end);
      const frag = r.extractContents();
      const span = document.createElement('span');
      span.className = 'nb';
      span.appendChild(frag);
      r.insertNode(span);
    }
  }
  function sweepOrphans() {
    const SEL = 'p, h1,h2,h3,h4,h5,h6, li, blockquote, figcaption, dt, dd, summary, td, th, label';
      // block-level sweep: inline [data-i18n] fragments have clientWidth 0,
      // so measure/bind at the block level exactly like the gate's detector
      for (const el of document.querySelectorAll(SEL)) bindOrphans(el);
  }


  function apply(messages) {
    const html = document.documentElement;
    for (const el of document.querySelectorAll('[data-i18n]')) {
      const val = t(messages, el.getAttribute('data-i18n'));
      if (val !== undefined) {
        el.textContent = val;
      }
    }
    for (const el of document.querySelectorAll('[data-i18n-placeholder]')) {
      const val = t(messages, el.getAttribute('data-i18n-placeholder'));
      if (val !== undefined) el.setAttribute('placeholder', val);
    }
    // <title> and <meta description> use data-i18n too.
  // orphan guards run AFTER the full swap so measurements see final layout
  sweepOrphans();
  sweepOrphans();

    const title = t(messages, 'site.title');
    if (title) document.title = title;
    const desc = t(messages, 'site.description');
    if (desc) {
      const m = document.querySelector('meta[name="description"]');
      if (m) m.setAttribute('content', desc);
    }
  }

  function buildLangNav(active) {
    const nav = document.getElementById('lang-nav');
    if (!nav) return;
    nav.innerHTML = '';
    for (const l of LOCALES) {
      const a = document.createElement('a');
      a.href = '/' + l.code + '/';
      a.className = 'lang-btn' + (l.code === active ? ' is-active' : '');
      a.title = l.native;
      a.textContent = l.native;
      nav.appendChild(a);
    }
  }

  async function init() {
    const locale = currentLocale();
    const html = document.documentElement;
    html.lang = locale;
    html.dir = RTL.has(locale) ? 'rtl' : 'ltr';

    // Enable RTL stylesheet for the RTL locales.
    const rtlCss = document.getElementById('rtl-conditional');
    if (rtlCss) rtlCss.disabled = !RTL.has(locale);

    buildLangNav(locale);

    if (locale === 'en') {
      // English page's own text is the fallback; still allow an EN JSON to
      // override if one is provided.
      try { await loadAndApply('en'); } catch (_) { /* no en.json → use template */ }
      return;
    }
    await loadAndApply(locale);
  }

  async function loadAndApply(locale) {
    const resp = await fetch('locales/' + locale + '.json', { cache: 'no-cache' });
    if (!resp.ok) return; // fall back to template text
    const messages = await resp.json();
    apply(messages);
  }

  // Expose a tiny API so the build script / future code can re-apply.
  window.AnkiTovSiteI18n = { init, currentLocale };
  document.readyState === 'loading'
    ? document.addEventListener('DOMContentLoaded', () => init())
    : init();
})();
