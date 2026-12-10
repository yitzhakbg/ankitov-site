/* orphan-guard.js — T-188 orphaned-word + hyphen doctrine, shared runtime.
 *
 * Canonical implementation of the orphan/hyphen binder described by
 * specs/launch/site/scripts/check-orphans.py (the gate). The gate waits for
 * document.documentElement.dataset.orphanSwept === '1' before measuring, so
 * pages must set that marker AFTER their final content is bound:
 *
 *   - i18n pages: the loader calls window.__orphanGuardRun() after its locale
 *     swap (re-binds + marks). The guard does NOT self-mark on pages that
 *     contain [data-i18n] elements.
 *   - static pages: the guard auto-runs on DOMContentLoaded (+ re-runs once
 *     fonts settle) and marks by itself.
 *
 * Binding rules (owner directive: hyphenated words NEVER split):
 *   1. hyphenated word tokens (the gate's token regex) get span.nb wraps;
 *   2. sentence-split candidates (a sentence starting mid-line that would fit
 *      whole on one line) get bound whole;
 *   3. single-word last lines get their final two words bound together.
 * The sweep mirrors the gate's measured set exactly (same skip/leaf tests), so
 * the binder only ever touches blocks the gate can flag.
 */
(function () {
  'use strict';

  var SKIP_TAGS = new Set(['script', 'style', 'noscript', 'template', 'svg', 'head', 'title']);
  var BLOCK_TAGS = new Set([
    'p', 'div', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'blockquote', 'table', 'section', 'article', 'header', 'footer',
    'figure', 'pre', 'form', 'details', 'nav', 'aside', 'main', 'dl',
    'tr', 'thead', 'tbody', 'tfoot'
  ]);
  var HYPHEN_RE = /[\p{L}\p{N}]+-[\p{L}\p{N}]+(?:-[\p{L}\p{N}]+)*/gu;

  function inNb(node, el) {
    var p = node.parentElement;
    while (p && p !== el) {
      if (p.classList && p.classList.contains('nb')) return true;
      p = p.parentElement;
    }
    return false;
  }

  function nearestNb(node, el) {
    var p = node.parentElement;
    while (p && p !== el) {
      if (p.classList && p.classList.contains('nb')) return p;
      p = p.parentElement;
    }
    return null;
  }

  /* Wrap every hyphenated word token in node with span.nb (skips tokens
   * already inside an .nb span or in nowrap/pre flow). Wraps right-to-left so
   * earlier offsets stay valid while the node is mutated. */
  function bindHyphens(el, textNodes) {
    var r = document.createRange();
    var wrapped = false;
    for (const node of textNodes) {
      const parent = node.parentElement;
      if (!parent) continue;
      const ws = getComputedStyle(parent).whiteSpace;
      if (ws === 'nowrap' || ws.startsWith('pre')) continue;
      if (inNb(node, el)) continue;
      const t0 = node.textContent;
      const toks = [];
      let m;
      HYPHEN_RE.lastIndex = 0;
      while ((m = HYPHEN_RE.exec(t0))) toks.push([m.index, m.index + m[0].length]);
      for (let i = toks.length - 1; i >= 0; i--) {
        r.setStart(node, toks[i][0]);
        r.setEnd(node, toks[i][1]);
        const frag = r.extractContents();
        const span = document.createElement('span');
        span.className = 'nb';
        span.appendChild(frag);
        r.insertNode(span);
        wrapped = true;
      }
    }
    return wrapped;
  }

  function bindOrphans(el) {
    let boundAny = false;
    const accept = (n) => {
      let p = n.parentElement;
      while (p && p !== el) {
        const d = getComputedStyle(p).display;
        if (d === 'block' || d === 'flex' || d === 'list-item' || d === 'table-cell') {
          return NodeFilter.FILTER_REJECT;
        }
        p = p.parentElement;
      }
      return NodeFilter.FILTER_ACCEPT;
    };
    const collectTextNodes = () => {
      const out = [];
      const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, { acceptNode: accept });
      let tn;
      while ((tn = tw.nextNode())) out.push(tn);
      return out;
    };
    const textNodes = collectTextNodes();

    // pass 1: hyphenated tokens never split across lines
    if (bindHyphens(el, textNodes)) boundAny = true;

    // pass 2: orphan candidates measured on the post-hyphen layout — RE-WALK:
    // hyphen wrapping splits text nodes, and text that moved into the newly
    // created nodes is invisible to the stale list (a paragraph's tail beyond
    // its first hyphen wrap would never be measured again)
    const words = [];
    for (const node of collectTextNodes()) {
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
    // last-line word census: a punctuation-only tail sitting in its own text
    // node ('<span class="nb">token</span>.') must not count as a word — the
    // gate reads the last LINE's text, where it is part of the final word.
    const last = lines[lines.length - 1];
    const lastWordIdx = [];
    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      if (w.top !== null && Math.abs(w.top - last.top) < 3) lastWordIdx.push(i);
    }
    const letterLast = lastWordIdx.filter(i => /[\p{L}\p{N}]/u.test(words[i].t));
    if (letterLast.length === 1) {
      const k = letterLast[0];
      if (k > 0 && !cands.some(([a, b]) => k - 1 >= a && k <= b)) cands.push([k - 1, k]);
    }
    if (!cands.length) return;
    cands.sort((p, q) => q[0] - p[0]);
    for (const [a, b] of cands) {
      const wa = words[a], wb = words[b];
      // skip only when BOTH endpoints are already bound TOGETHER (share the
      // same nb span); endpoints in different nb spans are not bound to each
      // other — a bound token alone on the last line still needs its
      // neighbor pulled down
      if (nearestNb(wa.node, el) && nearestNb(wa.node, el) === nearestNb(wb.node, el)) continue;
      // absorb trailing punctuation-only text nodes glued to the final word
      // ('<span class="nb">token</span>.' — the gate counts the '.' into the
      // last-line word; leaving it outside re-orphans the token)
      let endNode = wb.node, endOff = wb.end;
      {
        let host = wb.node;
        while (host.parentElement && host.parentElement !== el) host = host.parentElement;
        let sib = host.nextSibling;
        while (sib && sib.nodeType === 3 && !/[\p{L}\p{N}]/u.test(sib.textContent)) {
          endNode = sib; endOff = sib.textContent.length;
          sib = sib.nextSibling;
        }
      }
      // Anchor each boundary at element-boundary offsets (between children)
      // when the word sits inside an inline wrapper: a Range boundary inside
      // an element — even at its last child — SPLITS it, leaving an empty
      // shell that i18n loaders later re-fill. Text-node boundaries only
      // split text, which is harmless.
      const childIndex = (node) => {
        let i = 0, n = node;
        while ((n = n.previousSibling)) i++;
        return i;
      };
      const r = document.createRange();
      const anchorStart = (node, off) => {
        let n = node;
        if (n.parentElement !== el) {
          while (n.parentElement && n.parentElement !== el) n = n.parentElement;
          r.setStart(el, childIndex(n));
        } else r.setStart(node, off);
      };
      const anchorEnd = (node, off) => {
        let n = node;
        if (n.parentElement !== el) {
          while (n.parentElement && n.parentElement !== el) n = n.parentElement;
          r.setEnd(el, childIndex(n) + 1);
        } else r.setEnd(node, off);
      };
      anchorStart(wa.node, wa.start);
      anchorEnd(endNode, endOff);
      const frag = r.extractContents();
      const span = document.createElement('span');
      span.className = 'nb';
      span.appendChild(frag);
      r.insertNode(span);
      boundAny = true;
    }
    return boundAny;
  }

  /* Mirror of the gate's measured set: every element that passes the gate's
   * skip/leaf tests is eligible for binding; everything else is left alone. */
  function sweepOrphans() {
    if (!document.body) return;
    let anyBound = false;
    for (const el of document.body.querySelectorAll('*')) {
      const tag = el.tagName.toLowerCase();
      if (SKIP_TAGS.has(tag)) continue;
      if (el.classList && el.classList.contains('nb')) continue;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') continue;
      if (/flex|grid/.test(cs.display)) continue;
      if (cs.display === 'inline') continue;
      let hiddenAncestor = false;
      for (let a = el.parentElement; a; a = a.parentElement) {
        if (a.getAttribute && (a.getAttribute('aria-hidden') === 'true' || a.hasAttribute('hidden'))) { hiddenAncestor = true; break; }
        const acs = getComputedStyle(a);
        if (acs.display === 'none' || acs.visibility === 'hidden') { hiddenAncestor = true; break; }
      }
      if (hiddenAncestor) continue;
      let hasBlockDesc = false;
      for (const d of el.querySelectorAll('*')) {
        if (BLOCK_TAGS.has(d.tagName.toLowerCase())) { hasBlockDesc = true; break; }
      }
      if (hasBlockDesc) continue;
      const text = el.textContent || '';
      if (!text.trim()) continue;
      if (cs.whiteSpace === 'nowrap' || cs.whiteSpace.startsWith('pre')) continue;
      if (el.closest('svg') || el.closest('nav')) continue;
      if (bindOrphans(el)) anyBound = true;
    }
    return anyBound;
  }

  function mark() { document.documentElement.dataset.orphanSwept = '1'; }

  /* Full convergence: a pass's own binding shifts layout, so keep sweeping
   * until a pass binds nothing new (capped) — then mark. i18n loaders call
   * this after every locale swap. */
  function run() {
    let n = 0, more = true;
    while (more && n < 8) { more = sweepOrphans(); n++; }
    mark();
  }

  window.sweepOrphans = sweepOrphans;
  window.__orphanGuardRun = run;
  window.__orphanGuardMark = mark;

  // Guard stylesheet: .nb must exist even on pages whose inline CSS predates
  // the rule (locale copies carry styles inline, not via styles.css). Inject
  // once, before any binding runs, so bound spans actually hold their line.
  (function injectNbStyle() {
    if (document.getElementById('orphan-guard-nb')) return;
    const st = document.createElement('style');
    st.id = 'orphan-guard-nb';
    st.textContent = '.nb { white-space: nowrap; }';
    (document.head || document.documentElement).appendChild(st);
  })();

  function boot() {
    const hasI18n = !!document.querySelector('[data-i18n]');
    const go = () => {
      if (hasI18n) sweepOrphans(); // pre-swap: harmless; loader marks post-swap
      else run();                  // static page: sweep + self-mark
    };
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(go).catch(go);
    else go();
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
