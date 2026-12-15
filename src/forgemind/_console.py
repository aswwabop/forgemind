"""Fixed, same-origin assets. Operator data enters the DOM only as text."""

_HTML = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ForgeMind · Local console</title>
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
<span id="updated"></span><button id="refresh" hidden>Refresh</button></div>
<section id="result" aria-label="Snapshot"></section>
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
@media(max-width:600px){form>* {width:100%}header span {display:none}.tools {gap:.5rem}}
"""
