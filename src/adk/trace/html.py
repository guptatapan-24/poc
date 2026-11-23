"""A run trace as one standalone HTML page: a flow chart (inline SVG) laid out from the trace alone, a summary bar, and a
detail panel that opens when a node is clicked. No network, no CDN, no clock: the same trace gives byte-identical
HTML. Every string is redacted again on the way in. Neutral styling, light and dark.
"""

from __future__ import annotations

import html
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..redaction import redact

NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 236, 66, 28, 34, 24
GOOD = {"ok", "pass", "approve", "done"}
BAD = {"fail", "error", "denied"}
WARN = {"changes", "not_done", "partial", "unknown", "stopped", "cancelled", "waiting"}


def tone(step: dict[str, Any]) -> str:
    st = step.get("status") or ""
    if step.get("kind") in ("verdict", "done", "test", "review", "error") or st in BAD or st in WARN:
        if st in GOOD:
            return "good"
        if st in BAD:
            return "bad"
        if st in WARN:
            return "warn"
    if st == "running":
        return "idle"
    if step.get("kind") == "loop":
        return "warn"
    return "info"


def fmt_s(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    return f"{seconds:.1f}s" if seconds < 100 else f"{seconds / 60:.1f}m"


def fmt_k(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def layout(steps: list[dict[str, Any]]) -> tuple[list[list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Rows of top-level steps (a parallel group shares a row) and each step's descendants in order."""
    if not steps:
        return [], {}
    root = steps[0]
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in steps[1:]:
        children[s["parent"] or root["id"]].append(s)
    top = [root] + children.get(root["id"], [])
    rows: list[list[dict[str, Any]]] = []
    for s in top:
        g = s.get("group")
        if g and rows and rows[-1][0].get("group") == g:
            rows[-1].append(s)
        else:
            rows.append([s])

    def descend(sid: str) -> list[dict[str, Any]]:
        out = []
        for c in children.get(sid, []):
            out.append(c)
            out += descend(c["id"])
        return out

    nested = {s["id"]: descend(s["id"]) for s in top}
    return rows, nested


def totals(steps: list[dict[str, Any]]) -> dict[str, Any]:
    by_role: dict[str, dict[str, int]] = defaultdict(lambda: {"in": 0, "out": 0, "cached": 0, "calls": 0})
    for s in steps:
        if s["kind"] == "model":
            r = by_role[s["role"]]
            r["calls"] += 1
            for k in ("in", "out", "cached"):
                r[k] += int((s.get("tokens") or {}).get(k) or 0)
    all_ = {k: sum(r[k] for r in by_role.values()) for k in ("in", "out", "cached", "calls")}
    return {"all": all_, "by_role": [(r, by_role[r]) for r in sorted(by_role)]}


def node_label(step: dict[str, Any], nested: list[dict[str, Any]]) -> tuple[str, str, str]:
    kind, role = step["kind"], step["role"]
    head = {"task": "TASK", "assign": str(role).upper(), "verdict": "VERDICT", "loop": "LOOP-BACK",
            "done": "DONE" if step.get("status") in GOOD else "NOT DONE", "plan": "PLAN", "context": "CONTEXT",
            "test": "CHECKS", "error": "ERROR"}.get(kind, kind.upper())
    rnd = (step.get("data") or {}).get("round")
    if rnd and kind in ("assign", "verdict", "test"):
        head += f" · round {rnd}"
    title = step.get("title") or ""
    tok = sum(int((c.get("tokens") or {}).get("in", 0)) + int((c.get("tokens") or {}).get("out", 0))
              for c in nested if c["kind"] == "model")
    tok += int((step.get("tokens") or {}).get("in", 0)) + int((step.get("tokens") or {}).get("out", 0))
    tools = sum(1 for c in nested if c["kind"] in ("tool", "edit"))
    models = sum(1 for c in nested if c["kind"] == "model")
    dur = (step["end"] - step["start"]) if step.get("end") else None
    bits = [fmt_s(dur)]
    if models or tok:
        bits.append(f"{fmt_k(tok)} tok")
    if models:
        bits.append(f"{models} model")
    if tools:
        bits.append(f"{tools} tool")
    return head, title, " · ".join(bits)


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def svg(rows: list[list[dict[str, Any]]], nested: dict[str, list[dict[str, Any]]]) -> tuple[str, int, int]:
    cols = max((len(r) for r in rows), default=1)
    width = PAD * 2 + cols * NODE_W + (cols - 1) * GAP_X + 60
    height = PAD * 2 + len(rows) * NODE_H + max(0, len(rows) - 1) * GAP_Y
    pos: dict[str, tuple[int, int]] = {}
    for r, row in enumerate(rows):
        row_w = len(row) * NODE_W + (len(row) - 1) * GAP_X
        x0 = 60 + PAD + ((cols * NODE_W + (cols - 1) * GAP_X) - row_w) // 2
        for c, s in enumerate(row):
            pos[s["id"]] = (x0 + c * (NODE_W + GAP_X), PAD + r * (NODE_H + GAP_Y))
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
             f'height="{height}" role="img" aria-label="Run flow chart">',
             '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
             'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="arrowhead"/></marker></defs>']
    for r in range(len(rows) - 1):
        for a in rows[r]:
            for b in rows[r + 1]:
                ax, ay = pos[a["id"]]
                bx, by = pos[b["id"]]
                x1, y1, x2, y2 = ax + NODE_W // 2, ay + NODE_H, bx + NODE_W // 2, by
                mid = (y1 + y2) // 2
                parts.append(f'<path class="edge" d="M{x1},{y1} C{x1},{mid} {x2},{mid} {x2},{y2 - 2}" '
                             'marker-end="url(#arr)"/>')
    for row in rows:
        for s in row:
            back = (s.get("data") or {}).get("back_to")
            if s["kind"] == "loop" and back in pos:
                sx, sy = pos[s["id"]]
                tx, ty = pos[back]
                left = min(sx, tx) - 40
                parts.append(f'<path class="edge loop" d="M{sx},{sy + NODE_H // 2} C{left},{sy + NODE_H // 2} '
                             f'{left},{ty + NODE_H // 2} {tx - 2},{ty + NODE_H // 2}" marker-end="url(#arr)"/>')
    for row in rows:
        for s in row:
            x, y = pos[s["id"]]
            head, title, meta = node_label(s, nested.get(s["id"], []))
            t = tone(s)
            parts.append(
                f'<g class="node {t}" data-id="{s["id"]}" tabindex="0" role="button" '
                f'aria-label="{html.escape(head + ": " + title, quote=True)}">'
                f'<rect x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="10"/>'
                f'<rect class="band" x="{x}" y="{y}" width="6" height="{NODE_H}" rx="3"/>'
                f'<text class="h" x="{x + 16}" y="{y + 20}">{html.escape(clip(head, 30))}</text>'
                f'<text class="t" x="{x + 16}" y="{y + 39}">{html.escape(clip(title, 34))}</text>'
                f'<text class="m" x="{x + 16}" y="{y + 56}">{html.escape(clip(meta, 40))}</text></g>')
    parts.append("</svg>")
    return "".join(parts), width, height


CSS = """
:root{--bg:#f6f7f9;--panel:#ffffff;--ink:#1d2330;--muted:#5d6676;--line:#c9d0db;--accent:#3a6ac6;
--good:#1f8a4c;--bad:#c0392b;--warn:#b7791f;--idle:#8a94a6;--code:#f0f2f5;--sel:#3a6ac6}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#11151c;--panel:#1a2029;--ink:#e6e9ef;
--muted:#9aa4b5;--line:#364152;--accent:#7aacf6;--good:#4cc38a;--bad:#ef6b5b;--warn:#e0a84a;--idle:#7d8799;
--code:#141920;--sel:#7aacf6}}
:root[data-theme="dark"]{--bg:#11151c;--panel:#1a2029;--ink:#e6e9ef;--muted:#9aa4b5;--line:#364152;--accent:#7aacf6;
--good:#4cc38a;--bad:#ef6b5b;--warn:#e0a84a;--idle:#7d8799;--code:#141920;--sel:#7aacf6}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{padding:14px 20px;border-bottom:1px solid var(--line);background:var(--panel)}
h1{font-size:17px;margin:0 0 4px}.req{color:var(--muted);white-space:pre-wrap;max-height:4.5em;overflow:auto}
.bar{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
.chip{border:1px solid var(--line);border-radius:999px;padding:3px 10px;font-size:12.5px;background:var(--bg)}
.chip b{font-weight:600}.chip.good{border-color:var(--good);color:var(--good)}
.chip.bad{border-color:var(--bad);color:var(--bad)}.chip.warn{border-color:var(--warn);color:var(--warn)}
main{display:grid;grid-template-columns:minmax(0,1fr) minmax(380px,40%);height:calc(100vh - 128px);min-height:420px}
#chart{overflow:auto;padding:8px}#detail{border-left:1px solid var(--line);background:var(--panel);overflow:auto;
padding:14px 18px}
@media (max-width:900px){main{grid-template-columns:1fr;height:auto}#detail{border-left:0;border-top:1px solid var(--line)}}
svg{display:block;margin:0 auto}.edge{fill:none;stroke:var(--line);stroke-width:1.6}
.edge.loop{stroke:var(--warn);stroke-dasharray:6 5}.arrowhead{fill:var(--line)}
.node{cursor:pointer;outline:none}.node rect{fill:var(--panel);stroke:var(--line);stroke-width:1.3}
.node:hover rect,.node:focus rect{stroke:var(--sel)}.node.sel rect{stroke:var(--sel);stroke-width:2.6}
.node .band{stroke:none}.node.info .band{fill:var(--accent)}.node.good .band{fill:var(--good)}
.node.bad .band{fill:var(--bad)}.node.warn .band{fill:var(--warn)}.node.idle .band{fill:var(--idle)}
.node.good rect:first-child{stroke:var(--good)}.node.bad rect:first-child{stroke:var(--bad)}
.node.warn rect:first-child{stroke:var(--warn)}
.node text{fill:var(--ink)}.node .h{font-size:11.5px;font-weight:700;letter-spacing:.04em;fill:var(--muted)}
.node .t{font-size:13px}.node .m{font-size:11.5px;fill:var(--muted)}
#detail h2{font-size:15px;margin:0 0 6px}.kv{display:grid;grid-template-columns:110px 1fr;gap:3px 10px;font-size:13px}
.kv div:nth-child(odd){color:var(--muted)}pre{background:var(--code);border:1px solid var(--line);border-radius:6px;
padding:8px 10px;overflow:auto;max-height:340px;font:12px/1.4 ui-monospace,Consolas,monospace;white-space:pre-wrap;
word-break:break-word}details{border:1px solid var(--line);border-radius:6px;margin:6px 0;background:var(--bg)}
summary{cursor:pointer;padding:5px 9px;font-size:13px}details>div{padding:0 9px 8px}
.st{font-weight:600}.st.good{color:var(--good)}.st.bad{color:var(--bad)}.st.warn{color:var(--warn)}
.muted{color:var(--muted)}button{font:inherit;background:var(--bg);color:var(--ink);border:1px solid var(--line);
border-radius:6px;padding:2px 9px;cursor:pointer;float:right}
table.roles{border-collapse:collapse;font-size:12.5px;margin-top:6px}table.roles td,table.roles th{padding:2px 8px;
border-bottom:1px solid var(--line);text-align:right}table.roles th:first-child,table.roles td:first-child{text-align:left}
"""

JS = r"""
(function(){
var T=JSON.parse(document.getElementById('trace').textContent);
var byId={};T.steps.forEach(function(s){byId[s.id]=s;});
var kids={};T.steps.forEach(function(s){if(s.parent){(kids[s.parent]=kids[s.parent]||[]).push(s);}});
function el(t,c,x){var e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e;}
function tone(st){return ({ok:'good',pass:'good',approve:'good',done:'good',fail:'bad',error:'bad',denied:'bad',
changes:'warn',not_done:'warn',unknown:'warn',stopped:'warn',cancelled:'warn',waiting:'warn'})[st]||'';}
function txt(v){return typeof v==='string'?v:JSON.stringify(v,null,1);}
function dur(s){return s.end?((s.end-s.start).toFixed(2)+'s'):'running';}
function block(parent,label,v){if(v===undefined||v===null||v===''||(Array.isArray(v)&&!v.length))return;
parent.appendChild(el('div','muted',label));parent.appendChild(el('pre',null,txt(v)));}
function stepBody(s,box){
var kv=el('div','kv');
[['kind',s.kind],['role',s.role],['agent',s.agent],['status',s.status],['time',dur(s)],
['tokens',s.tokens&&(s.tokens.in||s.tokens.out)?(s.tokens.in+' in / '+s.tokens.out+' out / '+s.tokens.cached+' cached'):'']]
.forEach(function(p){if(p[1]){kv.appendChild(el('div',null,p[0]));var v=el('div',p[0]==='status'?'st '+tone(p[1]):null,p[1]);kv.appendChild(v);}});
box.appendChild(kv);
var p=s.parts||{};var pk=Object.keys(p).filter(function(k){return p[k];}).sort();
if(pk.length)block(box,'input tokens by part',pk.map(function(k){return k+': '+p[k];}).join('\n'));
var d=s.data||{};Object.keys(d).sort().forEach(function(k){block(box,k,d[k]);});}
function descend(id,out){(kids[id]||[]).forEach(function(c){out.push(c);descend(c.id,out);});return out;}
function show(id){
var s=byId[id];if(!s)return;
document.querySelectorAll('.node.sel').forEach(function(n){n.classList.remove('sel');});
var n=document.querySelector('.node[data-id="'+id+'"]');if(n)n.classList.add('sel');
var box=document.getElementById('detail');box.innerHTML='';
var close=el('button',null,'close');close.onclick=function(){box.innerHTML='';box.appendChild(el('p','muted','Click a node to see what that step did.'));
if(n)n.classList.remove('sel');};box.appendChild(close);
box.appendChild(el('h2',null,s.title));stepBody(s,box);
var sub=descend(id,[]);
if(sub.length){box.appendChild(el('h2',null,'Steps inside ('+sub.length+')'));
sub.forEach(function(c){var det=el('details');var sm=el('summary');
var label=c.kind+' · '+c.title+' · '+dur(c);
if(c.tokens&&(c.tokens.in||c.tokens.out))label+=' · '+c.tokens.in+'→'+c.tokens.out+' tok';
sm.appendChild(el('span','st '+tone(c.status),'● '));sm.appendChild(document.createTextNode(label));
det.appendChild(sm);var inner=el('div');stepBody(c,inner);det.appendChild(inner);box.appendChild(det);});}
}
document.querySelectorAll('.node').forEach(function(n){
n.addEventListener('click',function(){show(n.getAttribute('data-id'));});
n.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();show(n.getAttribute('data-id'));}});});
document.getElementById('theme').onclick=function(){var r=document.documentElement;
var cur=r.getAttribute('data-theme');var dark=cur?cur==='dark':window.matchMedia('(prefers-color-scheme: dark)').matches;
r.setAttribute('data-theme',dark?'light':'dark');};
})();
"""


def render(trace: dict[str, Any]) -> str:
    """The page for one trace (`Trace.to_dict()`). Deterministic: nothing but the trace goes in."""
    trace = redact(trace)
    steps = trace.get("steps") or []
    rows, nested = layout(steps)
    chart, _, _ = svg(rows, nested)
    t = totals(steps)
    summary = trace.get("summary") or {}
    end, start = trace.get("ended"), trace.get("started")
    seconds = (end - start) if (end and start) else None
    verdicts = [s for s in steps if s["kind"] == "verdict"]
    rounds = summary.get("rounds")
    done = [s for s in steps if s["kind"] == "done"]
    status = trace.get("status") or (done[-1]["status"] if done else "unknown")
    a = t["all"]
    chips = [f'<span class="chip {"good" if status in GOOD else "warn" if status in WARN else "bad"}">'
             f'<b>{html.escape(str(status).upper().replace("_", " "))}</b></span>',
             f'<span class="chip">time <b>{fmt_s(seconds)}</b></span>',
             f'<span class="chip">tokens <b>{a["in"] + a["out"]:,}</b> ({a["in"]:,} in / {a["out"]:,} out / '
             f'{a["cached"]:,} cached)</span>',
             f'<span class="chip">model calls <b>{a["calls"]}</b></span>']
    if rounds:
        chips.append(f'<span class="chip">rounds <b>{int(rounds)}</b></span>')
    for v in verdicts:
        st = v.get("status") or ""
        chips.append(f'<span class="chip {"good" if st in GOOD else "warn" if st in WARN else "bad"}">'
                     f'{html.escape(v["role"])} <b>{html.escape(st.upper())}</b></span>')
    role_rows = "".join(f"<tr><td>{html.escape(r)}</td><td>{v['calls']}</td><td>{v['in']:,}</td><td>{v['out']:,}</td>"
                        f"<td>{v['cached']:,}</td></tr>" for r, v in t["by_role"])
    by_part = summary.get("by_part") or {}
    part_rows = "".join(f"<tr><td>{html.escape(k)}</td><td>{int(v):,}</td></tr>"
                        for k, v in sorted(by_part.items()) if v)
    data = (json.dumps(trace, sort_keys=True, ensure_ascii=True)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    labels = trace.get("labels") or {}
    label_text = " · ".join(f"{k} {v}" for k, v in sorted(labels.items())
                            if isinstance(v, (str, int, float)) and not isinstance(v, bool) and v != "")
    title = f"Run {trace.get('run_id', '')}"
    req = trace.get("request") or ""
    return (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body>"
        f"<header><button id=\"theme\" type=\"button\">theme</button>"
        f"<h1>{html.escape(title)}{(' · ' + html.escape(label_text)) if label_text else ''}</h1>"
        f"<div class=\"req\">{html.escape(req)}</div><div class=\"bar\">{''.join(chips)}</div></header>"
        f"<main><div id=\"chart\">{chart}</div><aside id=\"detail\" aria-live=\"polite\">"
        "<p class=\"muted\">Click a node to see what that step did: tool calls with arguments and results, model calls "
        "with tokens, changes, check output, findings.</p>"
        f"<h2>Tokens by role</h2><table class=\"roles\"><tr><th>role</th><th>calls</th><th>in</th><th>out</th>"
        f"<th>cached</th></tr>{role_rows}</table>"
        + (f"<h2 style=\"margin-top:14px\">Input tokens by part</h2><table class=\"roles\">{part_rows}</table>"
           if part_rows else "")
        + f"</aside></main><script type=\"application/json\" id=\"trace\">{data}</script>"
        f"<script>{JS}</script></body></html>\n")
