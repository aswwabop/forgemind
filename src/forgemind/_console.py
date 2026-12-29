"""Fixed, same-origin assets. Operator data enters the DOM only as text."""

_HTML = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#122e35">
<title>ForgeMind · Local console</title>
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" href="/icon-192.png" sizes="192x192" type="image/png">
<link rel="apple-touch-icon" href="/icon-192.png">
<link rel="stylesheet" href="/console.css"><script defer src="/console.js"></script>
</head><body>
<header><div class="bar">
<svg aria-hidden="true" width="34" height="34" viewBox="0 0 34 34" fill="none">
<path d="M2 6h30L17 31z" stroke="#71e3bf" stroke-width="3"/>
<path d="M9 16h16M17 6v25" stroke="#71e3bf" stroke-width="3"/></svg>
<strong>ForgeMind</strong><span>Local console</span><small>Read only</small>
</div></header>
<main>
<h1>Inspect a run</h1>
<form id="lookup" autocomplete="off">
<label>Look up<select id="kind"><option value="task">Task</option><option value="graph">Graph</option></select></label>
<label>Identifier<input id="key" required spellcheck="false" placeholder="Task or graph ID"></label>
<label id="credential">Operator token<input id="token" type="password" required autocomplete="off" maxlength="1024"></label>
<button class="primary">Look up</button>
<button id="clear" type="button" hidden>Lock</button>
</form>
<noscript>Enable JavaScript to use the local console.</noscript>
<div class="bar tools"><span id="message" role="status">The token stays in this tab until you lock or leave.</span>
<span id="updated"></span><button id="refresh" type="button" hidden>Refresh</button>
<button id="load-more" type="button" hidden>Load more events</button></div>
<section id="result" aria-label="Snapshot"></section>
<h2>Agents</h2>
<p>Providers configured on this computer (official APIs only; keys never enter the browser). Enter the operator token above, then check status.</p>
<button id="agents-btn" type="button">Check agent providers</button>
<section id="agents-result" aria-label="Agent providers"></section>
</main></body></html>"""

_CSS = """
* {box-sizing:border-box}
[hidden] {display:none !important}
body {margin:0;background:#f4f6f7;color:#172d36;font:1rem/1.55 system-ui,sans-serif}
header {background:#122e35;color:#f7fffc}
header .bar,main {width:min(1120px,93%);margin:auto}
.bar,form {display:flex;align-items:center;gap:1rem;flex-wrap:wrap}
header .bar {padding:1.1rem 0;gap:.7rem}
header strong {font-size:1.25rem;letter-spacing:-.04em}
header span {color:#c9dadd}
small {margin-left:auto;color:#94efcd;font-weight:650}
h1,h2,h3 {letter-spacing:-.03em;line-height:1.2;margin:1.5em 0 .65em}
h2,h3 {margin-top:.5rem}
form,section:not(:empty) {border:1px solid #d2dde0;border-radius:14px;background:white;padding:clamp(1rem,3vw,2rem)}
form {align-items:end}
label {flex:auto;font-size:.9rem;font-weight:600}
label:nth-child(2) {flex:3 1 16rem}
input,select,button {color:inherit;background:white;border:1px solid #8b9fa6;border-radius:7px;
  font:inherit;font-size:1rem;min-height:2.75rem;padding:.5rem .9rem}
input,select {display:block;margin-top:.4rem;width:100%;min-width:0;font-weight:400}
button {cursor:pointer;font-weight:600}
button:hover {background:#e6f5f1}
.primary {background:#006650;color:white;border-color:transparent}
.primary:hover {background:#004738}
:focus-visible {outline:3px solid #2262c5;outline-offset:3px}
.tools {min-height:5rem;padding:.7rem 0;font-size:.9rem;color:#435f68}
#updated {margin-left:auto}
section {overflow-wrap:anywhere;margin-bottom:4rem}
.scroll {overflow:auto;padding:5px}
table {border-collapse:collapse;text-align:left;width:100%;min-width:42rem}
caption {text-align:left;font-size:1.2rem;font-weight:700;margin:.3em 0 .75em}
th,td {padding:.7rem;border-bottom:1px solid #dae3e7;vertical-align:top}
thead {background:#f0f5f6;font-size:.9rem;color:#405a63}
tr:focus-within {background:#f3faf9}
th button {text-align:left;padding:.2rem;border:none;color:#006650;text-decoration:underline;min-height:2rem}
.pill {display:inline-block;padding:.2rem .6rem;border-radius:6px;font-weight:650;font-size:.9rem}
.active {background:#dfedff;color:#174a87}
.completed {background:#d9f7eb;color:#055643}
.wait {background:#fff1c6;color:#754500}
.failed {background:#ffe6e4;color:#941726}
.cancelled {background:#eae8f5;color:#4d406c}
.meta {display:grid;grid-template-columns:repeat(auto-fit,minmax(11rem,1fr));gap:1rem;margin:1.5rem 0}
dt {color:#49616d;font-size:.875rem}
dd {margin:0;font-weight:600}
summary {cursor:pointer;color:#006650;font-weight:600;padding:.5rem 0}
ul {padding-left:1.3rem}
.graph-wrap {overflow:auto;padding:5px;border:1px solid #dae3e7;border-radius:10px;background:#fbfcfc}
.graph-wrap svg {display:block}
.graph-wrap .edge {fill:none;stroke:#7d97a1;stroke-width:1.6}
.graph-wrap .node rect {stroke-width:1.6}
.graph-wrap .node text {fill:#172d36;font:600 13px system-ui,sans-serif}
.graph-wrap .node .node-status {font-weight:400;font-size:12px;fill:#435f68}
.graph-wrap .status-completed rect {fill:#d9f7eb;stroke:#0a7a5c}
.graph-wrap .status-failed rect {fill:#ffe6e4;stroke:#b4233a}
.graph-wrap .status-cancelled rect {fill:#eae8f5;stroke:#6b5ca5}
.graph-wrap .status-active rect {fill:#dfedff;stroke:#2f6fb2}
.graph-wrap .status-wait rect {fill:#fff1c6;stroke:#a86e00}
.graph-wrap .status-retrying rect {fill:#ffe3c2;stroke:#c25e00}
.failure {border:1px solid #f0c9c4;background:#fff7f5;border-radius:10px;padding:1rem 1.2rem;margin:1rem 0}
.failure h3 {color:#941726;margin-top:0}
.retrying-note {border:1px solid #f0d9b5;background:#fffaf0;border-radius:10px;padding:1rem 1.2rem;margin:1rem 0}
.retrying-note h3 {color:#754500;margin-top:0}
.graph-wrap .status-unknown rect {fill:#eef1f2;stroke:#7d97a1}
.graph-note {color:#754500;font-size:.9rem}
@media(max-width:600px){form>* {width:100%}header span {display:none}.tools {gap:.5rem}}
"""

_JS = r"""
(() => {
  const form = document.querySelector('#lookup');
  const kind = document.querySelector('#kind');
  const key = document.querySelector('#key');
  const tokenInput = document.querySelector('#token');
  const credential = document.querySelector('#credential');
  const result = document.querySelector('#result');
  const message = document.querySelector('#message');
  const updated = document.querySelector('#updated');
  const clear = document.querySelector('#clear');
  const refresh = document.querySelector('#refresh');
  const loadMore = document.querySelector('#load-more');
  let token = '';
  let current = null;
  let cursor = null;
  let generation = 0;
  let controller = null;
  let loadingMore = null;

  function invalidate() {
    const gen = ++generation;
    if (controller) controller.abort();
    controller = null;
    loadingMore = null;
    return gen;
  }

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  }

  function table(headers, rows, caption) {
    const wrapper = element('div', null, 'scroll');
    const output = element('table');
    output.append(element('caption', caption));
    const head = element('thead');
    const headRow = element('tr');
    headers.forEach((label) => headRow.append(element('th', label)));
    head.append(headRow);
    output.append(head);
    const body = element('tbody');
    rows.forEach((values) => {
      const row = element('tr');
      values.forEach((value) => row.append(element('td', value)));
      body.append(row);
    });
    output.append(body);
    wrapper.append(output);
    return wrapper;
  }

  function metadata(items) {
    const list = element('dl', null, 'meta');
    items.forEach(([label, value]) => {
      list.append(element('dt', label), element('dd', value ?? '—'));
    });
    return list;
  }

  async function get(path, signal, tokenValue, gen) {
    const response = await fetch(path, {
      headers: { Authorization: `Bearer ${tokenValue}`, Accept: 'application/json' },
      cache: 'no-store',
      credentials: 'same-origin',
      signal
    });
    if (gen !== generation) return;
    if (!response.ok) throw new Error(response.status === 401 ? 'Operator token rejected.' : `Request failed (${response.status}).`);
    const data = await response.json();
    if (gen !== generation) return;
    return data;
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';

  function svgElement(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs || {}).forEach(([name, value]) => node.setAttribute(name, String(value)));
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function statusClass(status) {
    if (status === 'completed') return 'status-completed';
    if (status === 'failed') return 'status-failed';
    if (status === 'cancelled') return 'status-cancelled';
    if (['assigned', 'running', 'submitted', 'reviewing', 'summarizing'].includes(status)) return 'status-active';
    if (status === 'created') return 'status-wait';
    return 'status-unknown';
  }

  // A task waiting for its next retry is shown orange, distinct from both
  // plain waiting and terminal failure. All values enter as text only.
  function isRetrying(task) {
    return task.retry_at !== null && task.retry_at !== undefined
      && !['completed', 'failed', 'cancelled'].includes(task.status);
  }

  function formatTime(unixSeconds) {
    if (unixSeconds === null || unixSeconds === undefined) return '—';
    const date = new Date(unixSeconds * 1000);
    return Number.isNaN(date.getTime()) ? String(unixSeconds) : date.toLocaleString();
  }

  function failureSection(task) {
    if (task.status === 'failed') {
      const box = element('div', null, 'failure');
      box.append(element('h3', 'Failure reason'));
      box.append(metadata([
        ['Attempts', task.attempts],
        ['Last state', 'Failed (no automatic retry pending)'],
        ['Hint', 'See the Reason column in task events below for the recorded cause.']
      ]));
      return box;
    }
    if (isRetrying(task)) {
      const box = element('div', null, 'retrying-note');
      box.append(element('h3', 'Waiting to retry'));
      box.append(metadata([
        ['Attempts so far', task.attempts],
        ['Next retry at', formatTime(task.retry_at)],
        ['Hint', 'Transient failure; the task retries automatically with backoff.']
      ]));
      return box;
    }
    return null;
  }

  // Layered dependency graph: x = longest prerequisite chain (Kahn), so a
  // diamond's join node sits after its longest parent chain. Parents that
  // are missing are noted, not treated as roots; nodes Kahn cannot layer
  // (cycles and their downstream) go in a final anomaly layer. Operator
  // names/statuses enter only via textContent.
  function graphSvg(nodes) {
    const byName = new Map(nodes.map((node) => [node.name, node]));
    const children = new Map(nodes.map((node) => [node.name, []]));
    const indegree = new Map();
    const depth = new Map();
    let missing = 0;
    nodes.forEach((node) => {
      let degree = 0;
      (node.parents || []).forEach((parent) => {
        if (byName.has(parent)) { children.get(parent).push(node.name); degree += 1; }
        else missing += 1;
      });
      indegree.set(node.name, degree);
      depth.set(node.name, 0);
    });
    const byLabel = (a, b) => String(a).localeCompare(String(b));
    let queue = nodes.filter((node) => indegree.get(node.name) === 0)
      .map((node) => node.name).sort(byLabel);
    const layered = new Set();
    while (queue.length) {
      const next = [];
      queue.forEach((name) => {
        layered.add(name);
        children.get(name).forEach((child) => {
          depth.set(child, Math.max(depth.get(child), depth.get(name) + 1));
          indegree.set(child, indegree.get(child) - 1);
          if (indegree.get(child) === 0) next.push(child);
        });
      });
      queue = next.sort(byLabel);
    }
    const unlayered = nodes.filter((node) => !layered.has(node.name));
    let maxDepth = nodes.reduce((max, node) => Math.max(max, depth.get(node.name)), 0);
    if (unlayered.length) {
      maxDepth += 1;
      unlayered.forEach((node) => depth.set(node.name, maxDepth));
    }
    const layers = new Map();
    nodes.forEach((node) => {
      const layer = depth.get(node.name);
      if (!layers.has(layer)) layers.set(layer, []);
      layers.get(layer).push(node);
    });
    layers.forEach((layer) => layer.sort((a, b) => byLabel(a.name, b.name)));
    const nodeW = 176, nodeH = 54, gapX = 76, gapY = 30, pad = 16;
    const rows = Math.max(1, ...[...layers.values()].map((layer) => layer.length));
    const width = pad * 2 + (maxDepth + 1) * nodeW + maxDepth * gapX;
    const height = pad * 2 + rows * nodeH + (rows - 1) * gapY;
    const position = new Map();
    layers.forEach((layer, layerDepth) => {
      layer.forEach((node, index) => {
        position.set(node.name, {
          x: pad + layerDepth * (nodeW + gapX),
          y: pad + index * (nodeH + gapY)
        });
      });
    });
    const svg = svgElement('svg', {
      viewBox: `0 0 ${width} ${height}`, width, height, role: 'img',
      'aria-label': `Dependency graph with ${nodes.length} nodes`
    });
    svg.append(svgElement('title', null, `Dependency graph with ${nodes.length} nodes`));
    const defs = svgElement('defs');
    const marker = svgElement('marker', {
      id: 'graph-arrow', viewBox: '0 0 10 10', refX: 9, refY: 5,
      markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse'
    });
    marker.append(svgElement('path', { d: 'M0 0L10 5L0 10z', fill: '#7d97a1' }));
    defs.append(marker);
    svg.append(defs);
    nodes.forEach((node) => {
      (node.parents || []).forEach((parent) => {
        if (!byName.has(parent)) return;
        const from = position.get(parent);
        const to = position.get(node.name);
        const x1 = from.x + nodeW, y1 = from.y + nodeH / 2;
        const x2 = to.x, y2 = to.y + nodeH / 2;
        const bend = Math.max(24, Math.abs(x2 - x1) / 2);
        svg.append(svgElement('path', {
          class: 'edge', 'marker-end': 'url(#graph-arrow)',
          d: `M${x1} ${y1} C${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}`
        }));
      });
    });
    nodes.forEach((node) => {
      const { x, y } = position.get(node.name);
      const retrying = isRetrying(node.task);
      const group = svgElement('g', {
        class: `node ${retrying ? 'status-retrying' : statusClass(node.task.status)}`
      });
      group.append(svgElement('title', null,
        `${node.name} — ${retrying ? 'retrying' : node.task.status}`));
      group.append(svgElement('rect', { x, y, width: nodeW, height: nodeH, rx: 9 }));
      const label = String(node.name);
      group.append(svgElement('text', { x: x + 12, y: y + 22 },
        label.length > 24 ? `${label.slice(0, 23)}…` : label));
      group.append(svgElement('text', { x: x + 12, y: y + 42, class: 'node-status' },
        retrying ? `retrying · attempt ${node.task.attempts}` : node.task.status));
      svg.append(group);
    });
    const wrapper = element('div', null, 'graph-wrap');
    wrapper.append(svg);
    const notes = [];
    if (missing) notes.push(`${missing} prerequisite reference(s) point to missing nodes.`);
    if (unlayered.length) {
      notes.push(`${unlayered.length} node(s) could not be layered (cycle or downstream of one) and are shown in the final column.`);
    }
    notes.forEach((note) => wrapper.append(element('p', note, 'graph-note')));
    return wrapper;
  }

  function renderTask(task) {
    result.replaceChildren(element('h2', 'Task snapshot'));
    result.append(metadata([
      ['Task ID', task.id], ['Status', task.status], ['Version', task.version],
      ['Expert', task.expert_id], ['Attempts', task.attempts], ['Revisions', task.revisions],
      ['Input tokens', task.input_tokens], ['Output tokens', task.output_tokens],
      ['Deadline', formatTime(task.deadline_at)], ['Retry at', formatTime(task.retry_at)]
    ]));
    const failure = failureSection(task);
    if (failure) result.append(failure);
    result.append(table(
      ['Event ID', 'Type', 'Time', 'Reason'], [], 'Task events'
    ));
  }

  function appendEvents(events) {
    const body = result.querySelector('table:last-of-type tbody');
    events.forEach((event) => {
      const row = element('tr');
      [event.id, event.type, event.created_at, event.reason_code].forEach((value) => {
        row.append(element('td', value ?? '—'));
      });
      body.append(row);
    });
  }

  async function readEvents(gen, id, cursorValue, signal, tokenValue) {
    if (gen !== generation) return;
    const params = new URLSearchParams({ limit: '50' });
    if (cursorValue) params.set('cursor', cursorValue);
    const page = await get(`/v1/tasks/${encodeURIComponent(id)}/events?${params}`, signal, tokenValue, gen);
    if (gen !== generation) return;
    appendEvents(page.events);
    cursor = page.next_cursor;
    loadMore.hidden = !cursor;
    updated.textContent = `Events read at task version ${page.task_version}`;
  }

  async function lookup(queryKind, id, tokenValue) {
    if (!['task', 'graph'].includes(queryKind) || !id || !tokenValue) return;
    const gen = invalidate();
    if (gen !== generation) return;
    token = tokenValue;
    current = { kind: queryKind, id };
    controller = new AbortController();
    const { signal } = controller;
    credential.hidden = true;
    clear.hidden = false;
    refresh.hidden = false;
    message.textContent = 'Loading snapshot…';
    updated.textContent = '';
    result.replaceChildren();
    cursor = null;
    loadMore.hidden = true;
    loadMore.disabled = false;
    try {
      if (queryKind === 'graph') {
        const params = new URLSearchParams({ graph_id: id });
        const graph = await get(`/v1/graph?${params}`, signal, tokenValue, gen);
        if (gen !== generation) return;
        result.append(element('h2', `Graph ${graph.graph_id}`));
        result.append(element('h3', 'Dependency graph'));
        result.append(graphSvg(graph.nodes));
        result.append(table(
          ['Node', 'Prerequisites', 'Task ID', 'Status', 'Expert', 'Version', 'Attempts', 'Retry at'],
          graph.nodes.map((node) => [node.name, node.parents.join(', ') || '—', node.task.id,
            node.task.status, node.task.expert_id, node.task.version, node.task.attempts, node.task.retry_at]),
          'Graph nodes'
        ));
        message.textContent = `Loaded ${graph.nodes.length} nodes.`;
      } else {
        const task = await get(`/v1/tasks/${encodeURIComponent(id)}`, signal, tokenValue, gen);
        if (gen !== generation) return;
        renderTask(task);
        await readEvents(gen, id, null, signal, tokenValue);
        if (gen !== generation) return;
        message.textContent = 'Snapshot loaded.';
      }
    } catch (error) {
      if (gen !== generation || error?.name === 'AbortError') return;
      message.textContent = error instanceof Error ? error.message : 'Request failed.';
      if (!result.childNodes.length) result.append(element('p', 'No snapshot is available.'));
    }
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    lookup(kind.value, key.value, tokenInput.value);
  });
  refresh.addEventListener('click', () => lookup(current?.kind, current?.id, token));
  loadMore.addEventListener('click', async () => {
    const gen = generation;
    if (!current || current.kind !== 'task' || !cursor || !controller || loadMore.hidden || loadingMore === gen) return;
    const { id } = current;
    const cursorValue = cursor;
    const tokenValue = token;
    const { signal } = controller;
    if (gen !== generation) return;
    loadingMore = gen;
    loadMore.disabled = true;
    try {
      await readEvents(gen, id, cursorValue, signal, tokenValue);
      if (gen !== generation) return;
      message.textContent = 'Snapshot loaded.';
    } catch (error) {
      if (gen !== generation || error?.name === 'AbortError') return;
      message.textContent = error instanceof Error ? error.message : 'Request failed.';
    } finally {
      if (gen === generation && loadingMore === gen) {
        loadingMore = null;
        loadMore.disabled = false;
      }
    }
  });
  clear.addEventListener('click', () => {
    const gen = invalidate();
    if (gen !== generation) return;
    token = '';
    current = null;
    cursor = null;
    tokenInput.value = '';
    credential.hidden = false;
    clear.hidden = true;
    refresh.hidden = true;
    loadMore.hidden = true;
    loadMore.disabled = false;
    result.replaceChildren();
    updated.textContent = '';
    message.textContent = 'Locked. The token was cleared from this tab.';
  });

  const agentsBtn = document.querySelector('#agents-btn');
  const agentsResult = document.querySelector('#agents-result');
  if (agentsBtn) agentsBtn.addEventListener('click', async () => {
    const tokenValue = token || tokenInput.value;
    if (!tokenValue) { message.textContent = 'Enter the operator token first.'; return; }
    try {
      const data = await get('/v1/agents', undefined, tokenValue, generation);
      if (!data) return;
      const rows = (data.providers || []).map((p) => [
        p.name, p.configured ? 'configured' : 'not configured', p.model || '—', p.auth]);
      agentsResult.replaceChildren(table(['Provider', 'Status', 'Model', 'Access'], rows, 'Agent providers'));
    } catch (error) {
      message.textContent = error instanceof Error ? error.message : 'Request failed.';
    }
  });

  // Installable shell only: the worker precaches fixed static assets and
  // never sees operator data (see /sw.js). Registration failure (plain
  // HTTP on a non-loopback host, older browser) leaves the console as a
  // normal web page.
  if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js', {scope: '/'}).catch(() => {});
  }
})();
"""

_MANIFEST = """{
  "name": "ForgeMind",
  "short_name": "ForgeMind",
  "description": "Local multi-agent orchestration console",
  "lang": "en",
  "start_url": "/",
  "scope": "/",
  "display": "standalone",
  "background_color": "#122e35",
  "theme_color": "#122e35",
  "icons": [
    {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
    {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"}
  ]
}
"""

_OFFLINE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ForgeMind · Offline</title></head><body>
<h1>ForgeMind is not running</h1>
<p>The local ForgeMind service on this computer is stopped, so no task data
is available. Start it with <code>forgemind desktop</code> (or the desktop
launcher), then reload. Nothing from earlier sessions is shown here.</p>
</body></html>
"""

# Service worker: precache only the fixed, unauthenticated shell. API and
# agent-status responses (/v1/...) are network-only and never written to
# Cache Storage, so no task data or token-bearing response can persist.
_SW = """const CACHE = 'forgemind-shell-v1';
const SHELL = ['/offline.html', '/console.css', '/console.js',
  '/manifest.webmanifest', '/icon-192.png', '/icon-512.png'];
self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL))
    .then(() => self.skipWaiting()));
});
self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys
    .filter((k) => k.startsWith('forgemind-shell-') && k !== CACHE)
    .map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/v1/')) return; // network only, never cached
  if (event.request.mode === 'navigate') {
    event.respondWith(fetch(event.request)
      .catch(() => caches.match('/offline.html')));
    return;
  }
  if (SHELL.includes(url.pathname)) {
    event.respondWith(caches.match(url.pathname).then((hit) => hit ||
      fetch(event.request).then((response) => {
        if (response.ok && !response.redirected) {
          const copy = response.clone();
          caches.open(CACHE).then((c) => c.put(url.pathname, copy));
        }
        return response;
      })));
  }
});
"""


def _icon_png(size: int) -> bytes:
    """Deterministic stdlib PNG: dark rounded square, mint forge mark."""
    import struct
    import zlib

    bg = (18, 46, 53)
    fg = (113, 227, 191)
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            # Triangle outline + centre stem, matching the console logo.
            nx, ny = x / size, y / size
            on_top = abs(ny - 0.18) < 0.035 and 0.12 < nx < 0.88
            on_left = abs(nx - (0.12 + (ny - 0.18) * 0.53)) < 0.035 and 0.18 <= ny <= 0.88
            on_right = abs(nx - (0.88 - (ny - 0.18) * 0.53)) < 0.035 and 0.18 <= ny <= 0.88
            on_stem = abs(nx - 0.5) < 0.03 and 0.18 <= ny <= 0.88
            on_bar = abs(ny - 0.48) < 0.03 and 0.28 < nx < 0.72
            row += bytes(fg if (on_top or on_left or on_right or on_stem or on_bar) else bg)
        rows.append(b"\x00" + bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
            + chunk(b"IEND", b""))


ASSETS = {
    "/": (_HTML.encode("utf-8"), "text/html; charset=utf-8"),
    "/console.css": (_CSS.encode("utf-8"), "text/css; charset=utf-8"),
    "/console.js": (_JS.encode("utf-8"), "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": (_MANIFEST.encode("utf-8"), "application/manifest+json"),
    "/sw.js": (_SW.encode("utf-8"), "text/javascript; charset=utf-8"),
    "/offline.html": (_OFFLINE.encode("utf-8"), "text/html; charset=utf-8"),
    "/icon-192.png": (_icon_png(192), "image/png"),
    "/icon-512.png": (_icon_png(512), "image/png"),
}
