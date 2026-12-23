"""Smith's own page (new in 2.0.0): dashboard.html in the Smith home folder, rewritten at every look.

One file, no internet, no scripts: open it with open_smith.bat (or keep it open; it reloads itself every
minute). Everything shown comes from status.json, already redacted.
"""

from __future__ import annotations

import html
import time

from smith import util

COLOR = {"critical": "#ff5c5c", "warning": "#ffb347", "info": "#6cb6ff"}
WORD = {"critical": "Look now", "warning": "Worth a look", "info": "For your information"}

CSS = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:#0b0f0c;color:#d7e3d8;font:15px/1.5 'Segoe UI',system-ui,sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0;color:#7dff9a;letter-spacing:.5px}
h2{font-size:14px;text-transform:uppercase;letter-spacing:1.5px;color:#7f9884;margin:34px 0 10px}
.sub{color:#7f9884;font-size:13px}
.top{display:grid;grid-template-columns:200px 1fr;gap:20px;margin-top:22px}
@media(max-width:720px){.top{grid-template-columns:1fr}}
.card{background:#121814;border:1px solid #1f2a22;border-radius:12px;padding:16px 18px}
.score{text-align:center}
.score .n{font-size:64px;font-weight:700;line-height:1}
.score .g{text-transform:uppercase;letter-spacing:2px;font-size:12px;margin-top:6px}
ol.next{margin:0;padding-left:20px}
ol.next li{margin:0 0 12px}
ol.next b{color:#fff}
.do{color:#a9c4ad}
.min{color:#7f9884;font-size:12px}
.flag{border-left:4px solid #444;margin:0 0 10px}
.flag .t{font-weight:600;color:#fff}
.flag pre{white-space:pre-wrap;font:13px/1.45 Consolas,monospace;color:#a9c4ad;margin:8px 0 0}
.tag{display:inline-block;font-size:11px;border-radius:99px;padding:1px 9px;margin-right:8px;color:#0b0f0c;font-weight:700}
.muted{color:#7f9884}
table{width:100%;border-collapse:collapse}
td,th{text-align:left;padding:6px 8px;border-bottom:1px solid #1f2a22;font-size:14px;vertical-align:top}
th{color:#7f9884;font-weight:500;font-size:12px;text-transform:uppercase;letter-spacing:1px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:8px}
.pill{display:inline-block;border:1px solid #1f2a22;border-radius:8px;padding:6px 12px;margin:0 8px 8px 0}
.pill b{color:#fff}
details summary{cursor:pointer;color:#7f9884}
"""


def esc(text) -> str:
    return html.escape(str(text if text is not None else "").replace("**", "").replace("`", ""))


def _since(iso: str, now: float) -> str:
    ts = util.parse_iso(iso)
    return util.age_words(now - ts) if ts else "?"


def _score_color(value: int) -> str:
    return "#7dff9a" if value >= 90 else "#d8e36c" if value >= 70 else "#ffb347" if value >= 50 else "#ff5c5c"


def _flag_card(flag: dict, now: float) -> str:
    level = flag.get("level", "info")
    color = COLOR.get(level, "#888")
    parts = [f'<div class="card flag" style="border-left-color:{color}">',
             f'<span class="tag" style="background:{color}">{esc(WORD.get(level, level))}</span>',
             f'<span class="t">{esc(flag.get("agent"))}: {esc(flag.get("title"))}</span> ',
             f'<span class="muted">open for {esc(_since(flag.get("since"), now))}</span>']
    if flag.get("do"):
        mins = f' <span class="min">(about {int(flag["minutes"])} min)</span>' if flag.get("minutes") else ""
        parts.append(f'<div class="do"><b>What to do:</b> {esc(flag["do"])}{mins}</div>')
    if flag.get("detail"):
        parts.append(f'<details><summary>Details</summary><pre>{esc(flag["detail"])}</pre></details>')
    parts.append("</div>")
    return "".join(parts)


def render(status: dict, now: float | None = None) -> str:
    now = time.time() if now is None else now
    score = status.get("score") or {}
    value = int(score.get("value", 0))
    flags = [f for f in status.get("flags") or [] if isinstance(f, dict)]
    live = [f for f in flags if not f.get("accepted")]
    accepted = [f for f in flags if f.get("accepted")]
    out = ["<!doctype html><html lang='en'><head><meta charset='utf-8'>",
           "<meta http-equiv='refresh' content='60'><meta name='viewport' content='width=device-width,initial-scale=1'>",
           f"<title>Smith {esc(status.get('version'))}</title><style>{CSS}</style></head><body><div class='wrap'>",
           f"<h1>SMITH <span class='sub'>security agent {esc(status.get('version'))}</span></h1>",
           f"<div class='sub'>Last look {esc(time.strftime('%a %d %b %H:%M', time.localtime(now)))} · "
           f"{esc(status.get('watching'))} · {'PAUSED · ' if status.get('paused') else ''}"
           f"{esc(status.get('discord'))} · this page reloads every minute</div>",
           "<div class='top'>",
           f"<div class='card score'><div class='n' style='color:{_score_color(value)}'>{value}</div>"
           f"<div class='g' style='color:{_score_color(value)}'>{esc(score.get('grade', ''))}</div>"
           "<div class='sub' style='margin-top:10px'>Security score out of 100. Every open security flag you have "
           "not accepted takes points off.</div></div>",
           "<div class='card'><h2 style='margin-top:0'>Do next</h2>"]
    steps = status.get("do_next") or []
    if steps:
        out.append("<ol class='next'>")
        for s in steps:
            mins = f" <span class='min'>(about {int(s['minutes'])} min)</span>" if s.get("minutes") else ""
            out.append(f"<li><b>{esc(s.get('title'))}</b><div class='do'>{esc(s.get('do') or 'See the details below.')}{mins}</div></li>")
        out.append("</ol>")
    else:
        out.append("<div class='do'>Nothing. The system is in order. For now.</div>")
    out.append("</div></div>")

    out.append(f"<h2>Open flags ({len(live)})</h2>")
    out += [_flag_card(f, now) for f in live] or ["<div class='card muted'>No open flags.</div>"]
    if accepted:
        out.append(f"<h2>Accepted by you ({len(accepted)})</h2><div class='card'><table>"
                   "<tr><th>Flag</th><th>Accepted</th><th>Until</th></tr>")
        for f in accepted:
            until = f.get("accepted_until")
            out.append(f"<tr><td>{esc(f.get('agent'))}: {esc(f.get('title'))}</td>"
                       f"<td>{esc(_since(f.get('accepted_at'), now))} ago</td>"
                       f"<td>{esc(until[:10]) if until else 'until it changes'}</td></tr>")
        out.append("</table><div class='sub' style='margin-top:8px'>Accepted flags come back by themselves when they "
                   "grow or get more serious. To un-accept one: accept_smith.bat.</div></div>")

    agents = status.get("agents") or {}
    if agents:
        out.append("<h2>Agents</h2><div class='card'><table><tr><th>Agent</th><th>Version</th><th>State</th></tr>")
        dot = {"ok": "#7dff9a", "off": "#7f9884", "down": "#ff5c5c"}
        for name, info in agents.items():
            if isinstance(info, dict):
                out.append(f"<tr><td><span class='dot' style='background:{dot.get(info.get('state'), '#ffb347')}'></span>"
                           f"{esc(name)}</td><td>{esc(info.get('version') or '')}</td><td>{esc(info.get('words'))}</td></tr>")
        out.append("</table></div>")

    wk = status.get("week") or {}
    out.append("<h2>The last 7 days</h2><div>")
    for label, key in (("looks", "looks"), ("messages posted", "posted"), ("flags opened", "opened"),
                       ("flags cleared", "cleared"), ("reminders", "repeats")):
        out.append(f"<span class='pill'><b>{int(wk.get(key, 0))}</b> {label}</span>")
    out.append("</div>")

    checks = status.get("checks") or {}
    if checks:
        out.append("<h2>What I check</h2><div class='card'><table><tr><th>Check</th><th>Usual time</th><th>Failures</th></tr>")
        for name, rec in checks.items():
            out.append(f"<tr><td>{esc(name)}</td><td>{float(rec.get('avg_s', 0)):.2f} s</td><td>{int(rec.get('fails', 0))}</td></tr>")
        out.append("</table></div>")
    out.append("<div class='sub' style='margin-top:30px'>Smith only watches unless you switch fixing on "
               "(fix_mode_smith.bat). It can never trade, approve, restart an agent or touch the Robinhood token."
               "</div></div></body></html>")
    return "".join(out)
