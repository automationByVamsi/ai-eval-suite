"""
A collapsible JSON viewer for big payloads (agent outputs, PAMs, raw results), shared by the HTML
report and the Streamlit dashboard. No libraries and no network: plain HTML, CSS and JavaScript.

- Opens expanded, in a scroll box. Very large payloads open as far as stays fast; the rest opens on click.
- Hover any node for a copy icon: it copies that part as indented, fully expanded JSON.
- Find: lists every key or value that matches, with its path; click one to open the tree there.
- Expand all / Collapse all / Copy JSON / Tree-Text switch. Strings that hold JSON open as JSON too.

    json_block(value)                   HTML for the report (needs JSON_CSS and JSON_JS once per page)
    json_viewer(value, height=520)      draws it in Streamlit
"""

from __future__ import annotations

import itertools
import json
from typing import Any

_ids = itertools.count(1)


def parse_json(value: Any) -> Any:
    """Return a dict or list for JSON text, else None."""
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, (dict, list)) else None
    return None


def json_block(value: Any, open_levels: int = 99, eager: bool = False) -> str:
    """One viewer: toolbar, tree container and the data in a JSON script tag."""
    data = json.dumps(value, ensure_ascii=False, default=str).replace("<", "\\u003c")   # safe inside <script>
    block = f"jv{next(_ids)}"
    return (f'<div class="jv" data-src="{block}" data-open="{int(open_levels)}"{" data-eager=1" * eager}>'
            '<div class="jv-bar"><input type="search" class="jv-find" placeholder="Find a key or value">'
            '<button type="button" data-act="expand">Expand all</button>'
            '<button type="button" data-act="collapse">Collapse all</button>'
            '<button type="button" data-act="copy">Copy JSON</button>'
            '<button type="button" data-act="text">Text view</button>'
            '<span class="jv-note"></span></div>'
            '<div class="jv-hits" hidden></div><div class="jv-tree"></div><pre class="jv-text" hidden></pre></div>'
            f'<script type="application/json" id="{block}">{data}</script>')


def json_viewer(value: Any, height: int = 520, open_levels: int = 99) -> None:
    """Draw the viewer in Streamlit, in an isolated frame that follows the system light or dark mode."""
    import streamlit.components.v1 as components

    from src.reporting.dashboard_style import DARK, LIGHT

    page = (f'<!doctype html><html><head><meta charset="utf-8"><style>:root {{ {LIGHT} }}'
            f'@media (prefers-color-scheme: dark) {{ :root {{ {DARK} }} }}'
            'body { margin:0; background:transparent; color:var(--ink);'
            ' font-family:"Source Sans 3",-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }'
            f'{JSON_CSS}</style></head><body>{json_block(value, open_levels, eager=True)}{JSON_JS}</body></html>')
    components.html(page, height=height, scrolling=True)


JSON_CSS = """
.jv { border:1px solid var(--border); border-radius:10px; background:var(--surface); overflow:hidden;
  max-width:100%; min-width:0; }
.cols > div, .grid td { min-width:0; }
.jv-bar { display:flex; gap:6px; align-items:center; flex-wrap:wrap; padding:8px 10px;
  border-bottom:1px solid var(--border); background:var(--surface-2); position:sticky; top:0; z-index:1; }
.jv-bar input { flex:1; min-width:160px; padding:6px 9px; border-radius:7px; border:1px solid var(--border);
  background:var(--surface); color:var(--ink); font:inherit; font-size:13px; }
.jv-bar button { border:1px solid var(--border); background:var(--surface); color:var(--ink-2); border-radius:7px;
  padding:5px 10px; font:inherit; font-size:12.5px; font-weight:600; cursor:pointer; }
.jv-bar button:hover { color:var(--accent); border-color:var(--accent); }
.jv-note { font-size:12px; color:var(--muted); }
.jv-hits { max-height:180px; overflow:auto; border-bottom:1px solid var(--border); font-size:12.5px; }
.jv-hit { display:block; width:100%; text-align:left; border:none; background:none; padding:5px 12px;
  cursor:pointer; color:var(--ink); font:inherit; font-size:12.5px; border-bottom:1px solid var(--border); }
.jv-hit:hover { background:var(--accent-wash); }
.jv-hit .p { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; color:var(--accent); margin-right:8px; }
.jv-hit .v { color:var(--ink-2); }
.jv-tree { padding:8px 10px 10px; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12.5px;
  line-height:1.55; max-height:560px; overflow:auto; }
.jv-tree details { margin-left:14px; } .jv-tree > details { margin-left:0; }
.jv-tree summary { cursor:pointer; list-style:none; border-radius:5px; padding:0 4px; }
.jv-tree summary::-webkit-details-marker { display:none; }
.jv-tree summary::before { content:"▸"; color:var(--muted); display:inline-block; width:12px; }
.jv-tree details[open] > summary::before { content:"▾"; }
.jv-tree summary:hover { background:var(--accent-wash); }
.jv-row { margin-left:14px; padding:0 4px 0 16px; border-radius:5px; white-space:pre-wrap; word-break:break-word; }
.jv-k { color:var(--ink); font-weight:600; } .jv-i { color:var(--muted); }
.jv-meta { color:var(--muted); font-size:11.5px; margin-left:6px; }
.jv-s { color:#047857; } .jv-n { color:#b45309; } .jv-b { color:#7c3aed; } .jv-z { color:var(--muted); }
@media (prefers-color-scheme: dark) { .jv-s { color:#34d399; } .jv-n { color:#fbbf24; } .jv-b { color:#c4b5fd; } }
.jv-text { margin:0; padding:10px 12px; max-height:560px; overflow:auto; font-size:12.5px; line-height:1.5;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace; white-space:pre-wrap; word-break:break-word;
  color:var(--ink); background:var(--surface); border:none; border-radius:0; }
.jv-copy { visibility:hidden; border:1px solid var(--border); background:var(--surface); color:var(--ink-2);
  border-radius:5px; font-size:11px; line-height:1; padding:2px 5px; margin-left:8px; cursor:pointer; font-family:inherit; }
.jv-tree summary:hover > .jv-copy, .jv-row:hover > .jv-copy { visibility:visible; }
.jv-copy:hover { color:var(--accent); border-color:var(--accent); }
.jv-bar button.on { color:var(--accent); border-color:var(--accent); background:var(--accent-wash); }
.jv-flash { background:var(--warn-wash) !important; outline:2px solid var(--warn); }
"""

JSON_JS = r"""<script>
(function () {
  var LIMIT = 20000;                                  // nodes opened by one Expand all
  var DEFAULT = 4000;                                 // nodes opened when a viewer first appears
  var COPY = '<button type="button" class="jv-copy" title="Copy this part as JSON">⧉ copy</button>';
  function copyText(text, note) {
    function done(ok) { if (note) note.textContent = ok ? 'Copied ' + (text.length > 1024 ? Math.round(text.length / 1024) + ' KB' : text.length + ' characters') + '.' : 'Copy is blocked here: use Text view and select the text.'; }
    function fallback() {
      var area = document.createElement('textarea'); area.value = text; area.style.position = 'fixed'; area.style.opacity = '0';
      document.body.appendChild(area); area.select(); var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) {} document.body.removeChild(area); done(ok);
    }
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(function () { done(true); }, fallback);
    else fallback();
  }
  function kind(v) { return v === null ? 'z' : Array.isArray(v) ? 'a' : typeof v; }
  function maybeJson(v) {
    if (typeof v !== 'string') return null; var t = v.trim();
    if (!(t[0] === '{' || t[0] === '[')) return null;
    try { var p = JSON.parse(t); return (p && typeof p === 'object') ? p : null; } catch (e) { return null; }
  }
  function esc(s) { return String(s).replace(/[&<>]/g, function (c) { return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c]; }); }
  function keyHtml(k) { return k === null ? '' : (typeof k === 'number' ? '<span class="jv-i">' + k + '</span>: '
                                                                         : '<span class="jv-k">' + esc(k) + '</span>: '); }
  function scalar(v) {
    var t = kind(v);
    if (t === 'string') return '<span class="jv-s">"' + esc(v) + '"</span>';
    if (t === 'number') return '<span class="jv-n">' + v + '</span>';
    if (t === 'boolean') return '<span class="jv-b">' + v + '</span>';
    return '<span class="jv-z">null</span>';
  }
  function node(k, v) {
    var parsed = maybeJson(v), val = parsed || v, t = kind(val);
    if (t !== 'object' && t !== 'a') {
      var row = document.createElement('div'); row.className = 'jv-row'; row.dataset.k = k;
      row.innerHTML = keyHtml(k) + scalar(v) + COPY; row._v = v; return row;
    }
    var d = document.createElement('details'); d.dataset.k = k; d._v = val;
    var n = t === 'a' ? val.length : Object.keys(val).length;
    var preview = t === 'a' ? '[' + n + ' item' + (n === 1 ? '' : 's') + ']' : '{' + n + ' key' + (n === 1 ? '' : 's') + '}';
    var hint = '';
    if (t === 'object') { var name = val.id || val.path_id || val.name || val.key || val.rule || val.slot_id;
                          if (typeof name === 'string') hint = ' ' + esc(name); }
    d.innerHTML = '<summary>' + keyHtml(k) + '<span class="jv-meta">' + preview + (parsed ? ' · JSON text' : '')
                  + '</span><span class="jv-meta">' + hint + '</span>' + COPY + '</summary>';
    d.addEventListener('toggle', function () { if (d.open) fill(d); });
    return d;
  }
  function fill(d) {
    if (d._done) return; d._done = true; var v = d._v;
    if (Array.isArray(v)) v.forEach(function (x, i) { d.appendChild(node(i, x)); });
    else Object.keys(v).forEach(function (key) { d.appendChild(node(key, v[key])); });
  }
  function openTo(d, levels) { if (levels <= 0) return; d.open = true; fill(d);
    Array.prototype.forEach.call(d.children, function (c) { if (c.tagName === 'DETAILS') openTo(c, levels - 1); }); }
  function build(box) {
    if (box._built) return; box._built = true;
    var data = JSON.parse(document.getElementById(box.dataset.src).textContent);
    box._data = data; var tree = box.querySelector('.jv-tree'), root = node(null, data);
    tree.appendChild(root); if (root.tagName === 'DETAILS') openBudget(root, +box.dataset.open || 1, DEFAULT);
  }
  function openBudget(root, levels, budget) {     // breadth first, so big payloads open evenly to a depth
    var queue = [[root, 0]], count = 0;
    while (queue.length && count < budget) {
      var item = queue.shift(), d = item[0];
      if (item[1] >= levels) continue;
      d.open = true; fill(d); count += d.children.length;
      Array.prototype.forEach.call(d.children, function (c) { if (c.tagName === 'DETAILS') queue.push([c, item[1] + 1]); });
    }
    return queue.length === 0;
  }
  function search(data, q) {
    var out = [], seen = 0;
    (function walk(v, path) {
      if (out.length >= 60 || ++seen > 200000) return;
      var p = maybeJson(v); if (p) v = p;
      if (v && typeof v === 'object') {
        (Array.isArray(v) ? v.map(function (x, i) { return [i, x]; }) : Object.keys(v).map(function (k) { return [k, v[k]]; }))
          .forEach(function (e) {
            var hit = typeof e[0] === 'string' && e[0].toLowerCase().indexOf(q) >= 0;
            var leaf = e[1] === null || typeof e[1] !== 'object';
            if (!hit && leaf && maybeJson(e[1]) === null) hit = String(e[1]).toLowerCase().indexOf(q) >= 0;
            if (hit && out.length < 60) out.push({ path: path.concat([e[0]]), value: e[1] });
            walk(e[1], path.concat([e[0]]));
          });
      }
    })(data, []);
    return out;
  }
  function expandStrings(v) {                       // JSON held in strings shows as JSON in Text view too
    var p = maybeJson(v); if (p) v = p;
    if (Array.isArray(v)) return v.map(expandStrings);
    if (v && typeof v === 'object') { var o = {}; Object.keys(v).forEach(function (k) { o[k] = expandStrings(v[k]); }); return o; }
    return v;
  }
  function label(path) { return '$' + path.map(function (k) { return typeof k === 'number' ? '[' + k + ']' : '.' + k; }).join(''); }
  function reveal(box, path) {
    var cur = box.querySelector('.jv-tree > details'); if (!cur) return;
    for (var i = 0; i < path.length; i++) {
      cur.open = true; fill(cur);
      var next = null;
      Array.prototype.some.call(cur.children, function (c) { if (c.dataset && c.dataset.k == String(path[i])) { next = c; return true; } });
      if (!next) break; cur = next;
    }
    if (cur.tagName === 'DETAILS') { cur.open = true; fill(cur); }
    var target = cur.tagName === 'DETAILS' ? cur.querySelector('summary') : cur;
    target.scrollIntoView({ block: 'center', behavior: 'smooth' });
    target.classList.add('jv-flash'); setTimeout(function () { target.classList.remove('jv-flash'); }, 1600);
  }
  function wire(box) {
    var note = box.querySelector('.jv-note'), hits = box.querySelector('.jv-hits'), find = box.querySelector('.jv-find');
    box.addEventListener('click', function (e) {
      var b = e.target.closest('button'); if (!b) return; build(box);
      if (b.classList.contains('jv-copy')) {
        e.preventDefault(); e.stopPropagation();
        var holder = b.closest('details, .jv-row'), v = holder._v;
        copyText(typeof v === 'string' && maybeJson(v) === null ? v : JSON.stringify(maybeJson(v) || v, null, 2), note);
        return;
      }
      var root = box.querySelector('.jv-tree > details');
      if (b.dataset.act === 'expand' && root) {
        var all = openBudget(root, 999, LIMIT);
        note.textContent = all ? '' : 'Opened as much as stays fast. Use Text view or Find for the rest.';
      } else if (b.dataset.act === 'collapse' && root) {
        box.querySelectorAll('.jv-tree details').forEach(function (d) { d.open = false; }); root.open = true; note.textContent = '';
      } else if (b.dataset.act === 'copy') {
        copyText(JSON.stringify(box._data, null, 2), note);
      } else if (b.dataset.act === 'text') {
        var pre = box.querySelector('.jv-text'), tree = box.querySelector('.jv-tree'), showText = pre.hidden;
        if (showText && !pre.textContent) pre.textContent = JSON.stringify(expandStrings(box._data), null, 2);
        pre.hidden = !showText; tree.hidden = showText; b.classList.toggle('on', showText);
        b.textContent = showText ? 'Tree view' : 'Text view';
      } else if (b.classList.contains('jv-hit')) { reveal(box, JSON.parse(b.dataset.path)); }
    });
    var timer;
    find.addEventListener('input', function () {
      clearTimeout(timer); timer = setTimeout(function () {
        build(box); var q = find.value.trim().toLowerCase();
        if (q.length < 2) { hits.hidden = true; hits.innerHTML = ''; note.textContent = ''; return; }
        var found = search(box._data, q);
        note.textContent = found.length ? found.length + (found.length >= 60 ? '+' : '') + ' matches' : 'No matches';
        hits.innerHTML = found.map(function (f) {
          var v = f.value !== null && typeof f.value === 'object' ? (Array.isArray(f.value) ? '[…]' : '{…}') : String(f.value);
          return '<button type="button" class="jv-hit" data-path="' + esc(JSON.stringify(f.path)).replace(/"/g, '&quot;')
                 + '"><span class="p">' + esc(label(f.path)) + '</span><span class="v">' + esc(v.slice(0, 120)) + '</span></button>';
        }).join(''); hits.hidden = !found.length;
      }, 200);
    });
  }
  function visible(el) { return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length); }
  function scan() { document.querySelectorAll('.jv').forEach(function (box) {
    if (!box._wired) { box._wired = true; wire(box); } if (!box._built && (box.dataset.eager || visible(box))) build(box); }); }
  var pending = null;                               // one check per burst of events, not one per event
  function later() { if (pending === null) pending = setTimeout(function () { pending = null; scan(); }, 30); }
  document.addEventListener('toggle', function (e) { if (!e.target.closest || !e.target.closest('.jv-tree')) later(); }, true);
  document.addEventListener('click', later);
  window.addEventListener('resize', later);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', scan); else scan();
})();
</script>"""
