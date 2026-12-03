#!/usr/bin/env python3.12

from __future__ import annotations

import threading

_TMPL_CACHE: dict[tuple[int, str], object] = {}
_TMPL_LOCK = threading.Lock()


def _render_page(src: str, **ctx) -> str:
    """Render a page template that is compiled once per process.

    render_template_string() re-parses and re-compiles the whole template on
    every request.  Profiling put that compile at the entire cost of a page
    hit (~7 ms of CPU per render; five renders took 35 ms).  These page
    templates take only css/js, so a compiled Jinja template is safe to keep
    and reuse across waitress threads - Template.render() builds a fresh
    context for each call.
    """
    from flask import current_app
    env = current_app.jinja_env
    key = (id(env), src)
    tpl = _TMPL_CACHE.get(key)
    if tpl is None:
        with _TMPL_LOCK:
            tpl = _TMPL_CACHE.get(key)
            if tpl is None:
                tpl = env.from_string(src)
                _TMPL_CACHE[key] = tpl
    return tpl.render(**ctx)

CSS = """
:root{
  --bg:#04060a;--bg2:#070b12;
  --panel:#0f1a29;--panel2:#162538;--panel3:#1d3150;
  --line:#1c2b40;--line2:#263a54;--line3:#37527a;
  --txt:#e8eef7;--dim:#7d8ba0;--dim2:#556278;
  --blue:#4da6ff;--blue2:#2b7fd9;--blue3:#0d2240;
  --red:#ff5c5c;--red2:#b91c1c;--red3:#3a0d0d;
  --yellow:#eab308;
  --glow:0 0 18px rgba(77,166,255,.16);
  --glow-strong:0 0 34px rgba(77,166,255,.32);
  --r:0px;
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{
  background:
    radial-gradient(ellipse 900px 500px at 12% -5%, rgba(77,166,255,.07), transparent 60%),
    radial-gradient(ellipse 800px 500px at 95% 105%, rgba(77,166,255,.06), transparent 60%),
    var(--bg);
  color:var(--txt);min-height:100vh;
  font:13px/1.5 "Inter","Segoe UI",system-ui,-apple-system,Arial,sans-serif;
  -webkit-font-smoothing:antialiased;
}
a{color:var(--blue);text-decoration:none}
.mono{font-family:ui-monospace,"SF Mono",Consolas,monospace}
.up{color:var(--blue)}.down{color:var(--red)}.mut{color:var(--dim)}
.empty{color:var(--dim);font-size:12px;padding:14px;text-align:center}
.err{color:var(--red);font-size:13px;padding:16px}
::-webkit-scrollbar{width:9px;height:9px}
::-webkit-scrollbar-thumb{background:var(--line2);border-radius:6px}
::-webkit-scrollbar-thumb:hover{background:var(--line3)}
::-webkit-scrollbar-track{background:transparent}

/* ---------- layout: sidebar + main ---------- */
.layout{display:grid;grid-template-columns:216px 1fr;min-height:100vh}
.sidebar{
  background:var(--panel);
  padding:18px 0 14px;display:flex;flex-direction:column;gap:2px;
  position:sticky;top:0;height:100vh;overflow-y:auto;
}
.sb-brand{padding:0 18px 4px;display:flex;align-items:center;gap:10px;
  font-size:14px;font-weight:700;letter-spacing:2.5px;color:#fff;white-space:nowrap}
.sb-brand b{color:var(--blue)}
.sb-brand .logo{width:26px;height:26px;border-radius:0px;flex:none;
  background:linear-gradient(135deg,var(--blue),var(--blue));
  box-shadow:var(--glow-strong)}
.sb-sub{padding:2px 18px 14px;font-size:9px;letter-spacing:2.5px;color:var(--dim2);
  text-transform:uppercase}
.sb-section{font-size:9.5px;letter-spacing:2.2px;color:var(--dim2);
  text-transform:uppercase;padding:14px 18px 6px;font-weight:600}
.sb-item{display:flex;align-items:center;gap:10px;margin:0 8px;padding:8px 10px;
  color:var(--dim);font-size:12.5px;border-radius:0px;cursor:pointer;
  background:transparent;transition:all .12s}
.sb-item:hover{color:#fff;background:var(--panel3)}
.sb-item.on{color:#fff;background:linear-gradient(90deg,var(--blue3),var(--panel3));
  box-shadow:inset 0 0 24px rgba(77,166,255,.06)}
.sb-item .ic{width:16px;text-align:center;font-size:13px;color:var(--blue)}
.sb-item .badge{margin-left:auto;background:var(--blue3);color:var(--blue);
  font-size:10px;padding:1px 8px;border-radius:0px;font-weight:600;
  font-family:ui-monospace,Consolas,monospace}
.sb-item .badge.off{background:var(--red3);color:var(--red)}
.sb-foot{margin-top:auto;padding:12px 18px 0;font-size:10px;color:var(--dim2);
  letter-spacing:1px}

/* ---------- main column ---------- */
.main{min-width:0}
.topbar{display:flex;align-items:center;gap:18px;padding:0 22px;height:56px;
  background:var(--panel);backdrop-filter:blur(8px);
  position:sticky;top:0;z-index:30}
.page-title{font-size:15px;font-weight:700;letter-spacing:3px;color:#fff}
.page-sub{font-size:10.5px;color:var(--dim);letter-spacing:1px;margin-top:1px}
.spacer{flex:1}
.status-pill{display:flex;align-items:center;gap:8px;padding:6px 14px;
  border-radius:0px;background:var(--panel3);
  font-size:10.5px;letter-spacing:1.8px;color:var(--dim);font-weight:600}
.status-pill .dot{width:8px;height:8px;border-radius:0px;background:var(--blue);
  box-shadow:0 0 10px var(--blue);animation:pulse 2.4s infinite}
.status-pill.bad .dot{background:var(--red);box-shadow:0 0 10px var(--red);
  animation:none}
.status-pill.bad{color:var(--red)}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.45}}
#clock{color:var(--dim);font-size:12px;letter-spacing:1px}

/* ---------- content ---------- */
.wrap{padding:18px 22px;max-width:1720px;margin:0 auto}

/* KPI cards */
.kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(178px,1fr));
  gap:12px;margin-bottom:16px}
.kpi{background:var(--panel2);
  border-radius:0px;padding:14px 16px;
  position:relative;overflow:hidden;transition:background .15s}
.kpi:hover{background:var(--panel3)}
.kpi .k{font-size:9.5px;letter-spacing:1.8px;color:var(--dim);text-transform:uppercase}
.kpi .v{font-size:23px;font-weight:600;margin-top:7px;
  font-family:ui-monospace,Consolas,monospace;letter-spacing:-.5px;color:#fff}
.kpi .v.up{color:var(--blue);text-shadow:0 0 16px rgba(77,166,255,.35)}
.kpi .v.down{color:var(--red);text-shadow:0 0 16px rgba(255,92,92,.3)}
.kpi .sub{font-size:10.5px;color:var(--dim);margin-top:5px}

/* panels + sections */
.grid{display:grid;gap:14px}
.accounts{grid-template-columns:1fr 1fr;align-items:start}
.accounts.mid{grid-template-columns:1fr auto 1fr;align-items:stretch}
.midclose{display:flex;align-items:center;justify-content:center;padding:6px 2px}
.btn.big{padding:6px 12px;font-size:10px;font-weight:700;letter-spacing:.14em;
  line-height:1.2;background:linear-gradient(160deg,#2a0e0e,#180808);
  border:0;color:#ffb4b4;border-radius:12px;white-space:nowrap;
  box-shadow:0 1px 6px rgba(0,0,0,.5),inset 0 1px 0 rgba(255,92,92,.15);
  transition:transform .08s ease,box-shadow .08s ease,background .08s ease,
  color .08s ease;cursor:pointer}
.btn.big:hover{color:#fff;
  background:linear-gradient(160deg,#4a1717,#260b0b);
  box-shadow:0 0 12px rgba(255,92,92,.28),inset 0 1px 0 rgba(255,92,92,.28);
  transform:translateY(-1px)}
.btn.big:active{transform:scale(.94);
  box-shadow:0 0 6px rgba(255,92,92,.35),inset 0 1px 0 rgba(255,92,92,.3)}
.btn.big:disabled{opacity:.55;cursor:progress;transform:none}
.btn.big.pop{animation:pop .18s ease}
.btn.close-top{display:inline-flex;align-items:center;gap:6px;padding:6px 16px;
  font-size:11px;font-weight:700;letter-spacing:.12em;line-height:1.2;
  background:linear-gradient(160deg,#2a0e0e,#180808);
  border:0;color:#ffb4b4;border-radius:9px;white-space:nowrap;
  box-shadow:0 1px 6px rgba(0,0,0,.5),inset 0 1px 0 rgba(255,92,92,.15);
  transition:transform .08s ease,box-shadow .08s ease,background .08s ease,
  color .08s ease;cursor:pointer}
.btn.close-top:hover{color:#fff;
  background:linear-gradient(160deg,#4a1717,#260b0b);
  box-shadow:0 0 12px rgba(255,92,92,.28),inset 0 1px 0 rgba(255,92,92,.28);
  transform:translateY(-1px)}
.btn.close-top:active{transform:scale(.94);
  box-shadow:0 0 6px rgba(255,92,92,.35),inset 0 1px 0 rgba(255,92,92,.3)}
.btn.close-top:disabled{opacity:.55;cursor:progress;transform:none}
/* big solid-red CLOSE bar above the ACCOUNT 1 panel */
.closebar{display:flex;justify-content:flex-start;margin-bottom:10px}
.btn.close-main{display:inline-flex;align-items:center;justify-content:center;
  gap:8px;padding:10px 30px;font-size:13px;font-weight:800;
  letter-spacing:.16em;line-height:1.2;
  background:linear-gradient(160deg,#ef4444,#b91c1c);
  border:0;color:#fff;border-radius:10px;white-space:nowrap;
  cursor:pointer;box-shadow:0 0 18px rgba(255,92,92,.35),0 2px 10px rgba(0,0,0,.5);
  transition:transform .08s ease,box-shadow .08s ease,filter .08s ease}
.btn.close-main:hover{filter:brightness(1.12);
  box-shadow:0 0 26px rgba(255,92,92,.5),0 2px 10px rgba(0,0,0,.5);
  transform:translateY(-1px)}
.btn.close-main:active{transform:scale(.95)}
.btn.close-main:disabled{opacity:.6;cursor:progress;transform:none}
@keyframes pop{0%{transform:scale(1)}40%{transform:scale(.9)}100%{transform:scale(1)}}
/* small cool ORDER button (replaces the old full-width block) */
.btn.order-mini{display:inline-flex;align-items:center;gap:6px;padding:5px 13px;
  font-size:10px;font-weight:700;letter-spacing:.14em;border-radius:11px;
  background:linear-gradient(160deg,#0e1e33,#0a1220);border:0;
  color:#7db9ff;cursor:pointer;white-space:nowrap;
  box-shadow:0 1px 6px rgba(0,0,0,.4),inset 0 1px 0 rgba(77,166,255,.18);
  transition:transform .08s ease,box-shadow .08s ease,color .08s ease;
  width:auto;max-width:230px}
.btn.order-mini:hover{background:linear-gradient(160deg,#123056,#0c1a2e);color:#fff;
  box-shadow:0 0 12px rgba(77,166,255,.32),inset 0 1px 0 rgba(77,166,255,.3);
  transform:translateY(-1px)}
.btn.order-mini:active{transform:scale(.94)}
.btn.order-mini:disabled{opacity:.55;cursor:progress;transform:none}
.btn.order-mini.pop{animation:pop .18s ease}
/* NEWS sits beside ORDER / SCHEDULE / STOPEXE and is deliberately a notch
   bigger: it opens the week-of-events panel, not a single order. */
.btn.order-mini.news{padding:9px 24px;font-size:12px;letter-spacing:.18em;
  border-radius:13px;color:#ffd479;
  background:linear-gradient(160deg,#2a2109,#161005);
  box-shadow:0 1px 8px rgba(0,0,0,.45),0 0 14px rgba(255,196,77,.16),
  inset 0 1px 0 rgba(255,196,77,.25)}
.btn.order-mini.news:hover{background:linear-gradient(160deg,#3d300d,#1d1506);color:#fff;
  box-shadow:0 0 22px rgba(255,196,77,.4),inset 0 1px 0 rgba(255,196,77,.35)}
.order-wrap{display:flex;justify-content:center;margin-top:10px}
@media(max-width:1180px){.accounts{grid-template-columns:1fr}
  .accounts.mid{grid-template-columns:1fr}
  .midclose{padding:8px 0}
  .btn.big{padding:7px 14px;width:auto}}
.panel{background:var(--panel2);
  border-radius:0px;overflow:hidden;
  box-shadow:0 8px 30px rgba(0,0,0,.35)}
.sect{display:flex;align-items:center;gap:10px;padding:9px 14px;
  background:var(--panel3)}
.sect h4{font-size:10px;letter-spacing:2px;color:var(--dim);
  text-transform:uppercase;font-weight:600}
.sect h4::before{content:"◆ ";color:var(--blue);font-size:8px}
.sect .right{margin-left:auto;display:flex;gap:6px;align-items:center}
.body{padding:13px}
.acc-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;
  padding:12px 16px;
  background:linear-gradient(90deg,var(--blue3),var(--panel3) 70%)}
.acc-head .name{font-size:13px;font-weight:700;letter-spacing:2px;color:#fff}
.acc-head .sub{color:var(--dim);font-size:11px}
.dot{display:inline-block;width:8px;height:8px;border-radius:0px;
  background:var(--blue);box-shadow:0 0 8px var(--blue)}
.dot.warn{background:var(--yellow);box-shadow:0 0 8px var(--yellow)}
.dot.off{background:var(--red);box-shadow:0 0 8px var(--red)}

/* chips */
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{background:var(--panel3);
  padding:3px 10px;font-size:10.5px;color:var(--dim);letter-spacing:.5px;
  border-radius:0px}
.chip b{color:var(--blue);font-weight:600;margin-left:5px;
  font-family:ui-monospace,Consolas,monospace}

/* kv stat blocks */
.kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(126px,1fr));gap:10px}
.kv>div{background:var(--panel3);
  border-radius:0px;padding:10px 12px}
.k{font-size:9px;letter-spacing:1.7px;color:var(--dim);text-transform:uppercase}
.v{font-size:18px;font-weight:600;margin-top:4px;
  font-family:ui-monospace,Consolas,monospace;color:#fff}
.v.sm{font-size:15px}

/* perf stats + bars */
.statgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:10px}
.statgrid>div{background:var(--panel3);
  border-radius:0px;padding:10px 12px}
.bar{height:5px;background:var(--line);margin-top:7px;position:relative;
  border-radius:0px;overflow:hidden}
.bar>i{position:absolute;left:0;top:0;bottom:0;border-radius:0px;
  background:linear-gradient(90deg,var(--blue),var(--blue));
  box-shadow:0 0 8px rgba(77,166,255,.5)}
.pairrow{display:grid;grid-template-columns:92px 1fr 48px;gap:10px;
  align-items:center;padding:4px 0;font-size:12px}
.pairrow .bar{margin-top:0}

/* donut / ring gauge */
.ringwrap{display:flex;align-items:center;gap:14px}
.ring{position:relative;width:74px;height:74px;flex:none}
.ring svg{transform:rotate(-90deg)}
.ring .pct{position:absolute;inset:0;display:flex;align-items:center;
  justify-content:center;font-family:ui-monospace,Consolas,monospace;
  font-size:14px;font-weight:600;color:#fff}

/* buttons + inputs */
.btn{background:var(--panel3);border:0;color:var(--txt);
  padding:7px 14px;font-size:11px;letter-spacing:1.2px;cursor:pointer;
  text-transform:uppercase;font-weight:600;border-radius:0px;transition:all .12s}
.btn:hover{background:var(--blue3);color:#fff;box-shadow:var(--glow)}
.btn:active{transform:translateY(1px)}
.btn.blue{background:var(--blue3);color:var(--blue)}
.btn.danger{color:#ffb4b4}
.btn.mini{padding:3px 10px;font-size:10px;border-radius:7px}
/* Orange STOP: it sits in a busy account header, so it is a solid orange
   button (not another grey one) carrying a pulsing green marker */
.btn.stop{display:inline-flex;align-items:center;gap:6px;
  background:linear-gradient(160deg,#f59e0b,#b45309);color:#1a0f00;
  box-shadow:0 0 14px rgba(245,158,11,.28)}
.btn.stop::before{content:"";flex:0 0 auto;width:7px;height:7px;
  border-radius:50%;background:#0b3b1e;
  box-shadow:0 0 7px rgba(11,59,30,.9);animation:pulse 2.4s infinite}
.btn.stop:hover{background:linear-gradient(160deg,#fbbf24,#c2610c);color:#1a0f00;
  box-shadow:0 0 20px rgba(251,191,36,.45)}
.btn.stop:hover::before{background:#0f5c2f}
/* Green TP: the take-profit twin of the orange STOP, same solid header
   treatment so the two level buttons read as a pair at a glance */
.btn.tp{display:inline-flex;align-items:center;gap:6px;
  background:linear-gradient(160deg,#34d399,#047857);color:#04160d;
  box-shadow:0 0 14px rgba(52,211,153,.28)}
.btn.tp::before{content:"";flex:0 0 auto;width:7px;height:7px;
  border-radius:50%;background:#0b3b1e;
  box-shadow:0 0 7px rgba(11,59,30,.9);animation:pulse 2.4s infinite}
.btn.tp:hover{background:linear-gradient(160deg,#6ee7b7,#059669);color:#04160d;
  box-shadow:0 0 20px rgba(110,231,183,.45)}
.btn.tp:hover::before{background:#0f5c2f}
.tradebtns{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.tbtn{padding:13px 0;font-size:16px;font-weight:700;letter-spacing:2.5px;color:#fff;
  cursor:pointer;border:0;border-radius:0px;transition:all .15s}
.tbtn:hover{filter:brightness(1.15);box-shadow:var(--glow-strong)}
.tbtn:active{transform:translateY(1px)}
.tbuy{background:linear-gradient(160deg,var(--blue2),var(--blue3));
  box-shadow:0 0 22px rgba(77,166,255,.22)}
.tsell{background:linear-gradient(160deg,var(--red2),var(--red3));
  box-shadow:0 0 22px rgba(255,92,92,.15)}
/* MT5-style execution buttons: side label + live price (SELL=bid, BUY=ask) */
.tbtn .lbl{display:block;font-size:11px;letter-spacing:2.5px;opacity:.92}
.tbtn .px{display:block;margin-top:3px;font-size:15px;font-weight:600;
  letter-spacing:.5px;font-family:ui-monospace,Consolas,monospace}
.tbtn.off,.tbtn.off:hover{background:#222b39;
  color:var(--dim);box-shadow:none;cursor:not-allowed;filter:none}
.tbtn.off:active{transform:none}
.lotrow{display:flex;gap:2px;align-items:stretch;border-radius:0px;
  overflow:hidden;min-width:0}
.lotrow button{width:38px;flex:none;background:var(--panel3);border:0;
  color:#fff;font-size:16px;cursor:pointer}
.lotrow button:hover{background:var(--blue3);color:var(--blue)}
/* min-width:0 matters: a number input's automatic minimum size is its
   default ~226 px, so on a phone column (111 px) it refused to shrink and
   spilled ~100 px past the screen edge. */
.lotrow input{flex:1 1 0;min-width:0;width:100%;background:var(--panel);
  border:0;color:#fff;text-align:center;padding:8px 0;font-size:15px;
  font-family:ui-monospace,Consolas,monospace;outline:none}
input[type=number]::-webkit-outer-spin-button,
input[type=number]::-webkit-inner-spin-button{-webkit-appearance:none;margin:0}
.lotrow input:focus{background:var(--panel3)}
.chiprow{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.lchip{background:var(--panel3);color:var(--dim);
  padding:3px 11px;font-size:11px;cursor:pointer;border-radius:0px;
  font-family:ui-monospace,Consolas,monospace}
.lchip:hover,.lchip.on{background:var(--blue3);color:var(--blue);
  box-shadow:var(--glow)}
select,input[type=text],input[type=password],input[type=number]{
  background:var(--panel);
  border:0;color:#fff;padding:7px 9px;font-size:12px;
  outline:none;width:100%;border-radius:0px}
select:focus,input[type=text]:focus,input[type=password]:focus{
  background:var(--panel3);box-shadow:var(--glow)}
.frow{display:grid;grid-template-columns:repeat(auto-fit,minmax(88px,1fr));gap:9px}
.fgroup label{display:block;font-size:9px;letter-spacing:1.5px;
  color:var(--dim);text-transform:uppercase;margin-bottom:4px}
.fgroup{min-width:0}
.feedback{font-size:12px;min-height:18px;margin-top:8px;color:var(--dim)}
.feedback.ok{color:var(--blue)}.feedback.err{color:var(--red)}

/* modal (future-trade setup) */
.modal-bg{position:fixed;inset:0;background:rgba(2,4,8,.72);
  z-index:100;display:none;
  align-items:center;justify-content:center}
.modal-bg.open{display:flex}
.modal{background:var(--panel3);
  border-radius:0px;
  width:min(600px,93vw);max-height:90vh;overflow-y:auto;padding:22px;
  box-shadow:var(--glow-strong),0 30px 80px rgba(0,0,0,.65)}
.modal h3{font-size:13px;letter-spacing:2.5px;margin-bottom:16px;
  text-transform:uppercase;color:#fff}
.modal h3::before{content:"◆ ";color:var(--blue)}
.modal .closex{position:absolute;top:14px;right:16px;background:none;
  border:none;color:var(--dim);font-size:18px;cursor:pointer}
.modal .closex:hover{color:var(--red)}
.modal-head{display:flex;align-items:center}
.modal-head h3{flex:1}

/* tables */
table{width:100%;border-collapse:collapse;font-size:12px}
th{color:var(--dim);font-size:9.5px;letter-spacing:1.5px;text-transform:uppercase;
  text-align:left;padding:7px 12px;background:var(--panel3);white-space:nowrap}
td{padding:6px 12px;white-space:nowrap}
tr:nth-child(even) td{background:var(--panel)}
tr:hover td{background:var(--panel3)}
td.num,th.num{text-align:right;font-family:ui-monospace,Consolas,monospace}
.tblwrap{overflow-x:auto}
.side{display:inline-block;padding:1px 9px;font-size:10px;font-weight:700;
  letter-spacing:1px;color:#fff;border-radius:0px}
.side.BUY{background:var(--blue2);box-shadow:0 0 10px rgba(77,166,255,.35)}
.side.SELL{background:var(--red2);box-shadow:0 0 10px rgba(255,92,92,.3)}
.side.BOTH{background:linear-gradient(90deg,var(--blue2),var(--red2));
  box-shadow:0 0 10px rgba(150,120,255,.3)}
.xbtn{background:var(--panel3);border:0;color:var(--dim);
  cursor:pointer;padding:1px 9px;font-size:10.5px;border-radius:0px}
.xbtn:hover{background:var(--red3);color:var(--red)}

/* toast */
.toast{position:fixed;top:66px;right:20px;z-index:200;background:var(--panel3);
  border:0;color:var(--txt);padding:10px 16px;font-size:12px;
  max-width:420px;opacity:0;pointer-events:none;transition:opacity .15s;
  border-radius:0px;box-shadow:0 10px 40px rgba(0,0,0,.5)}
.toast.show{opacity:1}
.toast.ok{background:var(--blue3);box-shadow:var(--glow-strong)}
.toast.err{background:var(--red3)}

/* chart */
.chartbox{height:190px;border-radius:0px;
  background:var(--bg2);overflow:hidden}
.chartbox svg{display:block;width:100%;height:100%}
.legend{display:flex;gap:16px;font-size:10.5px;color:var(--dim);
  letter-spacing:1px;padding:7px 2px 0;flex-wrap:wrap}
.legend i{display:inline-block;width:14px;height:3px;border-radius:2px;
  vertical-align:middle;margin-right:5px}

/* rotating dial time picker (H/M/S circles) */
.dials{display:flex;gap:16px;flex-wrap:wrap}
.dial{position:relative;width:84px;text-align:center;cursor:grab;
  user-select:none;-webkit-user-select:none;touch-action:none}
.dial:active{cursor:grabbing}
.dial svg{width:84px;height:84px;display:block;overflow:visible}
.dial .dial-val{position:absolute;top:30px;left:0;right:0;
  font-family:ui-monospace,Consolas,monospace;font-size:18px;font-weight:700;color:#fff;
  pointer-events:none;text-shadow:0 0 12px rgba(77,166,255,.55)}
.dial .dial-lbl{margin-top:3px;font-size:9px;letter-spacing:1.6px;color:var(--dim);
  text-transform:uppercase}
.dial .tick{stroke:var(--line3);stroke-width:1.5}
.dial .tick.maj{stroke:var(--dim2);stroke-width:2}
.dial .track{fill:none;stroke:var(--line);stroke-width:3.5}
.dial .prog{fill:none;stroke:var(--blue);stroke-width:3.5;stroke-linecap:round;
  filter:drop-shadow(0 0 4px rgba(77,166,255,.55))}
.dial .arm{stroke:var(--blue2);stroke-width:1.5;opacity:.7}
.dial .knob{fill:#fff;stroke:var(--blue);stroke-width:2;
  filter:drop-shadow(0 0 6px rgba(77,166,255,.85))}
.secthint{font-size:9px;letter-spacing:2px;color:var(--dim);margin:14px 0 6px;
  text-transform:uppercase}
.secthint b{color:var(--blue)}
.cnt{margin-top:8px;font-size:11px;color:var(--blue2);font-variant-numeric:tabular-nums}
.chip.filter{cursor:pointer;user-select:none;opacity:.55}
.chip.filter.on{opacity:1;background:var(--blue3);color:var(--blue);box-shadow:var(--glow)}
.chip.filter b{color:inherit}
.dials .btn.mini{margin:26px 0 0 6px;font-weight:700;min-width:44px;
  background:var(--blue3);color:var(--blue)}
/* ---------- symbol search (manual / order / schedule pickers) ---------- */
.symsearch{margin-bottom:6px;position:relative}
.symsearch input{background:var(--panel);
  color:#fff;padding:6px 9px;font-size:12px;outline:none;width:100%;
  border:0;border-radius:0px}
.symsearch input:focus{background:var(--panel3);box-shadow:var(--glow)}
.symsearch input::placeholder{color:var(--dim2)}
/* ---------- StopExe straddle panel ---------- */
.stex-live{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.stex-spr{background:var(--panel);color:#fff;
  padding:7px 9px;font-size:12px;outline:none;width:100%;border-radius:0px;
  font-family:ui-monospace,Consolas,monospace}
.stex-spr:focus{background:var(--panel3);box-shadow:var(--glow)}
.stex-bracket{display:flex;gap:10px;flex-wrap:wrap;margin:8px 0}
.stex-bracket>div{flex:1;min-width:140px;background:var(--panel3);
  border-radius:0px;padding:8px 12px}
.stex-bracket .k{font-size:9px;letter-spacing:1.7px;color:var(--dim);
  text-transform:uppercase}
.stex-bracket .v{font-size:16px;font-weight:600;margin-top:3px;
  font-family:ui-monospace,Consolas,monospace;color:#fff}
.stex-bracket .v.buy{color:var(--blue)}
.stex-bracket .v.sell{color:var(--red)}
.symlist{max-height:168px;overflow-y:auto;
  background:var(--panel);margin-top:6px;display:none}
.symlist.open{display:block}
.symlist .opt{display:flex;gap:8px;align-items:center;padding:6px 10px;
  font-size:12px;cursor:pointer;color:var(--txt)}
.symlist .opt:hover{background:var(--panel3);color:#fff}
.symlist .opt.on{background:var(--blue3);color:var(--blue)}
.symlist .opt .mono{font-family:ui-monospace,Consolas,monospace}
.symlist .opt .pr{margin-left:auto;color:var(--dim);font-size:11px;
  font-family:ui-monospace,Consolas,monospace}
.tbtn.stex{background:linear-gradient(160deg,#7c3aed,#3b0764);
  box-shadow:0 0 22px rgba(167,139,250,.22);
  grid-column:span 2}
.tbtn.stex:hover{filter:brightness(1.15);box-shadow:var(--glow-strong)}
/* ---------- STOP · per-account stop-loss section ---------- */
.stopgrp{background:var(--panel2);padding:10px 12px;margin-top:8px}
.stopgrp-head{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.stopgrp-head .sym{font-size:13px;font-weight:700;letter-spacing:1px;color:#fff;
  font-family:ui-monospace,Consolas,monospace}
.stopgrp-head .spacer{flex:1}
.stopgrp .mono{font-family:ui-monospace,Consolas,monospace;font-size:11px}
.stopbody{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:8px}
.stopmode{display:flex;gap:2px;flex-wrap:wrap}
.stopmode .lchip{padding:5px 10px}
.stopinput{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.stopinput input{background:var(--panel);border:0;color:#fff;padding:7px 9px;
  font-size:13px;width:104px;outline:none;
  font-family:ui-monospace,Consolas,monospace}
.stopinput input:focus{background:var(--panel3);box-shadow:var(--glow)}
.stopinput .u{font-size:9px;letter-spacing:1.5px;color:var(--dim)}
.stopnow{font-size:11.5px;line-height:1.8;margin-top:7px;color:var(--txt)}
.stopnow .mono{font-family:ui-monospace,Consolas,monospace}
.stopempty{padding:12px;background:var(--panel2);color:var(--dim);font-size:12px}
/* ---------- news panel (week of events, one release at a time) ---------- */
.news-bg{position:fixed;inset:0;z-index:120;display:flex;align-items:center;
  justify-content:center;padding:18px;background:rgba(2,4,8,.84);
  opacity:0;visibility:hidden;pointer-events:none;
  transition:opacity .18s ease,visibility 0s linear .18s}
.news-bg.open{opacity:1;visibility:visible;pointer-events:auto;
  transition-delay:0s}
.news-panel{width:min(1020px,96vw);max-height:94vh;overflow-y:auto;
  background:var(--panel3);
  border-radius:0px;
  scrollbar-gutter:stable;
  transform:translateY(10px) scale(.992);opacity:0;
  transition:transform .2s cubic-bezier(.2,.8,.2,1),opacity .2s ease;
  box-shadow:var(--glow-strong),0 34px 90px rgba(0,0,0,.7)}
.news-bg.open .news-panel{transform:none;opacity:1}
@media(prefers-reduced-motion:reduce){
  .news-bg,.news-panel{transition:none}
  .news-panel{transform:none;opacity:1}
}
.news-head{display:flex;align-items:center;gap:10px;padding:12px 16px;
  background:linear-gradient(90deg,rgba(255,196,77,.16),var(--panel2) 70%)}
.news-head .title{font-size:13px;font-weight:700;letter-spacing:2.6px;
  color:#fff}
.news-head .title::before{content:"◆ ";color:#ffc44d;font-size:9px}
.news-head .sub{font-size:10px;letter-spacing:1px;color:var(--dim)}
.news-x{background:none;border:none;color:var(--dim);font-size:18px;
  cursor:pointer;padding:0 4px}
.news-x:hover{color:var(--red)}
.news-closer{display:inline-flex;align-items:center;gap:9px;padding:6px 12px;
  border:0;background:var(--panel3);color:var(--dim);
  font-size:10px;font-weight:700;letter-spacing:1.5px;cursor:pointer;
  border-radius:0px;transition:all .12s}
.news-closer .knob{position:relative;width:30px;height:13px;
  background:var(--line3)}
.news-closer .knob::after{content:"";position:absolute;top:1px;left:1px;
  width:11px;height:9px;background:var(--dim2);transition:left .12s ease}
.news-closer:hover{background:var(--panel2);color:#ffd479}
.news-closer.on{color:#ffd479;box-shadow:var(--glow)}
.news-closer.on .knob{background:#8a6d1f}
.news-closer.on .knob::after{left:16px;background:#ffc44d;
  box-shadow:0 0 8px rgba(255,196,77,.9)}
.news-bar{display:flex;flex-wrap:wrap;align-items:center;gap:6px;
  padding:10px 16px;background:var(--panel2)}
.news-bar .spacer{flex:1}
.news-slide{display:grid;grid-template-columns:44px minmax(0,1fr) 44px;
  gap:10px;padding:14px 16px;align-items:stretch}
.news-nav{background:var(--panel3);color:var(--blue);
  font-size:20px;font-weight:700;line-height:1;cursor:pointer;
  border-radius:0px;transition:all .12s}
.news-nav:hover{background:var(--blue3);
  box-shadow:var(--glow);color:#fff}
.news-nav:active{transform:scale(.96)}
.news-card{display:grid;grid-template-columns:158px minmax(0,1fr);gap:14px;
  background:var(--panel2);padding:12px}
@media(max-width:680px){.news-card{grid-template-columns:1fr}
  .news-slide{grid-template-columns:36px minmax(0,1fr) 36px}}
.news-map{position:relative;height:152px;background:#050a12;
  display:flex;align-items:center;
  justify-content:center;overflow:hidden}
.news-map svg{display:block;width:100%;height:100%}
.news-map .ccy{position:absolute;top:6px;left:8px;font-size:9.5px;
  letter-spacing:2px;color:#ffc44d;font-weight:700}
.news-map .none{font-size:10px;color:var(--dim);padding:8px;text-align:center}
.news-when{font-family:ui-monospace,Consolas,monospace;font-size:26px;
  font-weight:700;color:#fff;letter-spacing:.5px;line-height:1.1}
.news-when .tz{font-size:11px;color:var(--dim);letter-spacing:1.5px;
  margin-left:8px;font-family:inherit;font-weight:400}
.news-metarow{display:flex;flex-wrap:wrap;gap:6px;align-items:center;
  margin:7px 0}
.news-impact{padding:2px 9px;font-size:9.5px;font-weight:700;
  letter-spacing:1.4px;text-transform:uppercase}
.news-impact.High{background:#7f1d1d;color:#ffd0d0;
  box-shadow:0 0 10px rgba(255,92,92,.25)}
.news-impact.Medium{background:#7c4a03;color:#ffe1b0}
.news-impact.Low,.news-impact.Holiday{background:#334155;color:#cbd5e1}
.news-name{font-size:14px;color:#fff;line-height:1.35}
.news-line{font-size:11px;color:var(--dim);margin-top:5px}
.news-line b{color:var(--txt);font-family:ui-monospace,Consolas,monospace;
  font-weight:600}
.news-cd{margin-top:8px;font-size:11px;letter-spacing:1px;color:var(--blue2)}
.news-cd b{color:#ffd479;font-family:ui-monospace,Consolas,monospace}
.news-controls{display:grid;gap:10px;padding:0 16px 10px;
  grid-template-columns:repeat(auto-fit,minmax(148px,1fr))}
.news-controls .fgroup.wide{grid-column:1/-1}
.news-controls .seg{display:flex;gap:5px}
.news-controls .seg .btn{flex:1;padding:6px 0}
.news-controls select,.news-controls input{width:100%;background:var(--panel);
  border:0;color:#fff;padding:6px 8px;font-size:12px;
  outline:none;border-radius:0px;font-family:ui-monospace,Consolas,monospace}
.news-size{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
@media(max-width:760px){.news-size{grid-template-columns:1fr}}
.news-sizeopt{text-align:left;background:var(--panel);color:var(--txt);
  border:1px solid var(--line2);padding:10px 12px;cursor:pointer;
  font:inherit;transition:background .15s,border-color .15s,
  box-shadow .15s,transform .08s;user-select:none}
.news-sizeopt:hover{background:var(--panel2);border-color:var(--blue2)}
.news-sizeopt:active{transform:scale(.995)}
.news-sizeopt .so-top{display:flex;align-items:center;gap:8px;
  font-size:10px;font-weight:700;letter-spacing:1.6px;color:var(--dim)}
.news-sizeopt .so-dot{width:10px;height:10px;flex:none;border-radius:50%;
  border:1px solid var(--line3);transition:background .12s,border-color .12s,
  box-shadow .12s}
.news-sizeopt .so-body{display:block;margin-top:8px}
.news-sizeopt .so-val{display:block;font-size:13px;font-weight:700;
  color:#fff;line-height:1.35}
.news-sizeopt .so-sub{display:block;margin-top:4px;font-size:10px;
  color:var(--dim);line-height:1.35}
.news-sizeopt.on{border-color:var(--blue);
  box-shadow:inset 0 0 0 1px var(--blue),var(--glow)}
.news-sizeopt.on .so-top{color:#fff}
.news-sizeopt.on .so-dot{background:var(--blue);border-color:var(--blue);
  box-shadow:0 0 9px var(--blue)}
.news-sizeopt.full{border-color:rgba(255,92,92,.45);
  background:linear-gradient(160deg,rgba(127,29,29,.35),var(--panel))}
.news-sizeopt.full .so-top{color:#ffb4b4}
.news-sizeopt.full .so-dot{border-color:var(--red)}
.news-sizeopt.full .so-val{color:#ffb4b4}
.news-sizeopt.full.on{border-color:var(--red);
  box-shadow:inset 0 0 0 1px var(--red),0 0 24px rgba(255,92,92,.24)}
.news-sizeopt.full.on .so-top{color:#fff}
.news-sizeopt.full.on .so-dot{background:var(--red);border-color:var(--red);
  box-shadow:0 0 10px var(--red)}
.news-sizeopt .so-input{margin-top:1px;background:var(--panel2);
  border:1px solid var(--line2);padding:7px 9px;font-size:15px;font-weight:700;
  color:#fff}
.news-sizeopt .so-input:focus{border-color:var(--blue);box-shadow:var(--glow)}
.news-sizeopt.stop{border-color:rgba(255,196,77,.45);
  background:linear-gradient(160deg,rgba(120,83,10,.3),var(--panel))}
.news-sizeopt.stop .so-top{color:#ffd479}
.news-sizeopt.stop .so-dot{border-color:#ffc44d}
.news-sizeopt.stop.on{border-color:#ffc44d;
  box-shadow:inset 0 0 0 1px #ffc44d,0 0 24px rgba(255,196,77,.22)}
.news-sizeopt.stop.on .so-top{color:#fff}
.news-sizeopt.stop.on .so-dot{background:#ffc44d;border-color:#ffc44d;
  box-shadow:0 0 10px #ffc44d}
.news-sizeopt .so-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));
  gap:5px;margin-top:2px}
.news-sizeopt .so-grid label{display:block;font-size:8px;letter-spacing:1.1px;
  color:var(--dim);margin-bottom:2px}
.news-sizeopt .so-grid .so-input{margin-top:0;width:100%;padding:6px 5px;
  font-size:13px}
/* five fields (pairs, lot, gap, tp, set-at): the arming offset gets its
   own full row instead of a lone half-width cell */
.news-sizeopt .so-grid>span:last-child{grid-column:1/-1}
@media(max-width:420px){.news-sizeopt .so-grid{grid-template-columns:1fr}}
.news-quote{display:flex;gap:8px;flex-wrap:wrap;align-items:center;
  padding:0 16px 10px}
.news-plans{padding:0 16px 10px;font-size:11px;color:var(--dim)}
.news-plans .prow{display:flex;gap:8px;align-items:center;flex-wrap:wrap;
  background:var(--panel3);padding:5px 8px}
.news-plans .prow .st{font-size:9.5px;letter-spacing:1.2px;
  padding:1px 7px;background:var(--panel3);color:var(--blue2);
  text-transform:uppercase}
.news-plans .prow .st.bad{color:#ffb4b4}
.news-foot{display:grid;grid-template-columns:1fr 1fr;gap:10px;
  padding:0 16px 16px}
.tbtn.news-trade{background:linear-gradient(160deg,#15803d,#064e2b);
  box-shadow:0 0 22px rgba(52,211,153,.22)}
.tbtn.news-trade.fm{background:linear-gradient(160deg,#ef4444,#7f1d1d);
  color:#fff;box-shadow:0 0 24px rgba(255,92,92,.38)}
.tbtn.news-decline{background:linear-gradient(160deg,#7f1d1d,#3f0d0d);
  box-shadow:0 0 22px rgba(248,113,113,.18)}
/* ---------- factory (top-level page below Scheduled Trades) ---------- */
.factory-grid{display:grid;grid-template-columns:minmax(0,1fr) 318px;
  gap:14px;align-items:start}
.factory-grid>section{min-width:0}
@media(max-width:1180px){.factory-grid{grid-template-columns:1fr}}
.clockbox{position:relative;height:206px;background:#000;
  overflow:hidden}
.clockbox canvas{display:block;width:100%;height:100%}
.globebox{position:relative;height:min(62vh,620px);min-height:360px;
  background:#000;overflow:hidden;touch-action:none}
.globebox canvas{display:block;width:100%;height:100%;cursor:grab}
.globebox.dragging canvas{cursor:grabbing}
.fhover{position:absolute;top:10px;left:50%;transform:translateX(-50%);
  max-width:92%;padding:5px 12px;background:rgba(9,22,48,.96);
  color:#9ec5ff;font-size:11px;
  letter-spacing:.6px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;pointer-events:none;z-index:2}
.fhover.hit{background:var(--blue3)}
.fcoord{position:absolute;bottom:8px;left:12px;color:#9ec5ff;
  font-family:ui-monospace,Consolas,monospace;font-size:10px;
  pointer-events:none;z-index:2}
.fhud{position:absolute;right:10px;top:10px;text-align:right;
  color:var(--dim);font-family:ui-monospace,Consolas,monospace;
  font-size:10px;line-height:1.55;pointer-events:none;z-index:2}
.fhud b{color:var(--blue);font-weight:600}
.fnext{font-family:ui-monospace,Consolas,monospace;font-size:30px;
  font-weight:700;color:#fff;letter-spacing:1px;margin:2px 0 4px;
  text-shadow:0 0 18px rgba(77,166,255,.35)}
.fnext.live{color:#ffb4b4;text-shadow:0 0 18px rgba(255,92,92,.45)}
.falert{font-size:11px;line-height:1.75;color:#ffb3b3;
  font-family:ui-monospace,Consolas,monospace}
.falert .mut{color:var(--dim)}
.fctrl{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.fctrl .btn{padding:5px 10px;font-size:10px}
.fctrl .btn.on{background:var(--blue3);color:var(--blue);
  box-shadow:var(--glow)}
.fhoverpanel{font-size:12px;color:#9ec5ff;line-height:1.6}
.fhoverpanel .iso{color:var(--dim);font-size:10px;letter-spacing:1px}
.flog td{font-size:11.5px}
.frow-live td{background:rgba(61,0,0,.35)}
.frow-live td:first-child{color:#fff;font-weight:700}
.fsrc{font-size:10px;color:var(--dim);letter-spacing:.5px}
.fpulse{display:inline-block;width:7px;height:7px;background:var(--blue);
  box-shadow:0 0 8px var(--blue);margin-right:6px;vertical-align:middle;
  animation:pulse 2.4s infinite}
/* ---------- charts (TradingView-style, local canvas) ---------- */
.chart-panel{padding:0;overflow:hidden}
.chart-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;
  padding:8px 12px;background:var(--panel2)}
.chart-sym input{background:var(--panel);border:0;color:#fff;padding:6px 10px;
  font-size:12px;width:190px;outline:none;
  font-family:ui-monospace,Consolas,monospace;text-transform:uppercase}
.chart-sym input:focus{background:var(--panel3);box-shadow:var(--glow)}
.chart-tfs{display:flex;gap:1px;flex-wrap:wrap}
.chart-tfs button{background:none;border:0;color:var(--dim);font-size:11px;
  font-weight:700;letter-spacing:.6px;padding:5px 8px;cursor:pointer;
  font-family:ui-monospace,Consolas,monospace}
.chart-tfs button:hover{color:#fff;background:var(--panel3)}
.chart-tfs button.on{color:#e8f0ff;background:var(--blue3)}
.chart-wrap{position:relative;height:calc(100vh - 196px);min-height:360px;
  background:#131722;touch-action:none;cursor:crosshair}
.chart-wrap canvas{display:block;width:100%;height:100%}
.chart-legend{position:absolute;top:8px;left:12px;pointer-events:none;
  font:11px/1.65 ui-monospace,Consolas,monospace;color:#b2b5be;
  white-space:pre;text-shadow:0 1px 2px rgba(0,0,0,.6)}
.chart-empty{position:absolute;inset:0;display:none;align-items:center;
  justify-content:center;color:#787b86;font-size:12px;letter-spacing:1.6px}
.chart-wrap.empty .chart-empty{display:flex}
.chart-foot{display:flex;flex-wrap:wrap;gap:10px;align-items:center;
  padding:7px 12px;background:var(--panel2);font-size:10px}
.chart-foot .spacer{flex:1}
.chart-ico{background:var(--panel);border:0;color:var(--dim);cursor:pointer;
  font-size:13px;line-height:1;padding:5px 7px;border-radius:3px}
.chart-ico:hover{color:#fff;background:var(--panel3)}
.chart-tools{display:flex;flex-wrap:wrap;gap:3px;align-items:center;
  padding:5px 12px;background:var(--panel);border-top:1px solid #1a2230;
  font:10px/1.2 ui-monospace,Consolas,monospace}
.chart-tools .ct-lab{color:var(--dim);letter-spacing:1.4px;font-size:8.5px;
  margin:0 2px 0 5px}
.chart-tools .ct-sep{width:1px;height:15px;background:#223047;margin:0 4px}
.ctool{background:var(--panel2);border:0;color:var(--dim);cursor:pointer;
  font:700 9.5px/1 ui-monospace,Consolas,monospace;letter-spacing:.4px;
  padding:5px 6px;border-radius:3px}
.ctool:hover{color:#fff;background:var(--panel3)}
.ctool.on{color:#e8f0ff;background:var(--blue3);box-shadow:var(--glow)}
.chart-wrap{height:calc(100vh - 236px)}
.chart-legend{top:8px;left:356px;right:82px;overflow:hidden}
.chart-trade{position:absolute;z-index:6;top:8px;left:12px;width:334px;
  background:rgba(19,23,34,.97);border:1px solid #2a2e39;
  box-shadow:0 10px 30px rgba(0,0,0,.5);border-radius:4px;
  font:10px/1.4 ui-monospace,Consolas,monospace;color:#d1d4dc}
.chart-trade.min .ct-body{display:none}
.ct-head{display:flex;align-items:center;gap:5px;padding:5px 7px;
  background:#1e222d;border-bottom:1px solid #2a2e39}
.ct-title{font-weight:700;letter-spacing:1.4px;color:#fff;font-size:8.5px}
.ct-accs{display:flex;gap:2px}
.ct-accs button{background:#2a2e39;border:0;color:var(--dim);cursor:pointer;
  font:700 8.5px/1 ui-monospace,Consolas,monospace;padding:4px 6px;
  border-radius:2px}
.ct-accs button.on{background:var(--blue3);color:#e8f0ff}
.ct-sym{font-weight:700;color:#fff;font-size:10px;letter-spacing:.4px}
.ct-quote{color:#b2b5be;font-size:9px;margin-left:auto;white-space:nowrap}
.ct-min{background:none;border:0;color:var(--dim);cursor:pointer;
  font-size:13px;line-height:1;padding:0 2px}
.ct-min:hover{color:#fff}
.ct-body{padding:5px 7px 7px}
.ct-row{display:flex;align-items:center;gap:3px;margin-top:4px}
.ct-k{width:24px;color:var(--dim);font-size:8.5px;letter-spacing:1px}
.ct-step{background:#2a2e39;border:0;color:#d1d4dc;cursor:pointer;
  font:700 11px/1 ui-monospace,Consolas,monospace;padding:4px 5px;
  border-radius:2px}
.ct-step:hover{background:#363a45;color:#fff}
.ct-row input{width:56px;background:#131722;border:1px solid #2a2e39;
  color:#fff;padding:3px 5px;font:10px/1.2 ui-monospace,Consolas,monospace;
  outline:none;border-radius:2px}
.ct-row input:focus{border-color:var(--blue)}
.ct-chips{display:flex;gap:2px;margin-left:2px;flex-wrap:wrap}
.ct-chips button{background:#1e222d;border:1px solid #2a2e39;color:var(--dim);
  cursor:pointer;font:700 8px/1 ui-monospace,Consolas,monospace;
  padding:4px 4px;border-radius:2px}
.ct-chips button.on{border-color:var(--blue);color:#e8f0ff;
  background:var(--blue3)}
.ct-btns{display:grid;grid-template-columns:1fr 1fr;gap:4px;margin-top:5px}
.ct-btn{border:0;color:#fff;cursor:pointer;padding:6px 4px;
  font:700 10px/1.2 ui-monospace,Consolas,monospace;
  display:flex;justify-content:center;align-items:center;gap:6px;
  border-radius:2px}
.ct-btn.sell{background:linear-gradient(160deg,#b91c1c,#7f1d1d)}
.ct-btn.buy{background:linear-gradient(160deg,#1d4ed8,#1e3a8a)}
.ct-btn.close{background:linear-gradient(160deg,#b45309,#78350f)}
.ct-btn.wide{grid-column:1/-1}
.ct-btn:hover{filter:brightness(1.18)}
.ct-btn.off{opacity:.4;cursor:not-allowed;filter:none}
.ct-btn b{font-weight:700;font-size:9px;color:#dbeafe}
.ct-fb{margin-top:4px;font-size:8.5px;color:var(--dim);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.ct-fb.ok{color:#22c55e}
.ct-fb.err{color:#ff8a8a}
.chart-panel:fullscreen{display:flex;flex-direction:column;height:100vh;
  background:var(--bg)}
.chart-panel:fullscreen .chart-wrap{flex:1;height:auto}
@media(max-width:900px){
  .chart-legend{left:12px;top:auto;bottom:30px;right:80px}
  .chart-trade{width:300px}
  .chart-wrap{height:calc(100vh - 250px)}
}

/* ---------- phone shell: top-left hamburger + section drawer ----------
   The sidebar is 216 px of a 390 px phone screen.  Below 900 px it is
   replaced by a tap-to-open drawer (markup injected by COMMON_JS), so the
   content gets the full width and the pages stop being squeezed. */
.navbtn{display:none;flex-direction:column;align-items:center;justify-content:center;
  gap:4px;width:40px;height:40px;flex:none;padding:0;border:0;cursor:pointer;
  background:var(--panel3);border-radius:9px;touch-action:manipulation}
.navbtn span{display:block;width:18px;height:2px;background:var(--blue);
  box-shadow:0 0 6px rgba(77,166,255,.55)}
.navbtn:active{transform:scale(.93)}
.navscrim{position:fixed;inset:0;z-index:130;background:rgba(2,4,8,.66);
  opacity:0;visibility:hidden;
  transition:opacity .16s ease,visibility 0s linear .16s}
.navdrawer{position:fixed;top:0;left:0;bottom:0;z-index:131;
  width:min(78vw,300px);display:flex;flex-direction:column;
  background:var(--panel);overflow-y:auto;overscroll-behavior:contain;
  transform:translateX(-100%);transition:transform .18s ease;
  box-shadow:0 0 40px rgba(0,0,0,.7)}
body.nav-open .navscrim{opacity:1;visibility:visible;transition-delay:0s}
body.nav-open .navdrawer{transform:none}
body.nav-open{overflow:hidden}
.navd-head{display:flex;align-items:center;gap:8px;padding:12px 14px;
  background:var(--panel3);position:sticky;top:0;z-index:1}
.navd-head b{font-size:10px;letter-spacing:2px;color:var(--dim)}
.navd-x{margin-left:auto;background:none;border:0;color:var(--dim);
  font-size:18px;line-height:1;padding:2px 6px;cursor:pointer}
.navd-x:hover{color:#fff}
.navdrawer .sb-item{margin:0;padding:12px 14px}
.navd-sect{padding:12px 14px 5px;font-size:9px;letter-spacing:2px;
  color:var(--dim2);text-transform:uppercase}
.navd-sec{display:block;width:100%;text-align:left;background:none;border:0;
  border-bottom:1px solid rgba(255,255,255,.045);color:var(--txt);
  font:12.5px/1.3 inherit;padding:12px 14px;cursor:pointer;
  -webkit-tap-highlight-color:transparent}
.navd-sec .ic{color:var(--blue);margin-right:8px;font-size:9px}
.navd-sec:active{background:var(--panel3);color:#fff}
.navflash{outline:1px solid var(--blue);outline-offset:-1px}

/* ---------- phone trading shell: account switch + execution dock --------
   Desktop keeps the two side-by-side account cards unchanged.  On a phone
   one account is shown at a time (the switch bar keeps both balances in
   view) and SELL/BUY live in a fixed dock, so execution never depends on
   how far the page happens to be scrolled. */
.maccbar{display:none}
.mtradebar{display:none}

@media(max-width:900px){
  html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
  body{overflow-x:hidden}
  .layout{grid-template-columns:1fr}
  .sidebar{display:none}
  .navbtn{display:flex}
  .topbar{height:52px;padding:0 10px;gap:8px}
  .page-title{font-size:13px;letter-spacing:2px;white-space:nowrap;
    overflow:hidden;text-overflow:ellipsis}
  .page-sub{display:none}
  .status-pill{padding:4px 9px;font-size:9.5px;letter-spacing:1.2px}
  /* the healthy link deliberately clears the label (the glowing dot is the
     status); a lone square on a phone reads as a bug, so name it there */
  .status-pill #sysLbl:empty::after{content:"LIVE"}
  #clock{font-size:11px;white-space:nowrap}
  .wrap{padding:10px;max-width:100%}
  .kpi-grid{grid-template-columns:1fr 1fr;gap:8px}
  .kpi{padding:10px 12px}
  .kpi .v{font-size:19px;margin-top:4px}
  .sect{padding:8px 10px}
  .body{padding:10px}
  .closebar .btn.close-main{width:100%;padding:12px 0}
  /* svh, not vh: mobile browser chrome hiding/shifting must not resize the
     canvas under the user's finger (that was a visible jump on the phone) */
  .globebox{height:min(58vh,470px);height:min(58svh,470px);min-height:300px}
  .clockbox{height:150px}
  .fnext{font-size:24px}
  .tblwrap{-webkit-overflow-scrolling:touch}
  .news-bg{padding:0}
  .news-panel{width:100vw;max-height:100dvh;height:100dvh;border-radius:0}
  .chart-wrap{height:calc(100vh - 240px);height:calc(100svh - 240px)}
  /* finger-sized targets; dense chart/dial controls keep their own size */
  .topbar button,.navdrawer a,.navdrawer button,.news-foot button,
  .fctrl .btn,.btn.mini,.btn.order-mini{min-height:38px}
}
@media(max-width:420px){
  .page-title{font-size:12px;letter-spacing:1.5px}
  .kpi .v{font-size:17px}
  #clock{font-size:10px}
  .status-pill{padding:4px 7px;font-size:9px}
  .globebox{min-height:260px}
}
/* A long section title ("OPEN POSITIONS · BOTH ACCOUNTS") plus its chips
   used to run off the right edge and clip the counters on a phone.  Stack
   the title, then let the chips wrap under it. */
@media(max-width:560px){
  .sect{flex-wrap:wrap;row-gap:6px}
  .sect h4{flex:1 1 100%;letter-spacing:1.4px;line-height:1.35}
  .sect .right{margin-left:0;flex-wrap:wrap}
  /* three auto-fit columns squeezed Lot/Orders to 111 px; two columns give
     the stepper inputs room without clipping */
  .frow{grid-template-columns:1fr 1fr}
  .lotrow button{width:34px}
  .acc-head{padding:10px 12px}
  .closebar .btn.close-main{font-size:13px}
  .chart-bar{gap:6px;padding:8px}
  .chart-sym input{width:100%}
  .chart-trade{width:calc(100vw - 24px)}
}
@media(max-width:900px){
  /* the panel opts into a locked viewport: no pinch, no double-tap zoom,
     no pull-to-refresh, no rubber-band while the thumb is on SELL/BUY.
     Other pages keep the normal browser gestures (charts pinch their
     canvas themselves). */
  html.no-zoom,body.no-zoom{overscroll-behavior:none;touch-action:pan-x pan-y}
  body.no-zoom button,body.no-zoom .lchip,body.no-zoom .macc,
  body.no-zoom .chip.filter,body.no-zoom .news-sizeopt{
    touch-action:manipulation;-webkit-user-select:none;user-select:none;
    -webkit-touch-callout:none;-webkit-tap-highlight-color:rgba(77,166,255,.14)}
  /* iOS zooms a form field whose text is under 16 px even when the page
     itself is locked - keep every input phone-sized. */
  body.no-zoom input,body.no-zoom select,body.no-zoom textarea{
    font-size:16px!important}
  .maccbar{display:grid;grid-template-columns:1fr 1fr;gap:6px;
    position:sticky;top:52px;z-index:29;padding:6px 10px;
    background:linear-gradient(180deg,var(--bg) 72%,rgba(4,6,10,.9));
    border-bottom:1px solid var(--line)}
  .macc{display:flex;align-items:center;justify-content:center;gap:7px;
    min-height:40px;padding:6px 8px;border:1px solid var(--line2);
    border-radius:8px;background:var(--panel2);color:var(--dim);
    font:700 10.5px/1.2 "Inter","Segoe UI",system-ui,-apple-system,Arial,sans-serif;
    letter-spacing:1.5px;cursor:pointer}
  .macc b{font:600 11px/1.2 ui-monospace,Consolas,monospace;
    letter-spacing:0;color:var(--txt);white-space:nowrap}
  .macc.on{background:var(--blue3);border-color:var(--blue2);color:#fff;
    box-shadow:var(--glow)}
  .macc.on b{color:var(--blue)}
  .macc:active{transform:scale(.98)}
  /* the long broker/server names forced the account header into four
     wrapped rows; keep the login + actions on one compact line instead */
  .acc-head{gap:6px 8px;padding:9px 12px}
  .acc-head .name{font-size:12px;letter-spacing:1.4px}
  .acc-head [id^="server"],.acc-head [id^="broker"],
  .acc-head [id^="cur"]{display:none}
  /* one account card at a time; the switch bar keeps the other balance
     one tap away, and the open-positions table still shows both books. */
  body.macc1 #acc2,body.macc2 #acc1{display:none!important}
  /* room for the fixed execution dock */
  .wrap{padding-bottom:calc(92px + env(safe-area-inset-bottom,0px))}
  .mtradebar{display:grid;position:fixed;left:0;right:0;bottom:0;z-index:45;
    grid-template-columns:minmax(72px,.8fr) minmax(0,1.2fr) minmax(0,1.2fr);
    gap:8px;align-items:stretch;
    padding:8px 10px calc(8px + env(safe-area-inset-bottom,0px));
    background:rgba(7,11,18,.97);border-top:1px solid var(--line2);
    box-shadow:0 -14px 34px rgba(0,0,0,.5)}
  .mtb-info{display:flex;flex-direction:column;justify-content:center;gap:3px;
    min-width:0;padding:0 2px}
  .mtb-info b{font:600 12px/1.2 ui-monospace,Consolas,monospace;color:#fff;
    overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .mtb-info span{font:10px/1.2 ui-monospace,Consolas,monospace;color:var(--dim);
    white-space:nowrap}
  .mtb-btn{min-height:54px;padding:5px 4px;border:0;border-radius:9px;
    color:#fff;font:800 13px/1.1 "Inter","Segoe UI",system-ui,-apple-system,Arial,sans-serif;
    letter-spacing:1.7px;cursor:pointer;
    box-shadow:0 2px 12px rgba(0,0,0,.4)}
  .mtb-btn span{display:block;margin-top:4px;
    font:600 12px/1 ui-monospace,Consolas,monospace;letter-spacing:.3px;
    opacity:.95}
  .mtb-sell{background:linear-gradient(160deg,var(--red2),var(--red3))}
  .mtb-buy{background:linear-gradient(160deg,var(--blue2),var(--blue3))}
  .mtb-btn:active{transform:scale(.97)}
  .mtb-btn.off,.mtb-btn.off:active{background:#222b39;color:var(--dim);
    box-shadow:none;transform:none;cursor:not-allowed}
  .mtb-btn.off span{color:var(--dim)}
}
"""

COMMON_JS = """
function $id(x){return document.getElementById(x)}
function asmrPop(el){if(!el)return;el.classList.remove('pop');void el.offsetWidth;el.classList.add('pop')}
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){
 return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function fmt(v,d){if(v===null||v===undefined||isNaN(v))return '-';
  // tolerate bad digits (a class string used to land here and make
  // toLocaleString throw 'minimumFractionDigits value out of range')
  const n=parseInt(d,10);
  const digits=isFinite(n)?Math.max(0,Math.min(20,n)):2;
  return (+v).toLocaleString('en-US',{minimumFractionDigits:digits,
  maximumFractionDigits:digits})}
function signed(v,d){if(v===null||v===undefined||isNaN(v))return '-';
 return (v>0?'+':'')+fmt(v,d)}
function cls(v){return v>0?'up':(v<0?'down':'mut')}
/* Lead time of a news plan: a STOP ORDER plan arms at its own stop_lead_s,
   every market plan at open_lead_s.  This lives in COMMON_JS because the
   scheduled page uses it too - it used to be defined only in the panel's
   script, so one armed news plan made renderSched() throw
   "newsPlanLead is not defined" and the scheduled page never painted. */
function newsPlanLead(p){
 if(String(p.mode||'')==='stop_order'&&p.stop_lead_s!=null)
  return Number(p.stop_lead_s);
 return Number(p.open_lead_s!=null?p.open_lead_s:5)}
/* ---------- gold identity + execution universe ------------------------
   XAUEUR / XAUGBP / GOLDEURO are gold priced in another currency, not a
   substitute for XAUUSD.  They must never be offered for execution or
   picked as the default gold; the USD gold book always sorts first. */
function goldKey(s){return String(s==null?'':s).toUpperCase().replace(/[^A-Z0-9]/g,'')}
function isGoldFamily(s){const k=goldKey(s);return k.indexOf('XAU')===0||k.indexOf('GOLD')===0}
function isUsdGold(s){
 const k=goldKey(s);
 if(k.indexOf('XAUUSD')===0||k==='XAU')return true;
 if(k.indexOf('GOLD')===0){
  const rest=k.slice(4);
  return !/^(EUR|GBP|JPY|CHF|AUD|NZD|CAD|CNH|CNY|ZAR|MXN|TRY|SEK|NOK|DKK)/.test(rest)}
 return false}
function isCrossGold(s){return isGoldFamily(s)&&!isUsdGold(s)}
function goldRank(s){
 const k=goldKey(s);
 if(!isGoldFamily(k))return 50;
 if(isCrossGold(k))return 40;
 if(k==='XAUUSD'||k==='XAU'||k==='GOLD'||k==='GOLDOZ')return 0;
 return 1}
function execSymbols(list){
 const rows=[];
 (list||[]).forEach(function(s,i){
  s=String(s==null?'':s);
  if(s&&!isCrossGold(s))rows.push({s:s,i:i,r:goldRank(s)})});
 rows.sort(function(a,b){return (a.r-b.r)||(a.i-b.i)});
 return rows.map(function(x){return x.s})}
async function api(path,opts){
 opts=opts||{};
 /* polls get a deadline: a stalled tunnel request must not stay pending
    forever while the interval fires the next one.  Trade POSTs are left
    alone - a 20 s bracket send is legitimate and aborting it client-side
    would report failure while the server may still fill. */
 /* A public forward (ngrok/cloudflared) drops the odd new TLS connection,
    and three of those in a row used to pin the pill OFFLINE while the app
    was perfectly healthy.  Polls therefore get ONE immediate retry on a
    transport failure (reset / dropped socket / unparseable body); a server
    that actually answered with an error is never retried. */
 const tries=opts.poll?2:1;
 for(let attempt=1;;attempt++){
  let pt=null,o=opts;
  if(opts.poll&&!opts.signal&&typeof AbortController!=='undefined'){
   const pc=new AbortController();o=Object.assign({},opts,{signal:pc.signal});
   pt=setTimeout(function(){pc.abort()},15000)}
  try{const r=await fetch(path,o);
   let j;try{j=await r.json()}catch(e){throw new Error('bad response')}
   if(!r.ok||j.ok===false){const e=new Error(j.error||('HTTP '+r.status));
    e.remote=true;throw e}return j}
  catch(e){
   if(e&&e.remote)throw e;               // the app answered - do not retry
   if(attempt>=tries||(e&&e.name==='AbortError'))throw e;
   await new Promise(function(res){setTimeout(res,150)})}
  finally{if(pt)clearTimeout(pt)}}
}
function post(path,body){return api(path,{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})}
/* Tunnel-aware poll loop.  A fixed setInterval fires again while the
   previous request is still in flight, so over a high-latency forward
   (ngrok from another country: ~1.2 s round trip) the panel queued
   requests and fell further behind every second.  Each loop now waits for
   its own request and then sleeps max(base, 2x its duration): the cadence
   is unchanged on a localhost/LAN link and self-throttles on a slow one. */
function pollLoop(fn,base){
 let stopped=false;
 async function tick(){
  if(stopped)return;
  if(document.hidden){setTimeout(tick,base);return}
  const t0=Date.now();
  try{await fn()}catch(e){}
  if(stopped)return;
  setTimeout(tick,Math.min(15000,Math.max(base,(Date.now()-t0)*2)))}
  setTimeout(tick,0);
  return function(){stopped=true}}
let TOAST_T=null;
function toast(msg,ok){const t=$id('toast');t.textContent=msg;
 t.className='toast show '+(ok?'ok':'err');clearTimeout(TOAST_T);
 TOAST_T=setTimeout(function(){t.className='toast'},3500)}
function clockTick(){$id('clock').textContent=new Date().toLocaleTimeString('en-GB')}
setInterval(clockTick,1000);clockTick();
function dot(live,warn){return live?'dot':(warn?'dot warn':'dot off')}
/* sticky link status: a single failed poll (or a 429 burst) must not flip
   the pill OFFLINE - only N consecutive failures count as a real outage.
   The old code flipped the pill on EVERY render error, so the UI flapped
   online/offline every few seconds while the bridge was perfectly fine. */
let FAILS=0;
function linkOffline(){
 FAILS++;
 if(FAILS<3)return;                       // sticky: wait for 3 consecutive
 const pill=$id('sysPill');
 if(pill){pill.className='status-pill bad';
  $id('sysLbl').textContent='OFFLINE'}
 const d=$id('sysdot');if(d)d.className='dot off'
 /* bridge down: park the execution buttons grey until data flows again
    (ids only exist on the panel page - skip elsewhere) */
 for(const n of ['1','2']){
  for(const bid of ['sellbtn'+n,'buybtn'+n]){
   const b=$id(bid);if(b){b.classList.add('off');b.disabled=true}}
  const spx=$id('sellpx'+n),apx=$id('buypx'+n);
  if(spx)spx.textContent='-';if(apx)apx.textContent='-'}}
function liveLink(sys){
 /* a terminal whose feed runs but which reports MT5's LOGGED-OUT marker
    (login 0) is NOT healthy: it must degrade the pill and show LOGOUT,
    not ride on the feed's 'LIVE' (login 0 once showed LIVE 13 ms while
    the balances read 0.00 and nothing could trade) */
 const t1=sys.t1||{},t2=sys.t2||{};
 const logout1=t1.logout,logout2=t2.logout;
 const ok=(t1.running&&(t1.logged_in!==false))&&(t2.running&&(t2.logged_in!==false));
 FAILS=0;                                 // a good response resets the streak
 const pill=$id('sysPill');
 if(pill){pill.className='status-pill'+(ok?'':' bad');
  $id('sysLbl').textContent=ok?'':
   ((logout1||logout2)?'LOGIN DROPPED':'LINK DEGRADED')}
 const d=$id('sysdot');if(d)d.className=ok?'dot':'dot off';
 return ok}
/* searchable <select>: hide options that do not contain the query
   (case-insensitive).  Used by the manual-execution, ORDER-ticket and
   schedule pair pickers so a 90-symbol broker feed stays usable. */
function filterSelect(selId,q){
  const sel=$id(selId);if(!sel)return;
  q=String(q==null?'':q).trim().toUpperCase();
  let visible=0,first=null;
  for(const o of sel.options){
    const hit=!q||String(o.text||o.value||'').toUpperCase().indexOf(q)>=0;
    o.hidden=!hit;
    if(hit){visible++;if(!first)first=o}}
  if(visible===1&&first){sel.value=first.value||first.text}}
/* suggestion drop-down under the *.symsearch inputs: the pair <select>
   holds the whole broker feed, so one generic helper serves the
   manual-execution, ORDER-ticket and schedule pickers alike.  The search
   box just filters the select; the .symlist paints the tappable hits. */
const SUGG={};
function symSearch(selId,boxId,inputId){
  const inp=$id(inputId);if(!inp)return;
  filterSelect(selId,inp.value);
  symSuggest(selId,boxId,inputId)}
function symSuggest(selId,boxId,inputId){
  const sel=$id(selId),box=$id(boxId),inp=$id(inputId);if(!sel)return;
  const q=String((inp&&inp.value)||'').trim().toUpperCase();
  const hits=[];
  for(const o of sel.options){
    const t=String(o.text||o.value||'');
    if(!q||t.toUpperCase().indexOf(q)>=0)hits.push(t);
    if(hits.length>=14)break}
  SUGG[selId]=hits;
  if(!box)return;
  if(!hits.length){box.classList.remove('open');box.innerHTML='';return}
  box.innerHTML=hits.map((s,i)=>'<div class="opt'+(s===sel.value?' on':'')+
   '" onclick="symPick(\\''+selId+'\\',\\''+boxId+'\\',\\''+inputId+'\\','+i+')">'+
   '<span class="mono">'+esc(s)+'</span><span class="pr">tap to arm</span></div>').join('');
  box.classList.add('open')}
function symPick(selId,boxId,inputId,i){
  const s=(SUGG[selId]||[])[i];if(!s)return;
  const sel=$id(selId);if(sel)sel.value=s;
  const inp=$id(inputId);if(inp)inp.value=s;
  const box=$id(boxId);if(box){box.classList.remove('open');box.innerHTML=''}}
/* ring gauge: pct 0..100, returns svg */
function ring(pct,col){
 pct=Math.max(0,Math.min(100,pct||0));
 const R=30,C=2*Math.PI*R,dash=C*pct/100;
 return '<div class="ring"><svg width="74" height="74" viewBox="0 0 74 74">'+
  '<circle cx="37" cy="37" r="'+R+'" fill="none" stroke="#16202e" stroke-width="7"/>'+
  '<circle cx="37" cy="37" r="'+R+'" fill="none" stroke="'+(col||'#4da6ff')+
  '" stroke-width="7" stroke-linecap="round" stroke-dasharray="'+dash.toFixed(1)+' '+C.toFixed(1)+'"/>'+
  '</svg><div class="pct">'+pct.toFixed(0)+'%</div></div>'}
/* ---------- rotating dial time picker ----------
   H / M / S each render as a circle: drag around it (mouse or touch) and the
   value follows the angle - 12 o'clock = 0, clockwise to max (24/60/60).
   Also responds to wheel steps. */
const DIALS={};   // key -> {val, steps, el}
function dialSvg(steps){
 let ticks='';
 const majEvery=(steps===24)?6:5;
 for(let i=0;i<steps;i++){
  const a=i*2*Math.PI/steps,maj=(i%majEvery===0);
  const r1=maj?24:28,r2=32;
  ticks+='<line class="tick'+(maj?' maj':'')+'" x1="'+(42+r1*Math.sin(a)).toFixed(2)+
   '" y1="'+(42-r1*Math.cos(a)).toFixed(2)+'" x2="'+(42+r2*Math.sin(a)).toFixed(2)+
   '" y2="'+(42-r2*Math.cos(a)).toFixed(2)+'"/>'}
 return '<svg viewBox="0 0 84 84"><circle class="track" cx="42" cy="42" r="38"/>'+
  ticks+'<circle class="prog" cx="42" cy="42" r="38"/>'+
  '<line class="arm" x1="42" y1="42" x2="42" y2="10"/>'+
  '<circle class="knob" cx="42" cy="4" r="4.5"/></svg>'}
function dialRender(k){
 const d=DIALS[k];if(!d)return;
 const frac=d.val/d.steps;
 const a=frac*2*Math.PI;                     // 12 o'clock = 0, clockwise
 const px=42+38*Math.sin(a),py=42-38*Math.cos(a);
 const svg=d.el.querySelector('svg');
 svg.querySelector('.prog').setAttribute('stroke-dasharray',
  (frac*2*Math.PI*38).toFixed(2)+' '+(2*Math.PI*38).toFixed(2));
 const arm=svg.querySelector('.arm');
 arm.setAttribute('x2',px.toFixed(2));arm.setAttribute('y2',py.toFixed(2));
 const knob=svg.querySelector('.knob');
 knob.setAttribute('cx',px.toFixed(2));knob.setAttribute('cy',py.toFixed(2));
 d.el.querySelector('.dial-val').textContent=String(d.val).padStart(2,'0')}
function dialSet(k,v){
 const d=DIALS[k];if(!d)return;
 d.val=((Math.round(v)%d.steps)+d.steps)%d.steps;
 dialRender(k);
 if(d.el._onchange)d.el._onchange(d.val)}
function dialFromEvent(e){
 const d=e.currentTarget._dial;if(!d)return;
 const svg=e.currentTarget.querySelector('svg');
 const r=svg.getBoundingClientRect();
 const x=e.clientX-(r.left+r.width/2),y=e.clientY-(r.top+r.height/2);
 let a=Math.atan2(x,-y);                  // 0 at 12 o'clock, clockwise
 if(a<0)a+=2*Math.PI;
 dialSet(d.key,a/(2*Math.PI)*d.steps)}
function dialWheel(e){
 const d=e.currentTarget._dial;if(!d)return;
 e.preventDefault();
 dialSet(d.key,d.val+(e.deltaY>0?-1:1))}
function makeDial(key,label,val,steps){
 const el=document.createElement('div');
 el.className='dial';el._dial={key:key,val:val,steps:steps};
 el.innerHTML=dialSvg(steps)+'<div class="dial-val">'+String(val).padStart(2,'0')+
  '</div><div class="dial-lbl">'+esc(label)+'</div>';
 DIALS[key]={val:val,steps:steps,el:el};
 let dragging=false;
 el.addEventListener('pointerdown',function(e){dragging=true;
  try{el.setPointerCapture(e.pointerId)}catch(err){}dialFromEvent(e)});
 el.addEventListener('pointermove',function(e){if(dragging)dialFromEvent(e)});
 el.addEventListener('pointerup',function(){dragging=false});
 el.addEventListener('pointercancel',function(){dragging=false});
 el.addEventListener('wheel',dialWheel,{passive:false});
 dialRender(key);
 return el}
function dialGet(key){const d=DIALS[key];return d?d.val:0}
function dialDestroyAll(){for(const k in DIALS)delete DIALS[k]}
/* AM/PM toggle beside an hour dial: the hour dial carries a 12-hour value
   (0-11) plus an AM/PM button.  '6:10' therefore means 06:10 in the MORNING
   only when AM is shown - clicking PM makes it 18:10.  The full 24-hour
   dial made '6:10 PM' silently schedule 06:10 AM (observed: two schedules
   created at 18:09 fired the NEXT morning).  dialGet('H') returns the
   0-23 hour; dialGet('ap') returns 0 for AM / 1 for PM. */
function toggleAP(key){const d=DIALS[key];if(!d)return;
 d.ap=(d.ap===1)?0:1;dialRender(key);
 if(d.el._onchange)d.el._onchange(d.val)}
function hour24(key){const d=DIALS[key];if(!d)return 0;
 return (d.val%12)+(d.ap?12:0)}
function apLabel(key){const d=DIALS[key];return d&&d.ap?'PM':'AM'}
/* live countdown under the open dials: 'fires in 2 m 10 s (18:10:00)' */
let AP_TIMER=null;
function apCountdown(n){const el=$id('cnt'+n);if(!el)return;
 const now=new Date();
 const t=new Date(now);t.setHours(hour24('eH'+n),dialGet('eM'+n),dialGet('eS'+n),0);
 if(t<=now)t.setTime(t.getTime()+86400000);
 const ds=Math.round((t-now)/1000);
 const hh=Math.floor(ds/3600),mm=Math.floor(ds%3600/60),ss=ds%60;
 const txt=(hh?hh+' h ':'')+(mm?mm+' m ':'')+ss+' s';
 el.textContent='fires in '+txt+' at '+t.toLocaleTimeString('en-GB')+' (machine clock)'}
/* ---------- shared schedule modal (panel + scheduled pages) ----------
   Open/close times are chosen on rotating dials; values are read back with
   dialGet()/hour24().  Defaults: open = machine now + 2 min, close = open
   + 5 min - in the SAME clock the operator sees in the top bar. */
function schedModalHTML(n,edit){
 edit=edit||null;
 const d=new Date();
 let s=d.getHours()*3600+d.getMinutes()*60+d.getSeconds()+120;
 const eh=Math.floor(s/3600)%24,em=Math.floor(s/60)%60,es=s%60;
 s+=300;                                   // close = open + 5 min
 const ch=Math.floor(s/3600)%24,cm=Math.floor(s/60)%60,cs=s%60;
 const e=edit||{};
 return '<div class="modal-head"><h3>'+(edit?'Adjust schedule #'+edit.id:'Schedule future trades')+' · account '+n+'</h3>'+
  '<button class="closex" onclick="closeModal()">×</button></div>'+
  '<div class="frow">'+
  '<div class="fgroup" style="grid-column:span 2"><label>Pair · search the broker feed</label>'+
   '<div class="symsearch"><input type="text" id="sps'+n+'" placeholder="type to filter - e.g. XAU, EUR..." autocomplete="off" oninput="symSearch(\\'sp'+n+'\\',\\'sphits'+n+'\\',\\'sps'+n+'\\')"></div>'+
   '<div class="symlist" id="sphits'+n+'"></div>'+
   '<select id="sp'+n+'">'+
   (edit?'<option>'+esc(edit.pair)+'</option>':'')+'</select></div>'+
  '<div class="fgroup"><label>Side</label><select id="sdf'+n+'">'+
   '<option value="BUY"'+(e.side!=='SELL'?' selected':'')+'>BUY</option><option value="SELL"'+(e.side==='SELL'?' selected':'')+'>SELL</option></select></div>'+
  '<div class="fgroup"><label>Lot size</label><input type="number" id="lotf'+n+'" step="0.01" min="0.01" value="'+(e.lot||0.01)+'"></div>'+
  '<div class="fgroup"><label>Positions</label><input type="number" id="npf'+n+'" step="1" min="1" max="50" value="'+(e.n||1)+'"></div>'+
  '</div>'+
  (edit?'':'<div class="secthint">quick arm · <b>fires in seconds</b> - one click sets open +30 s and close +90 s</div>'+
  '<div class="chiprow" style="margin:0 0 10px" id="quick'+n+'">'+
   [5,10,30,60,300].map(sec=>'<button type="button" class="lchip" onclick="quickArm('+n+','+sec+')">+'+
    (sec>=60?(sec/60)+' m':sec+' s')+'</button>').join('')+
  '</div>')+
  '<div class="secthint">open time · <b>drag the circles</b> · machine clock</div>'+
  '<div class="dials" id="dials_e'+n+'"></div>'+
  '<div class="cnt" id="cnt'+n+'"></div>'+
  '<div class="secthint">close time · auto-closes the positions</div>'+
  '<div class="dials" id="dials_c'+n+'"></div>'+
  '<div style="margin-top:16px;display:flex;gap:10px;align-items:center">'+
  '<button class="btn blue" id="schedSaveBtn" onclick="'+(edit?'saveScheduleEdit('+edit.id+','+n+')':'saveSchedule('+n+')')+'">'+(edit?'SAVE CHANGES':'SAVE SCHEDULE')+'</button>'+
  '<span class="feedback" style="margin:0" id="ffb'+n+'">fires ONCE at open time, auto-closes at close time · machine clock (AM/PM)</span>'+
  '</div>'+
  '<input type="hidden" id="dialinit'+n+'" value="'+(e.h!==undefined?e.h:eh)+'|'+(e.m!==undefined?e.m:em)+'|'+(e.s!==undefined?e.s:es)+'|'+(e.ch!==undefined?e.ch:ch)+'|'+(e.cm!==undefined?e.cm:cm)+'|'+(e.cs!==undefined?e.cs:cs)+'">'}
/* quick arm: open = now + sec, close = now + sec + 60 (or +5 m for the 5 m chip) */
function quickArm(n,sec){
 const cl=sec>=60?sec+300:sec+60;
 const t=new Date(Date.now()+sec*1000),c=new Date(Date.now()+cl*1000);
 DIALS['eH'+n].val=t.getHours()%12;DIALS['eH'+n].ap=t.getHours()>=12?1:0;
 DIALS['eM'+n].val=t.getMinutes();DIALS['eS'+n].val=t.getSeconds();
 DIALS['cH'+n].val=c.getHours()%12;DIALS['cH'+n].ap=c.getHours()>=12?1:0;
 DIALS['cM'+n].val=c.getMinutes();DIALS['cS'+n].val=c.getSeconds();
 for(const k in DIALS)if(DIALS[k].el)DIALS[k].el._onchange&&0;
 dialRender('eH'+n);dialRender('eM'+n);dialRender('eS'+n);
 dialRender('cH'+n);dialRender('cM'+n);dialRender('cS'+n);
 $id('ap_e'+n).textContent=apLabel('eH'+n);$id('ap_c'+n).textContent=apLabel('cH'+n);
 apCountdown(n);
 toast('armed: fires '+Math.round((t-new Date())/1000)+' s from now',true)}
function makeAPHour(n,prefix,val){
 const wrap=document.createElement('div');wrap.style.display='inline-block';
 const h12=val%12;const ap=val>=12?1:0;
 wrap.appendChild(makeDial(prefix+'H'+n,'hrs',h12,12));
 const btn=document.createElement('button');btn.type='button';
 btn.className='btn mini';btn.id='ap_'+prefix+n;
 btn.textContent=ap?'PM':'AM';
 btn.onclick=function(){toggleAP(prefix+'H'+n);btn.textContent=apLabel(prefix+'H'+n);
  if(AP_TIMER)apCountdown(n)};
 wrap.appendChild(btn);
 DIALS[prefix+'H'+n].ap=ap;
 return wrap}
function openSchedModal(n,edit){
 dialDestroyAll();
 if(AP_TIMER){clearInterval(AP_TIMER);AP_TIMER=null}
 SCHED_SAVING=false;                       // fresh modal = fresh save
 MODAL_ACC=n;
 $id('modalBody').innerHTML=schedModalHTML(n,edit||null);
 const parts=$id('dialinit'+n).value.split('|').map(Number);
 const de=$id('dials_e'+n),dc=$id('dials_c'+n);
 de.appendChild(makeAPHour(n,'e',parts[0]));
 de.appendChild(makeDial('eM'+n,'min',parts[1],60));
 de.appendChild(makeDial('eS'+n,'sec',parts[2],60));
 dc.appendChild(makeAPHour(n,'c',parts[3]));
 dc.appendChild(makeDial('cM'+n,'min',parts[4],60));
 dc.appendChild(makeDial('cS'+n,'sec',parts[5],60));
 apCountdown(n);
 AP_TIMER=setInterval(function(){apCountdown(n)},1000);
 fillSpSymbols();
 $id('modalBg').classList.add('open')}
/* ONE save at a time: a double-click on SAVE (or Enter-then-click) used to
   fire two POSTs back to back and create two identical schedules.  The
   guard also keeps the SAVE button disabled until the request settles. */
let SCHED_SAVING=false;
function setSaveBusy(busy){const b=$id('schedSaveBtn');
 if(b){b.disabled=busy;b.style.opacity=busy?'0.6':''}}
async function saveSchedule(n){if(SCHED_SAVING)return;SCHED_SAVING=true;
 const f=$id('ffb'+n);f.className='feedback';f.textContent='saving...';setSaveBusy(true);
 try{const j=await post('/api/schedule',{account:+n,pair:$id('sp'+n).value,
  side:$id('sdf'+n).value,
  lot:parseFloat($id('lotf'+n).value),n:+$id('npf'+n).value,
  exec:[hour24('eH'+n),dialGet('eM'+n),dialGet('eS'+n)],
  close:[hour24('cH'+n),dialGet('cM'+n),dialGet('cS'+n)]});
  const ft=new Date(j.next_fire);
  const today=ft.toDateString()===new Date().toDateString();
  const when=(j.next_fire_local||j.next_fire)+(today?'':' TOMORROW');
  f.className='feedback ok';f.textContent='saved #'+j.id+' - fires '+when;
  toast('schedule #'+j.id+' saved - fires '+when,today);
  // release the guard BEFORE the 1.5 s close delay: a user clicking SAVE
  // again in that window must get the server's 409 'already exists' (and
  // the button enabled), not a silently swallowed click (old code reset
  // the flag only in catch, so the second click did literally nothing).
  SCHED_SAVING=false;setSaveBusy(false);
  setTimeout(closeModal,1500);refresh()}catch(e){SCHED_SAVING=false;setSaveBusy(false);
  f.className='feedback err';f.textContent=e.message}}
async function saveScheduleEdit(sid,n){if(SCHED_SAVING)return;SCHED_SAVING=true;
 const f=$id('ffb'+n);f.className='feedback';f.textContent='saving...';setSaveBusy(true);
 try{const j=await post('/api/schedule/update',{id:sid,pair:$id('sp'+n).value,
  side:$id('sdf'+n).value,
  lot:parseFloat($id('lotf'+n).value),n:+$id('npf'+n).value,
  exec:[hour24('eH'+n),dialGet('eM'+n),dialGet('eS'+n)],
  close:[hour24('cH'+n),dialGet('cM'+n),dialGet('cS'+n)]});
  f.className='feedback ok';f.textContent='updated #'+sid+' - next fire '+(j.next_fire_local||j.next_fire);
  toast('schedule #'+sid+' adjusted - next fire '+(j.next_fire_local||j.next_fire),true);
  SCHED_SAVING=false;setSaveBusy(false);   // see saveSchedule
  setTimeout(closeModal,1200);refresh()}catch(e){SCHED_SAVING=false;setSaveBusy(false);
  f.className='feedback err';f.textContent=e.message}}
/* Pair dropdown for the schedule modal.  It lives here in COMMON_JS, not on
   the scheduled page: openSchedModal() calls it, and when only the scheduled
   page defined it the PANEL's ◇ SCHEDULE button threw ReferenceError after
   the modal HTML was built - so modalBg never got .open and the button did
   nothing at all. */
function fillSpSymbols(){
  /* fetch spot symbols for the pair dropdown */   api('/api/spots').then(j=>{const spots=j.spots||{};const keys=execSymbols(Object.keys(spots));
   const sel=$id('sp'+(MODAL_ACC||1));if(!sel)return;
   /* rebuild from scratch: appending to the existing options duplicated
      the whole list every time the modal was reopened */
   const cur=sel.value;
   sel.innerHTML=keys.map(k=>'<option'+(k==cur?' selected':'')+'>'+k+'</option>').join('');
   if(cur&&keys.includes(cur))sel.value=cur;
   else if(cur)sel.innerHTML='<option>'+esc(cur)+'</option>'+sel.innerHTML}).catch(()=>{})}
/* ---------- locked phone viewport ---------------------------------------
   Brave/Chrome honour the viewport clamp; iOS Safari ignores
   user-scalable=no for accessibility, so pages that opt in with
   body.no-zoom (the trading panel) also swallow Safari's gesture events
   and any two-finger touchmove.  The chart page deliberately keeps its
   own pinch gesture, so this is not global. */
(function(){
 var meta=document.querySelector('meta[name="viewport"]');
 if(meta)meta.setAttribute('content',
  'width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, '+
  'user-scalable=no, viewport-fit=cover');
 if(!document.body||!document.body.classList.contains('no-zoom'))return;
 function phone(){return window.matchMedia('(max-width:900px)').matches}
 function block(e){
  if(phone()&&e.cancelable)e.preventDefault()}
 for(const t of ['gesturestart','gesturechange','gestureend'])
  document.addEventListener(t,block,{passive:false});
 document.addEventListener('touchmove',function(e){
  if(phone()&&e.touches&&e.touches.length>1)block(e)},{passive:false});
 document.addEventListener('dblclick',block,{passive:false});
})();
/* ---------- phone shell: the top-left hamburger + section drawer --------
   Built here, in the shared JS, so all six pages get it without six copies
   of the markup.  The drawer's page list is cloned from that page's own
   sidebar (so the active item and the links can never drift out of sync)
   and "On this page" is read off the rendered section headings. */
(function(){
 function navSectionLabel(el){
  if(el.id==='kpiGrid')return 'Metrics';
  if(el.id==='acc1')return 'Account 1';
  if(el.id==='acc2')return 'Account 2';
  if(el.id==='chPanel')return 'Chart';
  const h=el.querySelector('h4');
  if(!h)return '';
  const title=h.textContent.trim();
  /* Both account cards carry the same sub-headings (Open positions,
     Scheduled trades, ...), so list them as "Account 1 · Open positions"
     instead of four rows that all read the same. */
  const acc=el.closest('#acc1,#acc2');
  if(acc)return (acc.id==='acc1'?'Account 1':'Account 2')+' \u00b7 '+title;
  return title}
 function navTargets(){
  const out=[];
  document.querySelectorAll('#kpiGrid,#acc1,#acc2,.sect,#chPanel')
   .forEach(function(el){
    if(out.some(function(t){return t.el===el}))return;
    const label=navSectionLabel(el);
    if(label)out.push({el:el,label:label})});
  return out}
 function navClose(){document.body.classList.remove('nav-open')}
  function navGo(el){
   navClose();
   /* a drawer entry inside the account card that is currently hidden on
      a phone must switch to that account before it measures the target */
   const acc=el.closest?el.closest('#acc1,#acc2'):null;
   if(acc&&window.innerWidth<=900&&typeof setMobileAcc==='function')
    setMobileAcc(acc.id==='acc2'?2:1,true);
   const bar=document.querySelector('.topbar');
   const mbar=document.querySelector('.maccbar');
   const mh=(mbar&&getComputedStyle(mbar).display!=='none')?mbar.offsetHeight:0;
   const off=(bar?bar.offsetHeight:52)+mh+6;
   const y=el.getBoundingClientRect().top+window.scrollY-off;
   window.scrollTo(0,Math.max(0,y));
   el.classList.add('navflash');
   setTimeout(function(){el.classList.remove('navflash')},900)}
 function navBuild(){
  const d=$id('navDrawer');if(!d)return;
  const pages=document.querySelectorAll('.sidebar .sb-item');
  let h='<div class="navd-head"><b>SECTIONS</b>'+
   '<button class="navd-x" id="navClose" aria-label="close">\u2715</button></div>';
  if(pages.length){
   h+='<div class="navd-sect">Pages</div>';
   for(const a of pages)
    h+='<a class="sb-item'+(a.classList.contains('on')?' on':'')+'" href="'+
     esc(a.getAttribute('href'))+'">'+a.innerHTML+'</a>'}
  const t=navTargets();
  if(t.length){
   h+='<div class="navd-sect">On this page</div>';
   t.forEach(function(x,i){
    h+='<button class="navd-sec" data-nav="'+i+'"><span class="ic">\u25c6</span>'+
     esc(x.label)+'</button>'})}
  d.innerHTML=h;
  d.querySelectorAll('[data-nav]').forEach(function(b){
   b.onclick=function(){const x=t[+b.getAttribute('data-nav')];if(x)navGo(x.el)}});
  const x=$id('navClose');if(x)x.onclick=navClose}
 function navOpen(){navBuild();document.body.classList.add('nav-open')}
 function navInit(){
  const bar=document.querySelector('.topbar');
  if(bar&&!$id('navBtn')){
   const b=document.createElement('button');
   b.id='navBtn';b.type='button';b.className='navbtn';
   b.setAttribute('aria-label','open sections');
   b.innerHTML='<span></span><span></span><span></span>';
   b.onclick=navOpen;
   bar.insertBefore(b,bar.firstChild)}
  if(!$id('navScrim')){
   const s=document.createElement('div');
   s.id='navScrim';s.className='navscrim';s.onclick=navClose;
   document.body.appendChild(s)}
  if(!$id('navDrawer')){
   const d=document.createElement('nav');
   d.id='navDrawer';d.className='navdrawer';
   document.body.appendChild(d)}
  document.addEventListener('keydown',function(e){
   if(e.key==='Escape')navClose()});
  window.addEventListener('resize',function(){
   if(window.innerWidth>900)navClose()})}
 if(document.readyState==='loading')
  document.addEventListener('DOMContentLoaded',navInit);
 else navInit()
})()
"""

DASHBOARD_TMPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, user-scalable=no, viewport-fit=cover">
<title>MT5 TERMINAL - DASHBOARD</title>
<style>{{ css|safe }}</style></head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="sb-brand"><div class="logo"></div>MT5<b>//</b>TERM</div>
    <div class="sb-sub">trading terminal</div>      <div class="sb-section">Workspace</div>
    <a class="sb-item on" href="/"><span class="ic">◈</span>Dashboard</a>
    <a class="sb-item" href="/accounts"><span class="ic">◫</span>Accounts</a>
    <a class="sb-item" href="/panel"><span class="ic">▣</span>Trading Panel</a>
    <a class="sb-item" href="/scheduled"><span class="ic">◇</span>Scheduled Trades</a>
    <a class="sb-item" href="/charts"><span class="ic">▤</span>Charts</a>
    <a class="sb-item" href="/factory"><span class="ic">◈</span>Factory</a>
    <div class="sb-foot">SPOTDUMP EA · v2</div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div>
        <div class="page-title">DASHBOARD</div>
        <div class="page-sub">live account metrics · 1 s refresh</div>
      </div>
      <div class="spacer"></div>
      <div class="status-pill" id="sysPill"><span class="dot" id="sysdot"></span>
        <span id="sysLbl"></span></div>
      <div id="clock" class="mono"></div>
    </header>
    <div class="wrap">
      <section class="kpi-grid" id="kpiGrid"></section>
      <div class="grid accounts">
        <section class="panel acc" id="acc1"></section>
        <section class="panel acc" id="acc2"></section>
      </div>
    </div>
  </main>
</div>
<div class="toast" id="toast"></div>
<script>{{ js|safe }}</script>
</body></html>"""

DASHBOARD_JS = COMMON_JS + """
let S=null;
function renderKpis(S){
 const sys=S.system||{};
 const a1=S.accounts['1']||{},a2=S.accounts['2']||{};
 const eqTotal=(a1.equity||0)+(a2.equity||0);
 const plTotal=(a1.profit||0)+(a2.profit||0);
 const open=((a1.positions||0)+((a2.positions)||0));
 const t1=sys.t1||{},t2=sys.t2||{};
 const live=(t1.running&&t2.running&&(a1.live!==false)&&(a2.live!==false));
 const cards=[
  {k:'TOTAL EQUITY',v:fmt(eqTotal),c:'',sub:'both accounts'},
  {k:'FLOATING P/L',v:signed(plTotal),c:cls(plTotal),sub:'unrealized'},
  {k:'OPEN POSITIONS',v:open,c:'',sub:'across both terminals'},
  {k:'SCHEDULED',v:sys.schedules_active||0,c:'',sub:'future trades armed'},
  {k:'EXECUTOR',v:sys.scheduler?'ON':'OFF',c:sys.scheduler?'up':'down',sub:'trade bus'},
  {k:'METRICS',v:sys.metrics?'ON':'OFF',c:sys.metrics?'up':'down',sub:'observer'},
  {k:'T1 FEED',v:t1.running?fmt(t1.age,1)+'s':'DOWN',c:t1.running?'up':'down',sub:'terminal 1'},
  {k:'T2 FEED',v:t2.running?fmt(t2.age,1)+'s':'DOWN',c:t2.running?'up':'down',sub:'terminal 2'},
 ];
 /* Build the grid once, then only rewrite the numbers that moved.  The
    old code replaced all eight cards every second, which flashed the whole
    strip even when nothing had changed. */
 const box=$id('kpiGrid');if(!box)return;
 if(!box._built){
  box.innerHTML=cards.map(function(c,i){
   return '<div class="kpi"><div class="k">'+c.k+'</div>'+
    '<div class="v" id="kpiV'+i+'">-</div>'+
    '<div class="sub" id="kpiS'+i+'">'+(c.sub||'')+'</div></div>'}).join('');
  box._built=true}
 cards.forEach(function(c,i){
  const v=$id('kpiV'+i);
  if(v){if(v.textContent!==c.v)v.textContent=c.v;
   const cn='v '+(c.c||'');if(v.className!==cn)v.className=cn}
  const s=$id('kpiS'+i);
  if(s&&s.textContent!==(c.sub||''))s.textContent=c.sub||''});
}
function sysBody(s){
 const row=(n)=>{const a=s.accounts[n]||{};const live=a.live;
  return '<tr><td>ACC '+n+'</td><td>'+(a.login||'-')+'</td>'+
   '<td class="num">'+fmt(a.balance)+'</td><td class="num">'+fmt(a.equity)+'</td>'+
   '<td class="num '+cls(a.profit)+'">'+signed(a.profit)+'</td>'+
   '<td>'+(live?'<span class="up">LIVE</span>':'<span class="down">STALE '+fmt(a.age_s,0)+'s</span>')+'</td></tr>'};
 return '<div class="tblwrap"><table><tr><th>acc</th><th>login</th><th class="num">balance</th>'+
  '<th class="num">equity</th><th class="num">float</th><th>feed</th></tr>'+
  row('1')+row('2')+'</table></div>'}
function card(n){const a=S.accounts[n]||{};const st=a.stats||{};
 const wr=st.winrate||0;
 const ringCol=wr>=50?'#4da6ff':(wr>=35?'#eab308':'#ff5c5c');
 if(!a.live&&!a.login){
  return '<div class="acc-head"><span class="dot off"></span>'+
   '<span class="name">ACCOUNT '+n+'</span>'+
   '<span class="sub">terminal offline</span></div>'+
   '<div class="empty">waiting for the MT5 bridge...<br><span class="mut">'+
   'start bridge.py, then this card fills in live</span></div>'}
 const out0=String(a.login||'')===''||String(a.login||'')==='0';
 return '<div class="acc-head">'+
  '<span class="'+dot(a.live&&!out0)+'"></span>'+
  '<span class="name">ACCOUNT '+n+'</span>'+
  (out0?'<span class="sub" style="color:#ff5c5c;font-weight:600">NOT LOGGED IN</span>'
       :'<span class="sub mono">'+esc(a.login||'-')+'</span>')+
  '<span class="sub">'+esc(a.server||'-')+'</span>'+
  '<span class="sub">'+esc(a.broker||'-')+'</span>'+
  '<span class="sub">'+esc(a.trade_mode||'').toUpperCase()+'</span>'+
   '<span class="spacer"></span><span class="sub mono">'+esc(a.currency||'')+'</span></div>'+
  (a.syncing?'<div class="sect"><h4 style="color:var(--yellow)">Broker sync pending - balances fill in shortly</h4></div>':'')+
  '<div style="padding:13px 13px 0"><div class="kv">'+
  kv('Balance',fmt(a.balance),'')+kv('Equity',fmt(a.equity),cls(a.equity-a.balance))+
  kv('Floating P/L',signed(a.profit),cls(a.profit))+
  kv('Margin level',a.margin_level>0?fmt(a.margin_level,1)+'%':'-','')+
 '</div></div>'+
 '<div class="sect"><h4>Performance</h4></div>'+
 '<div style="padding:13px">'+
  '<div style="display:flex;gap:18px;align-items:center;flex-wrap:wrap">'+
   ring(wr,ringCol)+
   '<div style="flex:1;min-width:220px"><div class="statgrid">'+
    stat('Trades',st.trades_taken,0)+stat('Wins',st.wins,0)+stat('Losses',st.losses,0)+
    stat('Open',st.open,0)+stat('Net closed',st.net_closed,2,cls(st.net_closed))+
   '</div></div>'+
  '</div>'+
  '<div class="legend"><span><i style="background:var(--blue)"></i>WINS '+st.wins+'</span>'+
  '<span><i style="background:var(--red)"></i>LOSSES '+st.losses+'</span></div>'+
 '</div>'+
 '<div class="sect"><h4>Equity curve</h4><div class="right mut" style="font-size:10px">'+
  fmt((a.equity_curve||[]).length,0)+' samples · 10s</div></div>'+
 '<div style="padding:13px"><div class="chartbox" id="chart'+n+'">'+
  chart(a.equity_curve)+'</div></div>'+
 '<div class="sect"><h4>Traded pairs</h4></div><div style="padding:9px 13px 13px">'+
  pairs(a.pairs)+'</div>'}
function kv(k,v,c){return '<div><div class="k">'+k+'</div><div class="v '+c+'">'+v+'</div></div>'}
function stat(k,v,d,c){return '<div><div class="k">'+k+'</div>'+
 '<div class="v sm '+(c||'')+'">'+fmt(v,d)+'</div></div>'}
function chart(curve){if(!curve||curve.length<2)
  return '<div class="empty" style="line-height:190px">collecting samples...</div>';
 const w=1000,h=190,pad=8;
 let min=1e18,max=-1e18;
 for(const p of curve){min=Math.min(min,p[1],p[2]);max=Math.max(max,p[1],p[2])}
 if(max-min<1e-9){max+=1;min-=1}
 const X=i=>pad+(w-2*pad)*i/(curve.length-1);
 const Y=v=>pad+(h-2*pad)*(1-(v-min)/(max-min));
 const line=(idx)=>curve.map((p,i)=>X(i).toFixed(1)+','+Y(p[idx]).toFixed(1)).join(' ');
 const grid=(y)=>'<line x1="0" y1="'+y+'" x2="'+w+'" y2="'+y+
  '" stroke="#16202e" stroke-width="1"/>';
 return '<svg viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none">'+
  grid(Y(max))+grid(Y((max+min)/2))+grid(Y(min))+
  '<polyline points="'+line(1)+'" fill="none" stroke="#7d8ba0" stroke-width="1" stroke-dasharray="3 3" opacity=".5"/>'+
  '<polyline points="'+line(2)+'" fill="none" stroke="#4da6ff" stroke-width="2" '+
  'style="filter:drop-shadow(0 0 4px rgba(77,166,255,.6))"/>'+
  '</svg>'+
  '<div class="legend"><span><i style="background:#7d8ba0;opacity:.5"></i>BALANCE '+fmt(curve[curve.length-1][1])+'</span>'+
  '<span><i style="background:#4da6ff"></i>EQUITY '+fmt(curve[curve.length-1][2])+'</span>'+
  '<span class="mut">min '+fmt(min)+'</span><span class="mut">max '+fmt(max)+'</span></div>'}
function pairs(p){p=p||{};const keys=Object.keys(p);
 if(!keys.length)return '<div class="empty">no trades recorded yet</div>';
 const max=Math.max.apply(null,keys.map(k=>p[k]));
 return keys.map(k=>'<div class="pairrow"><span class="mono">'+esc(k)+'</span>'+
  '<div class="bar"><i style="width:'+(100*p[k]/max).toFixed(1)+'%"></i></div>'+
  '<span class="num mono mut" style="text-align:right">'+p[k]+'</span></div>').join('')}
function render(){if(!S)return;
  /* Paint a card only when its HTML actually changed: rebuilding both
     account cards (SVG equity curve included) on every 1 s poll flashed
     the whole dashboard even when no number had moved. */
  for(const n of ['1','2']){const h=card(n),el=$id('acc'+n);
   if(el&&el._cardSig!==h){el._cardSig=h;el.innerHTML=h}}
  renderKpis(S);
  const sys=S.system||{};liveLink(sys);}
let REFRESHING=false;
async function refresh(){
 if(REFRESHING||document.hidden)return;
 REFRESHING=true;
 try{S=await api('/api/dashboard',{poll:1});render()}
 catch(e){linkOffline();
  // first load failed: show why - later failures keep the last good render
  const kp=$id('kpiGrid');
  if(kp&&kp.children.length===0)
   kp.innerHTML='<div class="err">dashboard offline - '+esc(e.message)+
    ' - retrying every second</div>'}
 finally{REFRESHING=false}}
pollLoop(refresh,1000);
"""

def render_dashboard() -> str:
    return _render_page(DASHBOARD_TMPL, css=CSS, js=DASHBOARD_JS)

PANEL_TMPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, user-scalable=no, viewport-fit=cover">
<title>MT5 TERMINAL - PANEL</title>
<style>{{ css|safe }}</style></head>
<body class="no-zoom macc1">
<div class="layout">
  <aside class="sidebar">
    <div class="sb-brand"><div class="logo"></div>MT5<b>//</b>TERM</div>
    <div class="sb-sub">trading terminal</div>
    <div class="sb-section">Workspace</div>
    <a class="sb-item" href="/"><span class="ic">◈</span>Dashboard</a>
    <a class="sb-item" href="/accounts"><span class="ic">◫</span>Accounts</a>
    <a class="sb-item on" href="/panel"><span class="ic">▣</span>Trading Panel</a>
    <a class="sb-item" href="/scheduled"><span class="ic">◇</span>Scheduled Trades</a>
    <a class="sb-item" href="/charts"><span class="ic">▤</span>Charts</a>
    <a class="sb-item" href="/factory"><span class="ic">◈</span>Factory</a>
    <div class="sb-foot">SPOTDUMP EA · v2</div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div>
        <div class="page-title">TRADING PANEL</div>
        <div class="page-sub">one-click execution · 0.6 s refresh</div>
      </div>
      <div class="spacer"></div>
      <div class="status-pill" id="sysPill"><span class="dot" id="sysdot"></span>
        <span id="sysLbl"></span></div>
      <div id="clock" class="mono"></div>
    </header>
    <div class="maccbar" id="maccBar" role="tablist" aria-label="account">
      <button class="macc on" id="maccTab1" type="button" role="tab"
        aria-selected="true" onclick="setMobileAcc(1)">ACCOUNT 1
        <b id="maccBal1">-</b></button>
      <button class="macc" id="maccTab2" type="button" role="tab"
        aria-selected="false" onclick="setMobileAcc(2)">ACCOUNT 2
        <b id="maccBal2">-</b></button>
    </div>
    <div class="wrap">
      <div class="closebar"><button class="btn close-main" id="closeAllTopBtn"
        onclick="closeAllBoth(this)"
        title="close every position AND delete every stop/limit order (incl. StopExe straddles) on ALL accounts at once">✕ CLOSE</button></div>
      <div class="grid accounts">
        <section class="panel acc" id="acc1"></section>
        <section class="panel acc" id="acc2"></section>
      </div>
      <section class="panel" id="allPosCard">
        <div class="sect"><h4>Open positions · both accounts</h4>
          <div class="right">
            <span class="chip">POSITIONS <b id="allPosCnt">0</b></span>
            <span class="chip">P/L <b id="allPosPl">-</b></span>
          </div></div>
        <div class="tblwrap" id="allPos"><div class="empty">no open positions</div></div>
      </section>
    </div>
  </main>
</div>
<div class="mtradebar" id="mTradeBar" aria-label="quick execution">
  <div class="mtb-info"><b id="mtbSym">-</b><span id="mtbLot">-</span></div>
  <button class="mtb-btn mtb-sell off" id="mtbSellBtn" type="button" disabled
    onclick="mobileTrade('SELL')">SELL<span id="mtbSellPx">-</span></button>
  <button class="mtb-btn mtb-buy off" id="mtbBuyBtn" type="button" disabled
    onclick="mobileTrade('BUY')">BUY<span id="mtbBuyPx">-</span></button>
</div>
<div class="modal-bg" id="modalBg">
  <div class="modal" id="modalBody"></div>
</div>
<div class="news-bg" id="newsBg">
  <section class="news-panel" id="newsBody">
    <div class="news-head">
      <div class="title">NEWS TRADER</div>
      <div class="sub" id="newsSrc">calendar</div>
      <div style="flex:1"></div>
      <button class="news-closer on" id="newsCloserBtn" aria-pressed="true"
        onclick="newsToggleCloser()"
        title="always ON for news trades - every position on the account is closed and verified flat at the plan's close offset after the release">
        <span class="knob"></span><span>CLOSER <b id="newsCloserLbl">ON</b></span></button>
      <button class="news-x" onclick="closeNews()" title="decline / close">✕</button>
    </div>
    <div class="news-bar">
      <button class="chip filter on" id="newsHighChip" onclick="newsToggleHigh()">
        HIGH IMPACT ONLY</button>
      <span class="chip">WEEK <b id="newsCount">0</b></span>
      <span class="chip">NOW <b id="newsNow">-</b></span>
      <span class="chip">WINDOW <b id="newsWin">T-5s → T+21s</b></span>
      <div class="spacer"></div>
      <span class="chip" id="newsPos">-</span>
    </div>
    <div class="news-slide">
      <button class="news-nav" id="newsPrev" onclick="newsSlide(-1)"
        title="earlier event">&lt;</button>
      <div class="news-card" id="newsCard">
        <div class="empty">loading the calendar...</div></div>
      <button class="news-nav" id="newsNext" onclick="newsSlide(1)"
        title="later event">&gt;</button>
    </div>
    <div class="news-controls" id="newsControls"></div>
    <div class="news-quote" id="newsQuote"></div>
    <div class="news-plans" id="newsPlans"></div>
    <div class="news-foot">
      <button class="tbtn news-decline" onclick="newsDecline()">DECLINE</button>
      <button class="tbtn news-trade" id="newsTradeBtn" onclick="newsTrade()">TRADE</button>
    </div>
  </section>
</div>
<div class="toast" id="toast"></div>
<script>{{ js|safe }}</script>
</body></html>"""

PANEL_JS = COMMON_JS + """
let P=null,SCH=null,BUILT=false,MODAL_ACC=null,INFLIGHT={},ENG=null,ENGOPS=null;
let MACC=1;
function num(v){return (v===null||v===undefined||isNaN(+v))?0:+v}
function setBusy(n,busy){
 for(const b of document.querySelectorAll('#acc'+n+' .tbtn'))
  b.disabled=busy||b.classList.contains('off');
 if(+n===MACC){
  if(busy)for(const id of ['mtbSellBtn','mtbBuyBtn']){
   const b=$id(id);if(b){b.disabled=true;b.classList.add('off')}}
  else mobileSync(n)}}
/* ---------- phone account switch + execution dock ----------
   The DOM for both account cards is built and refreshed exactly as on the
   desktop; CSS simply hides the inactive card below 900 px.  The dock
   mirrors the selected card's symbol, lot and live bid/ask, and routes
   taps through the same doTrade() path (including its in-flight guard). */
function mobileSync(n,canTrade){
 if(+n!==MACC)return;
 const symEl=$id('sym'+n),lotEl=$id('lot'+n);
 const sym=symEl?String(symEl.value||''):'';
 const lot=lotEl?parseFloat(lotEl.value):0;
 const ms=$id('mtbSym');if(ms)ms.textContent=sym||'-';
 const ml=$id('mtbLot');
 if(ml)ml.textContent=(lot>0?lot.toFixed(2):'-')+' LOT';
 const spx=$id('sellpx'+n),apx=$id('buypx'+n);
 const fx=$id('mtbSellPx'),fa=$id('mtbBuyPx');
 if(fx)fx.textContent=spx?spx.textContent:'-';
 if(fa)fa.textContent=apx?apx.textContent:'-';
 if(canTrade===undefined){
  const buy=$id('buybtn'+n);
  canTrade=!!buy&&!buy.classList.contains('off')}
 for(const id of ['mtbSellBtn','mtbBuyBtn']){
  const b=$id(id);if(b){b.classList.toggle('off',!canTrade);b.disabled=!canTrade}}}
function setMobileAcc(n,keepScroll){
 const pick=(+n===2)?2:1;
 if(pick===MACC&&!keepScroll)return;   /* already shown: nothing to repaint */
 MACC=pick;
 document.body.classList.toggle('macc1',MACC===1);
 document.body.classList.toggle('macc2',MACC===2);
 for(const i of [1,2]){
  const b=$id('maccTab'+i);
  if(b){b.classList.toggle('on',i===MACC);
   b.setAttribute('aria-selected',i===MACC?'true':'false')}}
 if(!keepScroll)window.scrollTo(0,0);
 mobileSync(MACC);
 /* the revealed card is painted by the next poll (see updAcc), so paint it
    here from the data already in hand - the switch shows live numbers in the
    same frame instead of sitting on the previous account's values */
 if(P)updAcc(String(MACC))}
function mobileTrade(side){doTrade(MACC,side)}
/* the on-screen keyboard must not squeeze the dock over the lot/symbol
   fields being edited */
function hhmmss(h,m,s){return String(h).padStart(2,'0')+':'+String(m).padStart(2,'0')+':'+String(s).padStart(2,'0')}
/* Schedules are stored and fired in UTC.  The panel used to render bare
   H:M:S with no zone, so an operator in UTC+3 who scheduled 14:30 saw the
   order fire at 17:30 local.  CLOCK is fetched once and used to label the
   fields and show the local equivalent. */
let CLOCK=null;
fetch('/api/clock').then(r=>r.json()).then(j=>{if(j&&j.ok)CLOCK=j}).catch(()=>{});
function tzTag(){return '<span class="mut" style="font-weight:400">UTC</span>'}
function tzOff(){return CLOCK?CLOCK.utc_offset_minutes:-new Date().getTimezoneOffset()}
function tzHint(){const m=tzOff();if(!m)return 'times are UTC · fires ONCE at exec time, auto-closes at close time';
 const sg=m<0?'-':'+',a=Math.abs(m),hh=String(Math.floor(a/60)).padStart(2,'0'),mm=String(a%60).padStart(2,'0');
 return 'times are UTC - your clock is UTC'+sg+hh+':'+mm+', so 00:00 here = '+utcToLocal(0,0,0)+' local'}
function utcToLocal(h,m,s){const t=(h*3600+m*60+s+tzOff()*60+86400*2)%86400;
 return String(Math.floor(t/3600)).padStart(2,'0')+':'+String(Math.floor(t%3600/60)).padStart(2,'0')+
        ':'+String(t%60).padStart(2,'0')}
function optRange(a,b,sel){let o='';for(let i=a;i<=b;i++){o+='<option value="'+i+'"'+
 (i==sel?' selected':'')+'>'+String(i).padStart(2,'0')+'</option>'}return o}
function buildPanel(n){
 $id('acc'+n).innerHTML=
 '<div class="acc-head">'+
  '<span class="dot off" id="live'+n+'"></span>'+
  '<span class="name">ACCOUNT '+n+'</span>'+
  '<span class="sub mono" id="login'+n+'">-</span>'+
  '<span class="sub" id="server'+n+'">-</span>'+
  '<span class="sub" id="broker'+n+'">-</span>'+
  '<span class="sub"><button class="btn mini danger" onclick="restartTerm('+n+')">RESTART</button></span>'+
  '<span class="sub"><button class="btn mini stop" id="stopBtn'+n+'" onclick="openStopModal('+n+')"'+
  ' title="move the stop loss on EVERY open position and resting stop/limit order of this account - one level per pair, all at once">STOP</button></span>'+
  '<span class="sub"><button class="btn mini tp" id="tpBtn'+n+'" onclick="openTpModal('+n+')"'+
  ' title="move the take profit on EVERY open position and resting stop/limit order of this account - one level per pair, all at once">TP</button></span>'+
  '<span class="spacer"></span><span class="sub mono" id="cur'+n+'"></span>'+
  (String(n)==='1'?'':'<button class="btn close-top danger" id="closeTopBtn'+n+'" onclick="closeAll('+n+',this)"'+
  ' title="close every position on account '+n+'">✕ CLOSE</button>')+'</div>'+
 '<div style="padding:13px 13px 0"><div class="chips" id="spread'+n+'"></div></div>'+
 '<div style="padding:13px"><div class="kv">'+
  kv('Balance','id:bal'+n)+kv('Equity','id:eq'+n)+kv('Floating P/L','id:pl'+n)+
  kv('Margin','id:mg'+n)+kv('Free margin','id:mgf'+n)+kv('Margin level','id:mgl'+n)+
  kv('Leverage','id:lev'+n)+kv('Open positions','id:np'+n)+
 '</div></div>'+
 '<div class="sect"><h4>One click trading</h4>'+
  '<div class="right"><span class="chip">SPREAD <b id="tspr'+n+'">-</b></span></div></div>'+
 '<div class="body">'+
  '<div class="frow" style="margin-bottom:10px">'+
   '<div class="fgroup" style="grid-column:span 2"><label>Symbol · search the broker feed</label>'+
    '<div class="symsearch"><input type="text" id="symsearch'+n+'" placeholder="type to filter - e.g. XAU, EUR..." autocomplete="off" oninput="symSearch(\\'sym'+n+'\\',\\'symhits'+n+'\\',\\'symsearch'+n+'\\')"></div>'+
    '<div class="symlist" id="symhits'+n+'"></div>'+
    '<select id="sym'+n+'"></select></div>'+
   '<div class="fgroup" style="grid-column:span 2"><label>Gold quotes · click to select</label>'+
    '<div class="chiprow" id="goldchips'+n+'"></div></div>'+
   '<div class="fgroup"><label>Lot</label>'+
    '<div class="lotrow"><button type="button" onclick="stepLot('+n+',-0.01)">-</button>'+
    '<input id="lot'+n+'" type="number" step="0.01" min="0.01" value="0.01" '+
    'oninput="markChip('+n+');mobileSync('+n+')">'+
    '<button type="button" onclick="stepLot('+n+',0.01)">+</button></div></div>'+
   '<div class="fgroup"><label>Orders</label>'+
    '<div class="lotrow"><button type="button" onclick="stepOrd('+n+',-1)">-</button>'+
    '<input id="ordn'+n+'" type="number" step="1" min="1" max="50" value="1">'+
    '<button type="button" onclick="stepOrd('+n+',1)">+</button></div></div>'+
  '</div>'+
  '<div class="chiprow" id="lchips'+n+'"></div>'+
  '<div class="chiprow" id="ochips'+n+'"></div>'+
  '<div class="tradebtns" style="margin-top:12px">'+
   '<button class="tbtn tsell off" id="sellbtn'+n+'" disabled onclick="doTrade('+n+',\\'SELL\\')"><span class="lbl">SELL</span><span class="px" id="sellpx'+n+'">-</span></button>'+
   '<button class="tbtn tbuy off" id="buybtn'+n+'" disabled onclick="doTrade('+n+',\\'BUY\\')"><span class="lbl">BUY</span><span class="px" id="buypx'+n+'">-</span></button>'+
  '</div>'+
  '<div class="feedback" id="fb'+n+'">market execution via bridge</div>'+
  '<div class="order-wrap" style="gap:8px;flex-wrap:wrap">'+
   '<button class="btn order-mini" id="ordBtn'+n+'" '+
    'onclick="asmrPop(this);openOrderModal('+n+')">◌ ORDER</button>'+
   '<button class="btn order-mini" onclick="asmrPop(this);openSchedModal('+n+')">◇ SCHEDULE</button>'+
   '<button class="btn order-mini" onclick="asmrPop(this);stexJump('+n+')">STOPEXE ↓</button>'+
   '<button class="btn order-mini news" id="newsBtn'+n+'" onclick="asmrPop(this);openNews('+n+')"'+
   ' title="upcoming news - slide the week, open market BUY/SELL or full margin 5 s before the release">◈ NEWS</button></div>'+
  '</div>'+
  '<div class="sect"><h4>StopExe · straddle stops</h4>'+
   '<div class="right"><span class="chip">BRACKET <b id="stexbr'+n+'">±0.5 pips</b></span></div></div>'+
  '<div class="body" id="stexbody'+n+'">'+
   '<div class="fgroup"><label>Search pair · broker feed</label>'+
    '<div class="symsearch"><input type="text" id="stexsearch'+n+'" placeholder="type XAU, EUR, GBP... (live quotes only)" autocomplete="off" oninput="stexFilter('+n+')"></div>'+
    '<div class="symlist" id="stexlist'+n+'"></div></div>'+
   '<div class="stex-live"><span class="chip">PAIR <b id="stexsym'+n+'">-</b></span>'+
    '<span class="chip">BID <b id="stexbid'+n+'">-</b></span>'+
    '<span class="chip">ASK <b id="stexask'+n+'">-</b></span>'+
    '<span class="chip">SPREAD <b id="stexspread'+n+'">-</b></span></div>'+
   '<div class="stex-bracket">'+     '<div><div class="k" id="stexbuyk'+n+'">Buy stop · ask + 0.5 pips</div><div class="v buy" id="stexbuy'+n+'">-</div>'+
     '<div class="mut" style="font-size:11px;margin-top:2px">SL <span class="mono" id="stexbuysl'+n+'">-</span> · <span id="stexbuyslp'+n+'">0.5</span> pips</div></div>'+
    '<div><div class="k" id="stexsellk'+n+'">Sell stop · bid - 0.5 pips</div><div class="v sell" id="stexsell'+n+'">-</div>'+
     '<div class="mut" style="font-size:11px;margin-top:2px">SL <span class="mono" id="stexsellsl'+n+'">-</span> · <span id="stexsellslp'+n+'">0.5</span> pips</div></div>'+
   '</div>'+
   '<div class="frow" style="margin-bottom:10px">'+
    '<div class="fgroup"><label>Lot (each leg)</label>'+
     '<div class="lotrow"><button type="button" onclick="stexStepLot('+n+',-0.01)">-</button>'+
     '<input id="stexlot'+n+'" type="number" step="0.01" min="0.01" value="0.01">'+
     '<button type="button" onclick="stexStepLot('+n+',0.01)">+</button></div></div>'+
    '<div class="fgroup"><label>Bracket</label>'+
'<select id="stexpips'+n+'" onchange="stexPreview('+n+',true)">'+
       '<option value="0.5" selected>±0.5 pips (1 total)</option>'+
       '<option value="1">±1 pip (2 total)</option>'+
       '<option value="2">±2 pips (4 total)</option>'+
       '<option value="5">±5 pips (10 total)</option></select></div>'+
    '<div class="fgroup"><label>SL spread cushion</label>'+
     '<input class="stex-spr" id="stexspr'+n+'" type="number" step="0.1" min="0" max="100" value="0" '+
      'onchange="stexPreview('+n+',true)" title="extra pips added past the live bid/ask spread to the SL floor"></div>'+
   '</div>'+
   '<div class="tradebtns" style="margin-top:2px">'+
    '<button class="tbtn stex" id="stexbtn'+n+'" onclick="doStopexe('+n+')">EXECUTE STOPEXE</button>'+
   '</div>'+
   '<div class="feedback" id="stexfb'+n+'">straddle: buy stop + sell stop around the live price · each leg carries a 0.5-pip SL, floored just beyond the live spread</div>'+
  '</div>'+
  '<div class="sect"><h4>Open positions</h4><div class="right">'+
   '<span class="chip">P/L <b id="pospl'+n+'">-</b></span></div></div>'+
   '<div class="tblwrap" id="pos'+n+'"><div class="empty">no open positions</div></div>'+
  '<div class="sect"><h4>Pending orders · stop / limit</h4><div class="right">'+
   '<span class="chip">ORDERS <b id="pendcnt'+n+'">0</b></span>'+
   '<button class="btn mini danger" onclick="closeAll('+n+',null)">✕ CLOSE ALL</button></div></div>'+
   '<div class="tblwrap" id="pend'+n+'"><div class="empty">no pending orders</div></div>'+
 '<div class="sect"><h4>Scheduled trades</h4><div class="right">'+
  '<span class="chip">ACTIVE <b id="schcnt'+n+'">0</b></span>'+
  '<button class="btn mini blue" onclick="openSchedModal('+n+')">+ SCHEDULE</button></div></div>'+
  '<div class="body mut" style="font-size:11px">see the <a href="/scheduled" '+
  'style="color:var(--blue)">Scheduled Trades</a> page for the list & fired log</div>'}
function kv(k,ref){return '<div><div class="k">'+k+'</div><div class="v sm" id="'+ref.split(':')[1]+'">-</div></div>'}
function buildGoldChips(){
 /* USD gold only, straight from the live feed, rebuilt only when the SET of
    quoteable names changes (the old code re-created every button on every
    600 ms poll - pure DOM churn under the operator's finger). */
 const spots=(P&&P.spots)||{};
 for(const n of ['1','2']){
  const box=$id('goldchips'+n);
  if(!box)continue;
  const available=execSymbols(Object.keys(spots).filter(isUsdGold));
  const sig=available.join('|');
  if(box._goldSig!==sig){
   box._goldSig=sig;
   if(!available.length){box.innerHTML='<span class="mut" style="font-size:11px">no XAUUSD quote live</span>';continue}
   box.innerHTML='';
   available.forEach(v=>{
    const b=document.createElement('button');
    b.type='button';b.className='lchip';
    b.innerHTML='<span class="mono">'+esc(v)+'</span>';
    b.onclick=function(){setSym(n,v)};
    box.appendChild(b);
   });
  }
  const cur=($id('sym'+n)||{}).value||'';
  for(const b of box.querySelectorAll('.lchip'))
   b.className='lchip'+(b.textContent===cur?' on':'');
 }
}
function fillSymbols(){
 /* QUOTED symbols first.  The probe catalogue (spreads) also lists symbols
    the broker has DISABLED - HFM quotes the unsuffixed names in its list but
    only trades XAUUSDc / XAUUSD247c - and defaulting the picker to one of
    those left SELL/BUY grey forever because it never has a tick.  The
    catalogue is only used while nothing is quoting. */
 const acc1=(((P||{}).accounts||{})['1']||{});
 const quoted=Object.keys((P||{}).spots||{});
 /* USD gold first, cross-currency gold (XAUEUR...) never offered */
 const keys=execSymbols(quoted.length?quoted:Object.keys(acc1.spreads||{}));
 const gold=keys.filter(isUsdGold)[0]||'';
 /* Rebuild only when the symbol list itself changed.  This ran on every
    600 ms poll and re-created ~90 <option>s in each picker, which threw
    away the open dropdown under the operator's finger. */
 const sig=keys.join(',');
 for(const n of ['1','2']){const sel=$id('sym'+n),sp=$id('sp'+n);
  if(sel&&sp&&sel._symSig===sig&&sp._symSig===sig)continue;
  for(const el of [sel,sp]){if(!el)continue;const cur=el.value;
   el.innerHTML=(cur&&!keys.includes(cur)?'<option>'+esc(cur)+'</option>':'')+
    keys.map(k=>'<option'+(k==cur?' selected':'')+'>'+k+'</option>').join('');
   /* A pick that is not in the quoted universe can never execute here, so
      heal it to the live gold (XAUUSDc/.Z/247), then to the first symbol. */
   if(!cur || !keys.includes(cur))el.value=gold||keys[0]||'';
   else el.value=cur;
   el._symSig=sig}
  /* keep an active manual-execution search applied across feed refreshes */
  const q=($id('symsearch'+n)||{}).value;
  if(q)filterSelect('sym'+n,q)}}
function stepLot(n,d){const el=$id('lot'+n);
 let v=Math.max(0.01,(parseFloat(el.value)||0.01)+d);el.value=v.toFixed(2);
 markChip(n);mobileSync(n)}
function setSym(n,sym){$id('sym'+n).value=sym;$id('symsearch'+n).value=sym;
 fillSymbols();mobileSync(n)}
function setLot(n,v){$id('lot'+n).value=v.toFixed(2);markChip(n);mobileSync(n)}
function markChip(n){const v=(parseFloat($id('lot'+n).value)||0).toFixed(2);
 for(const c of document.querySelectorAll('#lchips'+n+' .lchip'))
  c.className='lchip'+(c.textContent==v?' on':'')}
function stepOrd(n,d){const el=$id('ordn'+n);if(!el)return;
 let v=Math.max(1,Math.min(50,(parseInt(el.value,10)||1)+d));el.value=v;markOrdChip(n)}
function setOrd(n,v){$id('ordn'+n).value=Math.max(1,Math.min(50,v|0||1));markOrdChip(n)}
function markOrdChip(n){const v=String(parseInt(($id('ordn'+n)||{}).value,10)||1);
 for(const c of document.querySelectorAll('#ochips'+n+' .lchip'))
  c.className='lchip'+(c.textContent==v?' on':'')}
function ordCount(n){const el=$id('ordn'+n);if(!el)return 1;
 const v=parseInt(el.value,10);return (v>=1&&v<=50)?v:1}
async function doTrade(n,side){
 if(INFLIGHT['t'+n])return;                    // one click = one order
 const symEl=$id('sym'+n),lotEl=$id('lot'+n),fb=$id('fb'+n);
 if(!symEl||!lotEl||!fb)return;                // panel not built yet
 const sym=(symEl.value||'').trim();   // case-sensitive MT5 symbol name
 const lot=parseFloat(lotEl.value);
 const cnt=ordCount(n);
 if(!sym){fb.className='feedback err';fb.textContent='no symbol - waiting for the feed';return}
 if(!(lot>0)){fb.className='feedback err';fb.textContent='lot must be greater than 0';return}
 INFLIGHT['t'+n]=true;setBusy(n,true);
 fb.className='feedback';fb.textContent=side+' '+sym+' '+lot+(cnt>1?' x'+cnt:'')+' ... sending';
 const t0=performance.now();
 try{const j=await post('/api/trade',{account:+n,symbol:sym,side:side,lot:lot,n:cnt});
  const ms=Math.round(performance.now()-t0);
  const got=(j.n||j.ok||1), tk=j.tickets||(j.ticket?[j.ticket]:[]);
  const sent=String(j.detail||'').trim()==='sent';
  fb.className='feedback ok';
  fb.textContent=(sent?'SENT ':'FILLED ')+(got>1?got+'/'+cnt+' ':'')+
   (sent?'':'@ '+j.price+' ')+'('+ms+' ms)';
  toast(side+' '+sym+' '+lot+(cnt>1?' x'+cnt:'')+
   (sent?' sent':' filled @ '+j.price)+
   (tk.length>1?' ('+tk.length+' tickets)':'')+' in '+ms+' ms',true);
  refresh()}
 catch(e){fb.className='feedback err';
  fb.textContent='REJECTED: '+e.message;toast(e.message,false)}
 finally{delete INFLIGHT['t'+n];setBusy(n,false)}}
async function closePos(n,ticket){
 if(INFLIGHT['c'+ticket])return;INFLIGHT['c'+ticket]=true;
 try{const j=await post('/api/close',{account:+n,ticket:String(ticket)});
  toast('closed #'+ticket+' - '+(j.detail||'ok'),true);refresh()}
 catch(e){toast(e.message,false)}
 finally{delete INFLIGHT['c'+ticket]}}
async function closeAll(n,el){
 if(INFLIGHT['ca'+n])return;INFLIGHT['ca'+n]=true;
 const b=el||$id('closeTopBtn'+n)||(String(n)==='1'?$id('closeMainBtn1'):null);
 if(b){b.disabled=true;if(b.classList)b.classList.remove('pop');}
 try{const j=await post('/api/close',{account:+n,symbol:'ALL'});
  toast(j.detail||'close all sent',j.ok);refresh()}
 catch(e){toast(e.message,false)}
 finally{delete INFLIGHT['ca'+n];if(b)b.disabled=false}}
/* the red CLOSE bar above the panels: closes everything on BOTH
   terminals at once via close.py (one thread per terminal - wall time
   is the slowest terminal, not the sum). Fast: instant ASMR tap + pop,
   immediate "closing..." toast, no artificial waits. */
async function closeAllBoth(el){
 if(INFLIGHT['caall'])return;INFLIGHT['caall']=true;
  const b=el||$id('closeAllTopBtn');if(b){b.disabled=true;asmrPop(b)}
  toast('closing ALL (both accounts)...',true);
  try{const j=await post('/api/close-all',{symbol:'ALL'});
   toast((j.detail||'close-all sent')+'  -  '+(j.wall_ms||0)+' ms wall',true);refresh()}
 catch(e){toast('CLOSE ALL: '+e.message,false)}
 finally{INFLIGHT['caall']=false;if(b)b.disabled=false}}
/* ---------- STOP · per-account stop-loss fan-out ----------
   The STOP button in each account header opens this section: the
   account's open positions are grouped by pair and each pair takes its
   own level - an EXACT PRICE in the quote's own digits (XAUUSD 4050,
   USDJPY 156.250) or a distance in PIPS from the CURRENT price (BUY:
   that many pips below the live bid, SELL: above the live ask).
   APPLY sends ONE request; the server writes one SLPOS per position in
   a single batch, so every position of the account is re-stopped in one
   terminal drain.  A level on the wrong side of the live price is
   refused - never flipped - and a level inside the broker's minimum
   distance is widened to it and reported as such. */
let STOPM={acc:1,syms:[],busy:false,timer:null,ts:0};
/* only the four stop/limit types can be re-leveled (a stop-limit order
   needs its own stoplimit price to modify, so it is left alone) */
function pendSide(t){t=String(t||'').toUpperCase();
 return (t==='BUY LIMIT'||t==='BUY STOP')?'BUY':
  ((t==='SELL LIMIT'||t==='SELL STOP')?'SELL':'')}
/* pips are measured from the live price on an open position, and from the
   order's own price on a resting stop/limit order (that is where it fills
   and what the broker validates its levels against) */
function pipLabel(s){return s.pend?(s.pos?'PIPS FROM LIVE/ORDER':'PIPS FROM ORDER'):'PIPS FROM LIVE'}
/* positions AND resting stop/limit orders grouped by pair: STOP/TP write
   one level per pair to every open position and every order of that pair */
function stopGroups(n){
 const a=((P||{}).accounts||{})[n]||{};
 const g={};
 for(const p of (a.positions||[])){const s=String(p.symbol||'');
  (g[s]=g[s]||[]).push({symbol:s,side:String(p.side||'').toUpperCase(),
   sl:p.sl,tp:p.tp,kind:'position'})}
 for(const o of (a.pendings||[])){const sd=pendSide(o.type);if(!sd)continue;
  const s=String(o.symbol||'');
  (g[s]=g[s]||[]).push({symbol:s,side:sd,
   sl:o.sl,tp:o.tp,kind:'pending',type:String(o.type||'')})}
 return g}
function stopQuote(sym){const r=spotRow(sym);if(!r)return null;
 return {bid:String(r[0]),ask:String(r[1]||r[0])}}
function stopDigits(sym){
 const q=stopQuote(sym);const b=q?q.bid:'';
 return b.indexOf('.')>=0?b.split('.')[1].length:2}
function stopBuild(n){
 const g=stopGroups(n);
 STOPM={acc:+n,busy:false,timer:null,ts:0,
  syms:Object.keys(g).sort().map(sym=>{
   const rows=g[sym];
   const side=(x)=>rows.filter(p=>String(p.side).toUpperCase()===x).length;
   const sls=[...new Set(rows.map(p=>String(p.sl==null?'':p.sl).trim())
    .filter(v=>v!==''&&+v>0))];
   const pos=rows.filter(p=>p.kind!=='pending').length;
   return {symbol:sym,count:rows.length,pos:pos,pend:rows.length-pos,
    buy:side('BUY'),sell:side('SELL'),
    slNow:sls.length===1?sls[0]:(sls.length?'mixed':'-'),
    mode:'pips',pips:10,whole:'',frac:''}})}
 return STOPM.syms.length}
function stopInputHTML(n,i){const s=STOPM.syms[i];if(!s)return '';
 if(s.mode==='pips')
  return '<div class="stopinput">'+
   '<input type="number" id="stopPips'+n+'_'+i+'" step="0.1" min="0.1" value="'+s.pips+'" oninput="stopPipsIn('+n+','+i+',this.value)">'+
   '<span class="u">'+pipLabel(s)+'</span>'+
   [5,10,20,50].map(v=>'<button class="lchip'+(+s.pips===v?' on':'')+'"'+
    ' onclick="stopSetPips('+n+','+i+','+v+')">'+v+'</button>').join('')+
   '</div>';
 const q=stopQuote(s.symbol);
 return '<div class="stopinput">'+
  '<input type="number" id="stopWhole'+n+'_'+i+'" step="1" min="0" inputmode="numeric" placeholder="'+(q?esc(q.bid):'4050')+'" value="'+esc(s.whole)+'" oninput="stopWholeIn('+n+','+i+',this.value)">'+
  '<span class="u">.</span>'+
  '<input type="text" id="stopFrac'+n+'_'+i+'" inputmode="numeric" autocomplete="off" placeholder="digits" value="'+esc(s.frac)+'" oninput="stopFracIn('+n+','+i+',this.value)">'+
  '<span class="u">EXACT PRICE</span></div>'}
function stopModalHTML(n){
 if(!STOPM.syms.length)
  return '<div class="modal-head"><h3>STOP · account '+n+'</h3>'+
   '<button class="closex" onclick="closeModal()">×</button></div>'+
   '<div class="stopempty">no open positions or pending orders on account '+n+' - there is nothing to stop</div>'+
   '<div class="secthint">STOP moves the stop loss of EXISTING positions and resting stop/limit orders; open or place a trade first</div>';
 const total=STOPM.syms.reduce((a,s)=>a+s.count,0);
 return '<div class="modal-head"><h3>STOP · account '+n+'</h3>'+
  '<button class="closex" onclick="closeModal()">×</button></div>'+
  '<div class="secthint">one level per pair · written to every open position and resting stop/limit order of that pair at once ('+total+' item'+(total===1?'':'s')+' on this account) · pips run from the live price on positions and from the order price on resting orders</div>'+
  STOPM.syms.map((s,i)=>{
   const q=stopQuote(s.symbol);
   return '<div class="stopgrp">'+
    '<div class="stopgrp-head">'+
     '<span class="sym">'+esc(s.symbol)+'</span>'+
     (s.pos?'<span class="chip">'+s.pos+' POS</span>':'')+
     (s.pend?'<span class="chip">'+s.pend+' PEND</span>':'')+
     (s.buy?'<span class="chip">'+s.buy+' BUY</span>':'')+
     (s.sell?'<span class="chip">'+s.sell+' SELL</span>':'')+
     '<span class="chip">SL NOW <b>'+esc(s.slNow)+'</b></span>'+
     '<span class="spacer"></span>'+
     '<span class="mut mono">'+(q?'bid '+esc(q.bid)+' · ask '+esc(q.ask):'no live quote')+'</span>'+
    '</div>'+
    '<div class="stopbody">'+
     '<div class="stopmode">'+
      '<button class="lchip'+(s.mode==='pips'?' on':'')+'" id="stopMp'+n+'_'+i+'" onclick="stopMode('+n+','+i+',0)">PIPS</button>'+
      '<button class="lchip'+(s.mode==='price'?' on':'')+'" id="stopMx'+n+'_'+i+'" onclick="stopMode('+n+','+i+',1)">EXACT PRICE</button>'+
     '</div>'+
     '<div id="stopInp'+n+'_'+i+'">'+stopInputHTML(n,i)+'</div>'+
    '</div>'+
    '<div class="stopnow" id="stopPrev'+n+'_'+i+'">…</div></div>';}).join('')+
  '<div style="margin-top:14px;display:flex;gap:10px;align-items:center;justify-content:center;flex-wrap:wrap">'+
   '<button class="btn order-mini" id="stopApply'+n+'" onclick="stopApply('+n+')">STOP ALL '+total+' LEVEL'+(total===1?'':'S')+'</button>'+
   '<span class="feedback" style="margin:0" id="stopFb'+n+'">nothing is sent until you press STOP ALL</span>'+
  '</div>'}
function openStopModal(n){
 MODAL_ACC=+n;stopBuild(n);
 $id('modalBody').innerHTML=stopModalHTML(n);
 $id('modalBg').classList.add('open');
 stopPreview(n,true)}
function stopMode(n,i,mode){
 const s=STOPM.syms[i];if(!s)return;
 const want=mode?'price':'pips';
 if(s.mode===want)return;
 s.mode=want;
 if(want==='price'&&String(s.whole).trim()===''){
  const q=stopQuote(s.symbol);
  if(q){const p=splitLevel(q.bid);s.whole=p[0];s.frac=p[1]}}
 const mp=$id('stopMp'+n+'_'+i),mx=$id('stopMx'+n+'_'+i);
 if(mp)mp.className='lchip'+(want==='pips'?' on':'');
 if(mx)mx.className='lchip'+(want==='price'?' on':'');
 const box=$id('stopInp'+n+'_'+i);if(box)box.innerHTML=stopInputHTML(n,i);
 stopPreview(n,true)}
function stopPipsIn(n,i,v){const s=STOPM.syms[i];if(s){s.pips=v;stopDirty(n)}}
function stopSetPips(n,i,v){const s=STOPM.syms[i];if(!s)return;s.pips=v;
 const el=$id('stopPips'+n+'_'+i);if(el)el.value=v;
 for(const c of document.querySelectorAll('#stopInp'+n+'_'+i+' .lchip'))
  c.className='lchip'+(+c.textContent===+v?' on':'');
 stopPreview(n,true)}
function stopWholeIn(n,i,v){const s=STOPM.syms[i];if(s){s.whole=String(v||'');stopDirty(n)}}
function stopFracIn(n,i,v){const s=STOPM.syms[i];if(s){s.frac=String(v||'').trim();stopDirty(n)}}
function stopDirty(n){if(STOPM.timer)clearTimeout(STOPM.timer);
 STOPM.timer=setTimeout(function(){stopPreview(n)},400)}
/* levels -> the {symbol:{mode,value}} map /api/stops takes; a missing or
   non-positive entry is an error for that pair, never a silent skip */
function stopSpecs(n){
 const out={};
 for(const s of STOPM.syms){
  if(s.mode==='pips'){
   const v=parseFloat(s.pips);
   if(!(v>0))return {specs:out,error:'pips must be greater than 0 on '+s.symbol};
   out[s.symbol]={mode:'pips',value:v};
  }else{
   const w=String(s.whole).trim(),f=String(s.frac).trim();
   if(w==='')return {specs:out,error:'enter a stop price for '+s.symbol};
   const v=parseFloat(w+(f!==''?'.'+f:''));
   if(!(v>0))return {specs:out,error:'bad stop price for '+s.symbol};
   out[s.symbol]={mode:'price',value:v}}
 }
 return {specs:out,error:''}}
function stopPaintPlan(n,j){
 const plan=j.plan||[];
 for(let i=0;i<STOPM.syms.length;i++){
  const s=STOPM.syms[i],el=$id('stopPrev'+n+'_'+i);if(!el)continue;
  const up=s.symbol.toUpperCase();
  const mine=plan.filter(p=>String(p.symbol).toUpperCase()===up);
  if(!mine.length){el.innerHTML='<span class="mut">nothing open or resting on this pair right now</span>';continue}
  let out='';
  for(const side of ['BUY','SELL']){
   const rows=mine.filter(p=>String(p.side).toUpperCase()===side&&p.ok);
   if(!rows.length)continue;
   const lv=rows[0].sl,dp=+rows[0].digits||2,pp=rows[0].pips;
   out+='<span class="side '+side+'">'+side+'</span> <span class="mono">'+
    rows.length+' × '+(lv==null?'-':fmt(lv,dp))+'</span>'+
    (pp==null?'':' <span class="mut">('+fmt(pp,1)+' pips)</span>')+' · '}
  const rest=mine.filter(p=>p.ok&&p.kind==='pending').length;
  if(rest)out+='<span class="mut">'+rest+' resting order'+(rest===1?'':'s')+'</span> · ';
  const bad=mine.filter(p=>!p.ok);
  if(bad.length)out+='<span class="down">'+bad.length+' rejected: '+
   esc(bad[0].error||'rejected')+'</span>';
  if(mine.some(p=>p.ok&&p.adjusted))out+=' <span class="mut">· widened to the broker minimum</span>';
  el.innerHTML=out||'<span class="mut">-</span>'}}
async function stopPreview(n,force){
 const my=++STOPM.ts;
 const st=stopSpecs(n),fb=$id('stopFb'+n);
 if(st.error){if(fb){fb.className='feedback err';fb.textContent=st.error};return}
 if(!Object.keys(st.specs).length)return;
 try{const j=await post('/api/stops',{account:+n,symbols:st.specs,dry_run:true});
  if(my!==STOPM.ts)return;                // stale reply after another edit
  stopPaintPlan(n,j);
  if(fb){fb.className='feedback';
   fb.textContent='preview only · '+(j.detail||'')+' · nothing sent yet'}}
 catch(e){if(my===STOPM.ts&&fb){fb.className='feedback err';fb.textContent=e.message}}}
async function stopApply(n){
 if(STOPM.busy)return;
 const st=stopSpecs(n),fb=$id('stopFb'+n);
 if(st.error){if(fb){fb.className='feedback err';fb.textContent=st.error};return}
 if(!Object.keys(st.specs).length)return;
 if(STOPM.timer){clearTimeout(STOPM.timer);STOPM.timer=null}
 STOPM.busy=true;
 const b=$id('stopApply'+n);if(b){b.disabled=true;asmrPop(b)}
 if(fb){fb.className='feedback';fb.textContent='STOP ALL to '+(ps.length||0)+' positions'}
 try{const j=await post('/api/stops',{account:+n,symbols:st.specs,dry_run:false});
  stopPaintPlan(n,j);
  if(fb){fb.className='feedback '+(j.failed?'err':'ok');
   fb.textContent=(j.detail||'done')+' · '+(j.wall_ms||0)+' ms wall'}
  toast('STOP account '+n+': '+(j.detail||'done'),!j.failed);refresh()}
 catch(e){if(fb){fb.className='feedback err';fb.textContent='REJECTED: '+e.message}
  toast('STOP: '+e.message,false)}
 finally{STOPM.busy=false;if(b)b.disabled=false}}
/* ---------- green TP: take profit on every open position ----------
   Mirror of the STOP section: one target per pair, written onto every
   open position of that pair in one TPPOS batch, leaving each stop
   untouched.  PIPS is a distance from the closing price (BUY above the
   live bid, SELL below the live ask) and EXACT PRICE is absolute in the
   quote's own digits.  A target on the wrong side of the live price is
   refused, never flipped; one inside the broker's minimum distance is
   widened and reported. */
let TPM={acc:1,syms:[],busy:false,timer:null,ts:0};
function tpBuild(n){
 const g=stopGroups(n);
 TPM={acc:+n,busy:false,timer:null,ts:0,
  syms:Object.keys(g).sort().map(sym=>{
   const rows=g[sym];
   const side=(x)=>rows.filter(p=>String(p.side).toUpperCase()===x).length;
   const tps=[...new Set(rows.map(p=>String(p.tp==null?'':p.tp).trim())
    .filter(v=>v!==''&&+v>0))];
   const pos=rows.filter(p=>p.kind!=='pending').length;
   return {symbol:sym,count:rows.length,pos:pos,pend:rows.length-pos,
    buy:side('BUY'),sell:side('SELL'),
    tpNow:tps.length===1?tps[0]:(tps.length?'mixed':'-'),
    mode:'pips',pips:10,whole:'',frac:''}})}
 return TPM.syms.length}
function tpInputHTML(n,i){const s=TPM.syms[i];if(!s)return '';
 if(s.mode==='pips')
  return '<div class="stopinput">'+
   '<input type="number" id="tpPips'+n+'_'+i+'" step="0.1" min="0.1" value="'+s.pips+'" oninput="tpPipsIn('+n+','+i+',this.value)">'+
   '<span class="u">'+pipLabel(s)+'</span>'+
   [5,10,20,50].map(v=>'<button class="lchip'+(+s.pips===v?' on':'')+'"'+
    ' onclick="tpSetPips('+n+','+i+','+v+')">'+v+'</button>').join('')+
   '</div>';
 const q=stopQuote(s.symbol);
 return '<div class="stopinput">'+
  '<input type="number" id="tpWhole'+n+'_'+i+'" step="1" min="0" inputmode="numeric" placeholder="'+(q?esc(q.bid):'4050')+'" value="'+esc(s.whole)+'" oninput="tpWholeIn('+n+','+i+',this.value)">'+
  '<span class="u">.</span>'+
  '<input type="text" id="tpFrac'+n+'_'+i+'" inputmode="numeric" autocomplete="off" placeholder="digits" value="'+esc(s.frac)+'" oninput="tpFracIn('+n+','+i+',this.value)">'+
  '<span class="u">EXACT PRICE</span></div>'}
function tpModalHTML(n){
 if(!TPM.syms.length)
  return '<div class="modal-head"><h3>TAKE PROFIT · account '+n+'</h3>'+
   '<button class="closex" onclick="closeModal()">×</button></div>'+
   '<div class="stopempty">no open positions or pending orders on account '+n+' - there is nothing to target</div>'+
   '<div class="secthint">TP moves the take profit of EXISTING positions and resting stop/limit orders; open or place a trade first</div>';
 const total=TPM.syms.reduce((a,s)=>a+s.count,0);
 return '<div class="modal-head"><h3>TAKE PROFIT · account '+n+'</h3>'+
  '<button class="closex" onclick="closeModal()">×</button></div>'+
  '<div class="secthint">one target per pair · written to every open position and resting stop/limit order of that pair at once ('+total+' item'+(total===1?'':'s')+') · stops are left untouched · pips run from the live price on positions and from the order price on resting orders</div>'+
  TPM.syms.map((s,i)=>{
   const q=stopQuote(s.symbol);
   return '<div class="stopgrp">'+
    '<div class="stopgrp-head">'+
     '<span class="sym">'+esc(s.symbol)+'</span>'+
     (s.pos?'<span class="chip">'+s.pos+' POS</span>':'')+
     (s.pend?'<span class="chip">'+s.pend+' PEND</span>':'')+
     (s.buy?'<span class="chip">'+s.buy+' BUY</span>':'')+
     (s.sell?'<span class="chip">'+s.sell+' SELL</span>':'')+
     '<span class="chip">TP NOW <b>'+esc(s.tpNow)+'</b></span>'+
     '<span class="spacer"></span>'+
     '<span class="mut mono">'+(q?'bid '+esc(q.bid)+' · ask '+esc(q.ask):'no live quote')+'</span>'+
    '</div>'+
    '<div class="stopbody">'+
     '<div class="stopmode">'+
      '<button class="lchip'+(s.mode==='pips'?' on':'')+'" id="tpMp'+n+'_'+i+'" onclick="tpMode('+n+','+i+',0)">PIPS</button>'+
      '<button class="lchip'+(s.mode==='price'?' on':'')+'" id="tpMx'+n+'_'+i+'" onclick="tpMode('+n+','+i+',1)">EXACT PRICE</button>'+
     '</div>'+
     '<div id="tpInp'+n+'_'+i+'">'+tpInputHTML(n,i)+'</div>'+
    '</div>'+
    '<div class="stopnow" id="tpPrev'+n+'_'+i+'">…</div></div>';}).join('')+
  '<div style="margin-top:14px;display:flex;gap:10px;align-items:center;justify-content:center;flex-wrap:wrap">'+
   '<button class="btn order-mini" id="tpApply'+n+'" onclick="tpApply('+n+')">TP ALL '+total+' LEVEL'+(total===1?'':'S')+'</button>'+
   '<span class="feedback" style="margin:0" id="tpFb'+n+'">nothing is sent until you press TP ALL</span>'+
  '</div>'}
function openTpModal(n){
 MODAL_ACC=+n;tpBuild(n);
 $id('modalBody').innerHTML=tpModalHTML(n);
 $id('modalBg').classList.add('open');
 tpPreview(n,true)}
function tpMode(n,i,mode){
 const s=TPM.syms[i];if(!s)return;
 const want=mode?'price':'pips';
 if(s.mode===want)return;
 s.mode=want;
 if(want==='price'&&String(s.whole).trim()===''){
  const q=stopQuote(s.symbol);
  if(q){const p=splitLevel(q.bid);s.whole=p[0];s.frac=p[1]}}
 const mp=$id('tpMp'+n+'_'+i),mx=$id('tpMx'+n+'_'+i);
 if(mp)mp.className='lchip'+(want==='pips'?' on':'');
 if(mx)mx.className='lchip'+(want==='price'?' on':'');
 const box=$id('tpInp'+n+'_'+i);if(box)box.innerHTML=tpInputHTML(n,i);
 tpPreview(n,true)}
function tpPipsIn(n,i,v){const s=TPM.syms[i];if(s){s.pips=v;tpDirty(n)}}
function tpSetPips(n,i,v){const s=TPM.syms[i];if(!s)return;s.pips=v;
 const el=$id('tpPips'+n+'_'+i);if(el)el.value=v;
 for(const c of document.querySelectorAll('#tpInp'+n+'_'+i+' .lchip'))
  c.className='lchip'+(+c.textContent===+v?' on':'');
 tpPreview(n,true)}
function tpWholeIn(n,i,v){const s=TPM.syms[i];if(s){s.whole=String(v||'');tpDirty(n)}}
function tpFracIn(n,i,v){const s=TPM.syms[i];if(s){s.frac=String(v||'').trim();tpDirty(n)}}
function tpDirty(n){if(TPM.timer)clearTimeout(TPM.timer);
 TPM.timer=setTimeout(function(){tpPreview(n)},400)}
/* target levels -> the {symbol:{mode,value}} map /api/tps takes; a
   missing or non-positive entry is an error for that pair, never a
   silent skip */
function tpSpecs(n){
 const out={};
 for(const s of TPM.syms){
  if(s.mode==='pips'){
   const v=parseFloat(s.pips);
   if(!(v>0))return {specs:out,error:'pips must be greater than 0 on '+s.symbol};
   out[s.symbol]={mode:'pips',value:v};
  }else{
   const w=String(s.whole).trim(),f=String(s.frac).trim();
   if(w==='')return {specs:out,error:'enter a target price for '+s.symbol};
   const v=parseFloat(w+(f!==''?'.'+f:''));
   if(!(v>0))return {specs:out,error:'bad target price for '+s.symbol};
   out[s.symbol]={mode:'price',value:v}}
 }
 return {specs:out,error:''}}
function tpPaintPlan(n,j){
 const plan=j.plan||[];
 for(let i=0;i<TPM.syms.length;i++){
  const s=TPM.syms[i],el=$id('tpPrev'+n+'_'+i);if(!el)continue;
  const up=s.symbol.toUpperCase();
  const mine=plan.filter(p=>String(p.symbol).toUpperCase()===up);
  if(!mine.length){el.innerHTML='<span class="mut">nothing open or resting on this pair right now</span>';continue}
  let out='';
  for(const side of ['BUY','SELL']){
   const rows=mine.filter(p=>String(p.side).toUpperCase()===side&&p.ok);
   if(!rows.length)continue;
   const lv=rows[0].tp,dp=+rows[0].digits||2,pp=rows[0].pips;
   out+='<span class="side '+side+'">'+side+'</span> <span class="mono">'+
    rows.length+' × '+(lv==null?'-':fmt(lv,dp))+'</span>'+
    (pp==null?'':' <span class="mut">('+fmt(pp,1)+' pips)</span>')+' · '}
  const rest=mine.filter(p=>p.ok&&p.kind==='pending').length;
  if(rest)out+='<span class="mut">'+rest+' resting order'+(rest===1?'':'s')+'</span> · ';
  const bad=mine.filter(p=>!p.ok);
  if(bad.length)out+='<span class="down">'+bad.length+' rejected: '+
   esc(bad[0].error||'rejected')+'</span>';
  if(mine.some(p=>p.ok&&p.adjusted))out+=' <span class="mut">· widened to the broker minimum</span>';
  el.innerHTML=out||'<span class="mut">-</span>'}}
async function tpPreview(n,force){
 const my=++TPM.ts;
 const st=tpSpecs(n),fb=$id('tpFb'+n);
 if(st.error){if(fb){fb.className='feedback err';fb.textContent=st.error};return}
 if(!Object.keys(st.specs).length)return;
 try{const j=await post('/api/tps',{account:+n,symbols:st.specs,dry_run:true});
  if(my!==TPM.ts)return;                // stale reply after another edit
  tpPaintPlan(n,j);
  if(fb){fb.className='feedback';
   fb.textContent='preview only · '+(j.detail||'')+' · nothing sent yet'}}
 catch(e){if(my===TPM.ts&&fb){fb.className='feedback err';fb.textContent=e.message}}}
async function tpApply(n){
 if(TPM.busy)return;
 const st=tpSpecs(n),fb=$id('tpFb'+n);
 if(st.error){if(fb){fb.className='feedback err';fb.textContent=st.error};return}
 if(!Object.keys(st.specs).length)return;
 if(TPM.timer){clearTimeout(TPM.timer);TPM.timer=null}
 TPM.busy=true;
 const b=$id('tpApply'+n);if(b){b.disabled=true;asmrPop(b)}
 if(fb){fb.className='feedback';fb.textContent='TP ALL to '+(ps.length||0)+' positions'}
 try{const j=await post('/api/tps',{account:+n,symbols:st.specs,dry_run:false});
  tpPaintPlan(n,j);
  if(fb){fb.className='feedback '+(j.failed?'err':'ok');
   fb.textContent=(j.detail||'done')+' · '+(j.wall_ms||0)+' ms wall'}
  toast('TP account '+n+': '+(j.detail||'done'),!j.failed);refresh()}
 catch(e){if(fb){fb.className='feedback err';fb.textContent='REJECTED: '+e.message}
  toast('TP: '+e.message,false)}
 finally{TPM.busy=false;if(b)b.disabled=false}}
/* ---------- StopExe straddle (buy stop + sell stop around live) ----------
   Search runs on the broker feed (live quotes only): the universe is the
   account's spreads map, freshest quote wins.  Bracket math lives
   server-side (/api/stopexe/preview) so the panel and EXECUTE agree. */
function stexUniverse(n){
  const a=(P.accounts||{})[n]||{};const sp=a.spreads||{};
  return execSymbols(Object.keys(sp))}
/* live [bid,ask,ts] row for a symbol from the panel's spots feed
   (case-insensitive; null when the symbol is not streaming) */
function spotRow(sym){
  const s=(P&&P.spots)||{};
  sym=String(sym||'').trim();if(!sym)return null;
  let r=s[sym];
  if(!r){const up=sym.toUpperCase();
   for(const k in s){if(k.toUpperCase()===up){r=s[k];break}}}
  return (r&&r[0])?r:null}
function stexSel(n){const el=$id('stexsym'+n);
  return el?String(el.textContent||'').trim():''}
function stexSetSel(n,sym){
  const lab=$id('stexsym'+n);if(lab)lab.textContent=sym||'-';
  const box=$id('stexlist'+n);if(box)box.classList.remove('open');
  const inp=$id('stexsearch'+n);if(inp&&sym)inp.value=sym;
  stexPreview(n,true)}
function stexPaintQuote(n,sym,bid,ask){
  if(stexSel(n)!==sym)return;
  const b=$id('stexbid'+n),a=$id('stexask'+n);
  if(b)b.textContent=bid==null?'-':bid;
  if(a)a.textContent=ask==null?'-':ask}
let STEX_HITS={};
function stexPick(n,i){const h=STEX_HITS[n]||[];
  if(h[i])stexSetSel(n,h[i])}
function stexFilter(n){
  const q=String(($id('stexsearch'+n)||{}).value||'').trim().toUpperCase();
  const box=$id('stexlist'+n);if(!box)return;
  const uni=stexUniverse(n);
  const hits=uni.filter(s=>!q||s.toUpperCase().indexOf(q)>=0).slice(0,14);
  STEX_HITS[n]=hits;
  if(!hits.length){box.classList.remove('open');box.innerHTML='';return}
  const cur=stexSel(n);
  box.innerHTML=hits.map((s,i)=>'<div class="opt'+(s===cur?' on':'')+
   '" onclick="stexPick('+n+','+i+')">'+
   '<span class="mono">'+esc(s)+'</span><span class="pr">tap to arm</span></div>').join('');
  box.classList.add('open')}
function stexPips(n){const el=$id('stexpips'+n);
  const v=parseFloat(el&&el.value);return (v>=0.5&&v<=100)?v:0.5}
function stexCushion(n){const el=$id('stexspr'+n);
  const v=parseFloat(el&&el.value);return (v>=0&&v<=100)?v:0}
function stexJump(n){const b=$id('stexbody'+n);
  if(b)b.scrollIntoView({behavior:'smooth',block:'start'});
  const inp=$id('stexsearch'+n);if(inp)inp.focus({preventScroll:true})}
function stexStepLot(n,d){const el=$id('stexlot'+n);if(!el)return;
  let v=Math.max(0.01,(parseFloat(el.value)||0.01)+d);el.value=v.toFixed(2)}
let STEX_TS={};
async function stexPreview(n,force){
  /* the 0.6 s panel refresh calls stexLive(): throttle the preview to one
     request per 2 s per account - the bracket barely moves inside that */
  const now=Date.now();
  if(!force&&now-(STEX_TS[n]||0)<2000)return;
  STEX_TS[n]=now;
   const sym=stexSel(n);
   const buy=$id('stexbuy'+n),sell=$id('stexsell'+n);
   const bsl=$id('stexbuysl'+n),ssl=$id('stexsellsl'+n);
   const bslp=$id('stexbuyslp'+n),sslp=$id('stexsellslp'+n);
   const sprd=$id('stexspread'+n);
   if(!sym||sym==='-'){if(buy)buy.textContent='-';if(sell)sell.textContent='-';
    if(bsl)bsl.textContent='-';if(ssl)ssl.textContent='-';
    if(bslp)bslp.textContent='-';if(sslp)sslp.textContent='-';
    if(sprd)sprd.textContent='-';return}
   try{const j=await api('/api/stopexe/preview?account='+n+
    '&symbol='+encodeURIComponent(sym)+'&pips='+stexPips(n)+
    '&spread_cushion='+stexCushion(n));
   if(stexSel(n)!==sym)return;             // stale reply after re-arm
   if(buy)buy.textContent=j.buy_price;
   if(sell)sell.textContent=j.sell_price;
   if(bsl)bsl.textContent=j.buy_sl==null?'-':j.buy_sl;
   if(ssl)ssl.textContent=j.sell_sl==null?'-':j.sell_sl;
   if(bslp)bslp.textContent=fmt(j.sl_pips,2);
   if(sslp)sslp.textContent=fmt(j.sl_pips,2);
   if(sprd)sprd.textContent=fmt(j.spread_pips,2)+' pips';
   const br=$id('stexbr'+n);
   const pu=(+j.distance_pips===1)?' pip':' pips';
   if(br)br.textContent='±'+j.distance_pips+pu;
   const bk=$id('stexbuyk'+n);
   if(bk)bk.textContent='Buy stop · ask + '+j.distance_pips+pu;
   const sk=$id('stexsellk'+n);
   if(sk)sk.textContent='Sell stop · bid - '+j.distance_pips+pu;
   stexPaintQuote(n,sym,String(j.bid),String(j.ask));
  }catch(e){/* feed gap - keep the last bracket, refresh() retries */}}
function stexLive(n){
  const sym=stexSel(n);if(!sym||sym==='-')return;
  stexPreview(n)}
async function doStopexe(n){
  if(INFLIGHT['sx'+n])return;
  const sym=stexSel(n),fb=$id('stexfb'+n),btn=$id('stexbtn'+n);
  const lot=parseFloat(($id('stexlot'+n)||{}).value);
  if(!sym||sym==='-'){if(fb){fb.className='feedback err';
   fb.textContent='pick a pair first - search the broker feed above';}return}
  if(!(lot>0)){if(fb){fb.className='feedback err';
   fb.textContent='lot must be greater than 0';}return}
  INFLIGHT['sx'+n]=true;if(btn)btn.disabled=true;
  if(btn)asmrPop(btn);
   if(fb){fb.className='feedback';
   fb.textContent='STOPEXE '+sym+' '+lot.toFixed(2)+' ±'+stexPips(n)+' pips + 0.5-pip SL (floored past the live spread) ... placing both legs';}
   try{const j=await post('/api/stopexe',{account:+n,symbol:sym,lot:lot,
    distance_pips:stexPips(n),sl_pips:0.5,spread_cushion:stexCushion(n)});
   if(fb){fb.className='feedback ok';
    fb.textContent='ARMED '+j.detail+' · SL '+fmt(j.sl_pips,2)+' pips ('+j.ms+' ms) - CLOSE deletes both legs';}
   toast('STOPEXE '+sym+': buy '+j.buy_price+' (SL '+j.buy_sl+') / sell '+j.sell_price+' (SL '+j.sell_sl+')',true);
   refresh()}
  catch(e){if(fb){fb.className='feedback err';fb.textContent='REJECTED: '+e.message}
   toast('STOPEXE: '+e.message,false)}
  finally{delete INFLIGHT['sx'+n];if(btn)btn.disabled=false}}
/* ---------- pending stop/limit orders (StopExe straddle + ORDER tickets) --- */
function pendTable(n){const a=(P.accounts||{})[n]||{};const ps=a.pendings||[];
  const cnt=$id('pendcnt'+n);if(cnt)cnt.textContent=String(ps.length);
  const box=$id('pend'+n);if(!box)return;
  if(!ps.length){box.innerHTML='<div class="empty">no pending orders</div>';return}
  box.innerHTML='<table><tr><th>ticket</th><th>symbol</th><th>type</th>'+
   '<th class="num">vol</th><th class="num">level</th><th>placed</th><th></th></tr>'+
   ps.map(p=>'<tr><td class="mono mut">'+esc(p.ticket)+'</td>'+
    '<td class="mono">'+esc(p.symbol)+'</td>'+
    '<td><span class="side '+(String(p.type||'').indexOf('BUY')===0?'BUY':'SELL')+'">'+esc(p.type)+'</span></td>'+
    '<td class="num">'+fmt(Math.abs(+p.volume||0),2)+'</td>'+
    '<td class="num">'+esc(p.price)+'</td>'+
    '<td class="mut" style="font-size:11px">'+esc(String(p.time||'').slice(0,19))+'</td>'+
    '<td><button class="xbtn" onclick="cancelPending('+n+',\\''+esc(p.ticket)+'\\')">DELETE</button></td></tr>').join('')+
   '</table>'}
async function cancelPending(n,ticket){
  if(INFLIGHT['d'+ticket])return;INFLIGHT['d'+ticket]=true;
  try{const j=await post('/api/close',{account:+n,ticket:String(ticket)});
   toast('deleted #'+ticket+' - '+(j.detail||'ok'),true);refresh()}
  catch(e){toast(e.message,false)}
  finally{delete INFLIGHT['d'+ticket]}}
async function restartTerm(n){
 if(INFLIGHT['r'+n])return;INFLIGHT['r'+n]=true;
 toast('restarting terminal '+n+' ...',true);
 try{const j=await post('/api/restart',{account:+n});
  toast(j.detail||('terminal '+n+' restarting'),true);refresh()}
 catch(e){toast(e.message,false)}
 finally{setTimeout(()=>{delete INFLIGHT['r'+n]},15000)}}
/* ---------- pending-order ticket (BUY/SELL LIMIT & STOP) ----------
   The level is entered the same way the schedule form takes prices: a whole
   number plus the decimal digits, so EURUSD 1.12165 is 1 + 12165 and
   XAUUSD 4185.01 is 4185 + 01.  On open we prefill both from the live bid. */
function splitLevel(v){v=String(v==null?'':v).trim();
 if(!v.includes('.'))return[String(parseInt(v||'0',10)),''];
 const p=v.split('.');return[p[0],p[1]]}
function otypeHint(n){
 const t=($id('otyp'+n)||{}).value||'';
 const b=$id('owl'+n)&&$id('owl'+n).value, f=$id('ofr'+n)&&$id('ofr'+n).value;
 const lvl=(b+'')+((f!==''&&f!==undefined)?('.'+f):'');
 if(t.indexOf('BUY LIMIT')===0)return 'BUY LIMIT '+lvl+' - fills when price drops to the level';
 if(t.indexOf('BUY STOP')===0) return 'BUY STOP '+lvl+' - fills when price rises to the level';
 if(t.indexOf('SELL LIMIT')===0)return 'SELL LIMIT '+lvl+' - fills when price rises to the level';
 if(t.indexOf('SELL STOP')===0) return 'SELL STOP '+lvl+' - fills when price drops to the level';
 return ''}
function orderModalHTML(n){
 return '<div class="modal-head"><h3>Place pending order · account '+n+'</h3>'+
  '<button class="closex" onclick="closeModal()">×</button></div>'+
  '<div class="frow">'+
   '<div class="fgroup" style="grid-column:span 2"><label>Pair · search the broker feed</label>'+
    '<div class="symsearch"><input type="text" id="osearch'+n+'" placeholder="type to filter - e.g. XAU, EUR..." autocomplete="off" oninput="symSearch(\\'osym'+n+'\\',\\'ohits'+n+'\\',\\'osearch'+n+'\\')"></div>'+
    '<div class="symlist" id="ohits'+n+'"></div>'+
    '<select id="osym'+n+'"></select></div>'+
   '<div class="fgroup" style="grid-column:span 2"><label>Order type</label>'+
    '<select id="otyp'+n+'">'+['BUY LIMIT','BUY STOP','SELL LIMIT','SELL STOP']
      .map(t=>'<option>'+t+'</option>').join('')+'</select></div>'+
   '<div class="fgroup"><label>Lot size</label>'+
    '<input type="number" id="olot'+n+'" step="0.01" min="0.01" value="0.01"></div>'+
   '<div class="fgroup"><label>Orders</label>'+
    '<input type="number" id="onum'+n+'" step="1" min="1" max="50" value="1"></div>'+
   '<div class="fgroup"><label>Level · whole</label>'+
    '<input type="number" id="owl'+n+'" step="1" min="0" inputmode="numeric" placeholder="e.g. 1"></div>'+
   '<div class="fgroup"><label>Level · decimal</label>'+
    '<input type="text" id="ofr'+n+'" inputmode="numeric" autocomplete="off" placeholder="e.g. 12165"></div>'+
   '<div class="fgroup"><label>SL price (0=none)</label>'+
    '<input type="number" id="osl'+n+'" step="0.00001" min="0" inputmode="decimal" placeholder="0"></div>'+
   '<div class="fgroup"><label>TP price (0=none)</label>'+
    '<input type="number" id="otp'+n+'" step="0.00001" min="0" inputmode="decimal" placeholder="0"></div>'+
  '</div>'+
  '<div class="chiprow" id="ochipm'+n+'">'+
   [1,2,3,5,10].map(v=>'<button type="button" class="lchip'+(v===1?' on':'')+'" onclick="setONum('+n+','+v+')">'+v+'</button>').join('')+
  '</div>'+
  '<div class="secthint" id="ohint'+n+'">level = whole + decimal, with as many digits as the pair quotes</div>'+
  '<div style="margin-top:14px;display:flex;gap:10px;align-items:center;justify-content:center">'+
   '<button class="btn order-mini" id="oBtn'+n+'" onclick="submitOrder('+n+')">◌ PLACE ORDER</button>'+
   '<span class="feedback" style="margin:0" id="ofb'+n+'">GTC · sits on the broker until it triggers</span>'+
  '</div>'}
function setONum(n,v){const el=$id('onum'+n);if(!el)return;
 el.value=Math.max(1,Math.min(50,v|0||1));
 for(const c of document.querySelectorAll('#ochipm'+n+' .lchip'))
  c.className='lchip'+(c.textContent==String(el.value)?' on':'')}
function openOrderModal(n){
 MODAL_ACC=n;
 $id('modalBody').innerHTML=orderModalHTML(n);
 const sel=$id('osym'+n);
 const fromPanel=(((P||{}).accounts||{})[String(n)]||{}).spreads||{};
 const paint=function(keys){
  const cur=sel.value;
  sel.innerHTML=keys.map(k=>'<option'+(k===cur?' selected':'')+'>'+esc(k)+'</option>').join('');
  if(cur&&keys.includes(cur))sel.value=cur;
 };
 paint(execSymbols(Object.keys(fromPanel)));
 $id('modalBg').classList.add('open');
 /* Prefill the level from the live quote ONCE, and never after the operator
    has typed in either box.  The modal used to fire three concurrent
    /api/spots requests; over the tunnel (~1.2 s each) a late reply reset
    "whole" from 3654 back to the bid's 3645, so the order went out at the
    market price and filled instantly. */
 const touched={w:false,f:false};
 const bind=function(el,key){
  if(!el)return;
  const mark=function(){touched[key]=true};
  el.addEventListener('input',mark);
  el.addEventListener('change',mark);
  el.addEventListener('keydown',mark);
 };
 bind($id('owl'+n),'w');bind($id('ofr'+n),'f');
 let prefilled=false;
 const applyQuote=function(row){
  if(!row||!row.bid)return;
  const w=$id('owl'+n),f=$id('ofr'+n);
  if(!prefilled&&!touched.w&&!touched.f){
   const wf=splitLevel(row.bid);
   if(w)w.value=wf[0];if(f)f.value=wf[1];
   prefilled=true;
  }
  const hint=$id('ohint'+n);
  if(hint)hint.innerHTML=otypeHint(n)+'  ·  <b>live bid '+esc(row.bid)+
   '</b> ask '+esc(row.ask);
 };
 const fill=function(){
  const sym=sel.value;if(!sym)return;
  api('/api/spots').then(function(j){
   applyQuote((j.spots||{})[sym]);
  }).catch(function(){})};
 // working even when the panel cache is stale: top up the pair list live
 api('/api/spots').then(function(j){
  const keys=execSymbols(Object.keys(j.spots||{}).filter(k=>j.spots[k]&&j.spots[k].bid));
  if(keys.length)paint(keys);
  applyQuote((j.spots||{})[sel.value]);
 }).catch(function(){});
 sel.onchange=fill;
 $id('otyp'+n).onchange=function(){$id('ohint'+n).innerHTML=otypeHint(n)};
 const onm=$id('onum'+n);
 if(onm)onm.oninput=function(){setONum(n,parseInt(onm.value,10)||1)};
 fill()}
async function submitOrder(n){
 if(INFLIGHT['o'+n])return;INFLIGHT['o'+n]=true;
  const b=$id('oBtn'+n),f=$id('ofb'+n);
  if(b){asmrPop(b);b.disabled=true}
  const sym=($id('osym'+n)||{}).value||'',typ=($id('otyp'+n)||{}).value||'';
 const lot=parseFloat(($id('olot'+n)||{}).value);
 const whole=($id('owl'+n)||{}).value,frac=($id('ofr'+n)||{}).value;
 const sl=parseFloat(($id('osl'+n)||{}).value)||0;
 const tp=parseFloat(($id('otp'+n)||{}).value)||0;
 let cnt=parseInt((($id('onum'+n)||{}).value||'1'),10);
 if(!(cnt>=1&&cnt<=50))cnt=1;
 if(!(lot>0)){f.className='feedback err';f.textContent='lot must be > 0';
  toast('lot must be > 0',false);if(b)b.disabled=false;delete INFLIGHT['o'+n];return}
 f.className='feedback';f.textContent='placing '+typ+' '+sym+(cnt>1?' x'+cnt:'')+' ...';
  try{const j=await post('/api/order',{account:+n,symbol:sym,type:typ,lot:lot,
    level_whole:whole,level_frac:frac,n:cnt,sl:sl,tp:tp});
   f.className='feedback ok';
  const got=(j.n||j.ok||1), tk=j.tickets||(j.ticket?[j.ticket]:[]);
  const sent=String(j.detail||'').trim()==='sent';
  f.textContent=(sent?'SENT ':'PLACED ')+
   (got>1?got+'/'+cnt+' ':'#'+j.ticket+' ')+typ+' '+sym+
   (sent?'':' @ '+j.price)+' ('+j.ms+' ms)';
  toast(typ+' '+sym+(cnt>1?' x'+cnt:'')+
   (sent?' sent':(' @ '+j.price+' placed'+
    (tk.length>1?' - '+tk.length+' tickets':' - ticket '+j.ticket))),true);
  setTimeout(closeModal,900);refresh()}
 catch(e){f.className='feedback err';f.textContent=e.message;toast(e.message,false)}
 finally{if(b)b.disabled=false;delete INFLIGHT['o'+n]}}

/* ---------- future-trade modal (shared dial-picker version in COMMON_JS) ---------- */
function openModal(n){MODAL_ACC=n;openSchedModal(n)}
function closeModal(){$id('modalBg').classList.remove('open');MODAL_ACC=null}
$id('modalBg').addEventListener('click',function(e){
 /* a click-through while a save is in flight used to close the modal and
    leave the operator staring at the schedule page - looking like the save
    was lost - so they opened the modal and saved AGAIN (duplicate). */
 if(e.target===this&&!SCHED_SAVING)closeModal()});

async function delSchedule(id){try{await post('/api/schedule/delete',{id});
  toast('schedule #'+id+' removed',true);refresh()}catch(e){toast(e.message,false)}}
function posTable(n){const a=(P.accounts||{})[n]||{};const ps=a.positions||[];
 $id('np'+n).textContent=ps.length;
 let pl=0;for(const p of ps)pl+=(+p.pl||0);
 const e=$id('pospl'+n);e.textContent=signed(pl);e.className=cls(pl);
 /* Rebuild the rows only when they changed: this ran on every 600 ms
    poll for both accounts, throwing away DOM the operator was aiming at. */
 const sig=JSON.stringify(ps);
 const box=$id('pos'+n);
 if(box._posSig===sig)return;
 box._posSig=sig;
 if(!ps.length){box.innerHTML='<div class="empty">no open positions</div>';return}
 box.innerHTML='<table><tr><th>ticket</th><th>symbol</th><th>side</th>'+
  '<th class="num">vol</th><th class="num">open</th><th class="num">now</th>'+
  '<th class="num">SL</th>'+
  '<th class="num">P/L</th><th class="num">swap</th><th>opened</th><th></th></tr>'+
  ps.map(p=>'<tr><td class="mono mut">'+esc(p.ticket)+'</td>'+
   '<td class="mono">'+esc(p.symbol)+'</td>'+
   '<td><span class="side '+esc(p.side)+'">'+esc(p.side)+'</span></td>'+
   '<td class="num">'+fmt(Math.abs(+p.volume||0),2)+'</td>'+
   '<td class="num">'+esc(p.open)+'</td><td class="num">'+esc(p.cur)+'</td>'+
   '<td class="num mono '+(+p.sl>0?'':'mut')+'">'+(+p.sl>0?esc(p.sl):'-')+'</td>'+
   '<td class="num '+cls(+p.pl)+'">'+signed(+p.pl)+'</td>'+
   '<td class="num mut">'+signed(+p.swap)+'</td>'+
   '<td class="mut" style="font-size:11px">'+esc(String(p.time).slice(0,19))+'</td>'+
   '<td><button class="xbtn" onclick="closePos('+n+',\\''+esc(p.ticket)+'\\')">CLOSE</button></td></tr>').join('')+
  '</table>'}
/* one book, both terminals: what used to be the Account Integration area.
   Rows are indexed so CLOSE never has to escape a ticket into an onclick. */
let ALLPOS=[];
function allPosTable(){
 const box=$id('allPos');if(!box)return;
 const rows=[];
 for(const n of ['1','2'])
  for(const p of ((((P||{}).accounts||{})[n]||{}).positions||[]))rows.push([n,p]);
 ALLPOS=rows;
 const cnt=$id('allPosCnt'),pl=$id('allPosPl');
 if(cnt)cnt.textContent=String(rows.length);
 let sum=0;for(const r of rows)sum+=(+r[1].pl||0);
 if(pl){pl.textContent=rows.length?signed(sum):'-';pl.className=cls(sum)}
 const sig=JSON.stringify(rows);
 if(box._posSig===sig)return;
 box._posSig=sig;
 if(!rows.length){box.innerHTML='<div class="empty">no open positions</div>';return}
 box.innerHTML='<table><tr><th>acc</th><th>ticket</th><th>symbol</th>'+
  '<th>side</th><th class="num">vol</th><th class="num">open</th>'+
  '<th class="num">now</th><th class="num">SL</th><th class="num">P/L</th>'+
  '<th>opened</th><th></th></tr>'+
  rows.map((r,i)=>{const n=r[0],p=r[1];
   return '<tr><td class="mono mut">'+n+'</td>'+
    '<td class="mono mut">'+esc(p.ticket)+'</td>'+
    '<td class="mono">'+esc(p.symbol)+'</td>'+
    '<td><span class="side '+esc(p.side)+'">'+esc(p.side)+'</span></td>'+
    '<td class="num">'+fmt(Math.abs(+p.volume||0),2)+'</td>'+
    '<td class="num">'+esc(p.open)+'</td><td class="num">'+esc(p.cur)+'</td>'+
    '<td class="num mono '+(+p.sl>0?'':'mut')+'">'+(+p.sl>0?esc(p.sl):'-')+'</td>'+
    '<td class="num '+cls(+p.pl)+'">'+signed(+p.pl)+'</td>'+
    '<td class="mut" style="font-size:11px">'+esc(String(p.time||'').slice(0,19))+'</td>'+
    '<td><button class="xbtn" onclick="closePosRow('+i+')">CLOSE</button></td></tr>'}).join('')+
  '</table>'}
function closePosRow(i){const r=ALLPOS[i];if(r)closePos(+r[0],r[1].ticket)}
function updAcc(n){const a=(P.accounts||{})[n]||{};
 if(!$id('live'+n))return;                     // panel not built yet
 /* the account switch bar stays on screen even while its card is hidden,
    so its balance must be kept fresh before the phone-only guard below */
 const mbal=$id('maccBal'+n);if(mbal)mbal.textContent=fmt(a.balance);
 /* Below 900 px one card is on screen and the other is display:none.  It
    used to be repainted on every 600 ms poll anyway, so half of each poll's
    DOM writes (numbers, chips, tables) landed in a subtree nobody can see;
    the pending restyle was flushed by the tap that switched accounts, which
    made the switch feel a frame or two late.  Paint the visible card only -
    setMobileAcc() paints the one it reveals. */
 if(window.innerWidth<=900&&+n!==MACC)return;
 /* login 0 = MT5's logged-out marker: show LOGOUT, never fake LIVE + 0.00 */
 const loggedOut=(String(a.login||'')===''||String(a.login||'')==='0');
 const syncing=!!a.syncing;
 /* MT5 may be authorized while the EA never started (server sends no data).
    That is not "syncing" and not a leverage quirk - say it plainly. */
 const noEa=!!a.ea_missing;
 $id('live'+n).className=syncing?'dot warn':dot(a.live&&!loggedOut,num(a.age_s)>0&&num(a.age_s)<60);
 $id('login'+n).textContent=a.login||'-';
 $id('server'+n).textContent=a.server||'-';
  $id('broker'+n).textContent=a.broker||'-';
  $id('cur'+n).textContent=a.currency||'';
 $id('bal'+n).textContent=fmt(a.balance);
 $id('eq'+n).textContent=fmt(a.equity);
 $id('eq'+n).className='v sm '+cls(num(a.equity)-num(a.balance));
 $id('pl'+n).textContent=signed(a.profit);
 $id('pl'+n).className='v sm '+cls(num(a.profit));
 $id('mg'+n).textContent=fmt(a.margin);
 $id('mgf'+n).textContent=fmt(a.margin_free);
 $id('mgl'+n).textContent=num(a.margin_level)>0?fmt(a.margin_level,1)+'%':'-';
 $id('lev'+n).textContent=noEa?'EA not running':(syncing?'syncing...':(a.leverage||'-'));
 const sp=a.spreads||{};
 $id('spread'+n).innerHTML=(noEa?'<span class="chip" style="background:#ef4444;color:#fff">NO EA FEED</span>':(syncing?'<span class="chip" style="background:var(--yellow);color:#1a1300">SYNC <b>PENDING</b></span>':''))+['EURUSD','GBPUSD','XAUUSD']
  .filter(k=>sp[k]!=null)
  .map(k=>'<span class="chip">'+k+' <b>'+fmt(sp[k],0)+' pts</b></span>').join('')+
  '<span class="chip">FEED <b>'+(a.live?'LIVE':'STALE')+'</b></span>';
  const sym=$id('sym'+n).value;
  if(sym&&sp[sym]!=null){$id('tspr'+n).textContent=fmt(sp[sym],0)+' pts'}
  /* MT5-style execution buttons: SELL carries the live BID, BUY the live
     ASK (spots rows are [bid,ask,ts]).  They follow the ACCOUNT's health,
     never the selected symbol's tick: a merely quiet pair (or a stale pick
     left in the dropdown by a previous feed) used to grey SELL/BUY forever
     while the terminal was live, logged in and perfectly tradable.  The
     executor resolves the symbol itself and the broker has the last word.
     Only a dead/!logged-out/syncing feed or a server-disabled book parks
     them, which is the "stack is not running" case. */
  const row=spotRow(sym);
  const canTrade=!!(a.live&&!loggedOut&&!syncing
                    &&String(a.trade_disabled||'')!=='1');
  for(const bid of ['sellbtn'+n,'buybtn'+n]){
   const b=$id(bid);if(b){b.classList.toggle('off',!canTrade);b.disabled=!canTrade}}
   const spx=$id('sellpx'+n),apx=$id('buypx'+n);
   if(spx)spx.textContent=(row&&row[0])?String(row[0]):'-';
   if(apx)apx.textContent=(row&&row[1])?String(row[1]):'-';
   mobileSync(n,canTrade);
   posTable(n);pendTable(n);stexLive(n)}
function renderSchedCount(n){const rows=(SCH||[]).filter(s=>String(s.account)===String(n));
 const cnt=$id('schcnt'+n);
 if(cnt)cnt.textContent=String(rows.filter(s=>s.active).length)}
function render(){if(!P)return;
  if(!BUILT){buildPanel('1');buildPanel('2');fillSymbols();
   for(const n of ['1','2']){
    $id('lchips'+n).innerHTML=[0.01,0.05,0.10,0.50,1.00]
     .map(v=>'<button class="lchip" onclick="setLot('+n+','+v.toFixed(2)+')">'
      +v.toFixed(2)+'</button>').join('');
     $id('ochips'+n).innerHTML=[1,2,3,5,10]
      .map(v=>'<button class="lchip'+(v===1?' on':'')+'" onclick="setOrd('+n+','+v+')">'
       +v+'</button>').join('');
     const oe=$id('ordn'+n);if(oe)oe.oninput=function(){markOrdChip(n)};
     const uni=stexUniverse(n);
     const dflt=uni.includes('XAUUSD')?'XAUUSD':(uni[0]||'-');
     const lab=$id('stexsym'+n);if(lab&&(lab.textContent==='-'||!lab.textContent))
      lab.textContent=dflt}
    BUILT=true}
  fillSymbols();buildGoldChips();updAcc('1');updAcc('2');allPosTable();
  renderSchedCount('1');renderSchedCount('2');
  const sys=P.system||{};liveLink(sys);}
let REFRESHING=false;
async function refresh(){
  if(REFRESHING||document.hidden)return;
  REFRESHING=true;
  try{const results=await Promise.all([api('/api/panel',{poll:1}),
   api('/api/schedules',{poll:1})]);
   P=results[0];SCH=results[1].schedules||[];render()}
  catch(e){linkOffline();
   for(const n of ['1','2']){const c=$id('acc'+n);
    if(c&&c.children.length===0)
     c.innerHTML='<div class="empty">waiting for data - '+esc(e.message)+'</div>'}}
  finally{REFRESHING=false}}
pollLoop(refresh,600);
/* ---------- NEWS module ----------
   Slides the coming week of releases (factory's ForexFactory feed via
   /api/news/events), draws the event's country from factory's Natural
   Earth borders (/api/news/map) and opens MARKET BUY or SELL positions
   5 s before the release (/api/news/plan).  Only one direction is allowed
   per account: either a fixed number of positions or FULL MARGIN, which
   splits the whole free margin across up to five step-aligned positions
   (plus smaller top-ups in the same batch) from exact broker margin.
   STOP ORDER arms buy stops and sell stops together at the entry time, a
   configurable pip gap apart, with optional TP pips on both legs; the
   broker probe's spread guard widens the gap if the live spread demands it.
   CLOSER is always on and verifies the account is flat (positions and
   resting stops) at the plan's close offset (21 s after the release by
   default). */
let NW={open:false,acc:1,idx:0,high:true,events:[],map:{},pending:{},
        quotes:{},quotesTs:0,quotesLoading:false,
        sel:{symbol:'',lot:0.01,side:'BUY',mode:'orders',positions:1,
             open_s:null,close_s:null,stops:1,gap_pips:8,tp_pips:15,
             stop_lot:null},
        plans:[],plansSig:'',busy:false,timer:null,plansTs:0,key:'',retry:null,
        margin:null,marginTimer:null,spread:null,spreadTimer:null};
function newsEvent(){return NW.events[NW.idx]||null}
function newsKey(e){return String(e.dt_ms)+'|'+String(e.title)}
async function openNews(n){
  NW.open=true;NW.acc=(+n===2)?2:1;NW.idx=0;NW.key='';NW.plansTs=0;
  NW.margin=null;
  $id('newsBg').classList.add('open');
  newsPaintCloser();newsControls();
  await Promise.all([newsLoad(true),newsQuotes()]);
  if(NW.sel.mode==='stop_order')newsRefreshSpread();
  newsLoadPlans();
  if(NW.timer)clearInterval(NW.timer);
  NW.timer=setInterval(newsTick,1000);newsTick();
}
function closeNews(){
  NW.open=false;$id('newsBg').classList.remove('open');
  if(NW.timer){clearInterval(NW.timer);NW.timer=null}
}
function newsDecline(){const e=newsEvent();closeNews();
  if(e)toast('declined: '+e.title,true)}
function newsToggleHigh(){
  NW.high=!NW.high;
  const c=$id('newsHighChip');
  if(c)c.className='chip filter'+(NW.high?' on':'');
  newsLoad(true)
}
function newsToggleCloser(){
  newsPaintCloser();
  toast('CLOSER is always ON for news trades - the account is closed at T+'+
    newsLagS()+' s',true)
}
function newsPaintCloser(){
  const b=$id('newsCloserBtn');
  if(b){b.className='news-closer on';b.setAttribute('aria-pressed','true')}
  const l=$id('newsCloserLbl');if(l)l.textContent='ON'
}
async function newsLoad(force){
  try{
    const j=await api('/api/news/events?impact='+(NW.high?'high':'all')+
      (force?'&force=1':''));
    NW.events=j.events||[];
    if(NW.sel.open_s==null&&j.open_lead_s!=null)NW.sel.open_s=Number(j.open_lead_s);
    if(NW.sel.close_s==null&&j.close_lag_s!=null)NW.sel.close_s=Number(j.close_lag_s);
    newsPaintWindow();
    const src=$id('newsSrc');
    if(src)src.textContent=(j.source||'calendar')+(j.loading?' · refreshing':'');
    const cnt=$id('newsCount');if(cnt)cnt.textContent=String(NW.events.length);
    if(NW.key){const i=NW.events.findIndex(function(e){return newsKey(e)===NW.key});
      if(i>=0)NW.idx=i}
    if(NW.idx>NW.events.length-1)NW.idx=Math.max(0,NW.events.length-1);
    newsPaint();
    /* first open after a boot: the feed can still be fetching - poll a few
       times so the panel fills itself instead of showing an empty week */
    if(!NW.events.length&&j.loading){
      clearTimeout(NW.retry);
      NW.retry=setTimeout(function(){if(NW.open)newsLoad(false)},3000)
    }
  }catch(e){
    const c=$id('newsCard');
    if(c)c.innerHTML='<div class="empty">calendar offline - '+esc(e.message)+
      '</div>'
  }
}
function newsSlide(d){
  if(!NW.events.length)return;
  NW.idx=(NW.idx+d+NW.events.length)%NW.events.length;
  newsPaint()
}
function newsPaint(){
  const e=newsEvent(),card=$id('newsCard');
  const pos=$id('newsPos');
  if(pos)pos.textContent=NW.events.length?((NW.idx+1)+' / '+NW.events.length):'-';
  const tb=$id('newsTradeBtn');
  if(!e){
    if(card)card.innerHTML='<div class="empty">no '+
      (NW.high?'high impact ':'')+'news in the next week - '+
      '<button class="btn mini" onclick="newsToggleHigh()">'+
      (NW.high?'SHOW ALL IMPACTS':'HIGH IMPACT ONLY')+'</button></div>';
    if(tb)tb.disabled=true;
    return
  }
  NW.key=newsKey(e);
  if(tb)tb.disabled=false;
  const d=new Date(e.dt_ms);
  const when=d.toLocaleTimeString('en-GB',{hour12:false});
  const day=d.toLocaleDateString('en-GB',{weekday:'short',day:'2-digit',month:'short'});
  const utc=new Date(e.dt_ms).toISOString().slice(11,19);
  card.innerHTML=
   '<div class="news-map" id="newsMap"></div>'+
   '<div>'+
    '<div class="news-when">'+esc(when)+
      '<span class="tz">LOCAL · '+esc(day)+'</span></div>'+
    '<div class="news-metarow">'+
      '<span class="news-impact '+esc(e.impact||'Low')+'">'+esc(e.impact||'-')+'</span>'+
      '<span class="chip">'+esc(e.currency||'-')+' <b>'+esc(e.country||'-')+'</b></span>'+
      '<span class="chip">UTC <b>'+esc(utc)+'</b></span></div>'+
    '<div class="news-name">'+esc(e.title||'-')+'</div>'+
    '<div class="news-line">forecast <b>'+esc(e.forecast||'-')+
      '</b> · previous <b>'+esc(e.previous||'-')+'</b></div>'+
    '<div class="news-cd" id="newsCd">-</div>'+
   '</div>';
  newsPaintMap();newsTick();
  if(card.animate&&!matchMedia('(prefers-reduced-motion: reduce)').matches){
    card.animate([{opacity:.45,transform:'translateX(6px)'},
                  {opacity:1,transform:'none'}],
                 {duration:150,easing:'ease-out'})
  }
}
function newsPaintMap(){
  const e=newsEvent(),box=$id('newsMap');
  if(!e||!box)return;
  const m=NW.map[e.currency];
  const ccy=e.currency||'--';
  const name=m&&m.name?m.name:countryName(ccy)||'';
  box.innerHTML='<span class="ccy">'+esc(ccy)+'</span>'+
   (m&&m.d
    ? '<svg viewBox="0 0 100 100" preserveAspectRatio="xMidYMid meet">'+
      '<path d="'+m.d+'" fill="#14304d" stroke="#4da6ff" stroke-width="0.8" '+
      'stroke-linejoin="round"/></svg>'
    : '<span class="none">'+(m?('no map for '+esc(ccy)):'drawing map...')+'</span>');
  if(!m&&!NW.pending[e.currency]){
    NW.pending[e.currency]=true;
    api('/api/news/map?ccy='+encodeURIComponent(e.currency)).then(function(j){
      NW.map[e.currency]=j;NW.pending[e.currency]=false;
      const cur=newsEvent();
      if(cur&&cur.currency===e.currency)newsPaintMap()
    }).catch(function(){NW.pending[e.currency]=false})
  }
  const lab=$id('newsMapLabel');if(lab)lab.remove();
  if(!m)return;
  const s=document.createElement('span');
  s.id='newsMapLabel';
  s.style.position='absolute';
  s.style.right='4px';s.style.top='4px';
  s.style.fontSize='10px';s.style.background='#14304d';s.style.color='#4da6ff';
  s.style.padding='2px 4px';s.style.borderRadius='3px';
  s.style.zIndex='10';s.textContent=name||'';
  box.appendChild(s)
}
function countryName(ccy){
  const e=newsEvent();if(!e)return '';
  const c=(e.country||'').trim();return c?c:''
}
function newsTick(){
  const now=$id('newsNow');
  if(now)now.textContent=new Date().toLocaleTimeString('en-GB');
  const e=newsEvent(),cd=$id('newsCd');
  if(e&&cd){
    const s=Math.round((e.dt_ms-Date.now())/1000);
    let txt;
    if(s>86400)txt=Math.floor(s/86400)+'d '+Math.floor((s%86400)/3600)+'h '+
      Math.floor((s%3600)/60)+'m';
    else if(s>=3600)txt=Math.floor(s/3600)+'h '+Math.floor((s%3600)/60)+'m';
    else if(s>0)txt=s+'s';
    else txt='released '+(-s)+'s ago';
    const line=(s>0?'releases in <b>':'release <b>')+esc(txt)+
      '</b> · market '+esc(NW.sel.side)+' opens T-'+newsLeadS()+
      ' s · closer T+'+newsLagS()+' s';
    if(cd.dataset.line!==line){cd.innerHTML=line;cd.dataset.line=line}
  }
  if(Date.now()-(NW.plansTs||0)>5000)newsLoadPlans();
  // The cent/ECN catalogue can arrive a few seconds after a switch; keep
  // the datalist current instead of freezing the symbols from open time.
  if(!NW.quotesLoading&&Date.now()-(NW.quotesTs||0)>15000)newsQuotes(true)
}
async function newsQuotes(keep){
  if(NW.quotesLoading)return;
  NW.quotesLoading=true;NW.quotesTs=Date.now();
  try{
    const j=await api('/api/news/quotes?account='+NW.acc);
    NW.quotes[NW.acc]=j.symbols||[];NW.qsrc=j.source||''
  }catch(e){NW.quotes[NW.acc]=[];NW.qsrc=''}
  finally{NW.quotesLoading=false}
  const rows=NW.quotes[NW.acc]||[];
  if(!NW.sel.symbol||(!keep&&!rows.some(function(r){return r.symbol===NW.sel.symbol})))
    NW.sel.symbol=newsDefaultSymbol();
  if($id('newsControls')&&$id('newsSym')){
    newsFillSymbols();newsPaintAcc();newsPaintMode();newsPaintSide()
  }else{
    newsControls()
  }
  newsPaintQuote();newsRefreshMargin()
}
function newsFillSymbols(){
  const rows=NW.quotes[NW.acc]||[];
  const list=$id('newsSymList');
  if(list)list.innerHTML=rows.map(function(r){
    return '<option value="'+esc(r.symbol)+'">'+esc(r.symbol)+
      (r.bid==null?'':' · '+r.bid)+'</option>'
  }).join('');
  const input=$id('newsSym');
  if(input&&input.value!==NW.sel.symbol)input.value=NW.sel.symbol||''
}
function newsDefaultSymbol(){
  const rows=NW.quotes[NW.acc]||[];
  /* only USD gold is a valid default - XAUEUR/XAUGBP are different books */
  const gold=rows.find(function(r){return isUsdGold(r.symbol)})||
   rows.find(function(r){return isGoldFamily(r.symbol)&&!isCrossGold(r.symbol)});
  return (gold||rows[0]||{}).symbol||''
}function newsControls(){
  const box=$id('newsControls');if(!box)return;
  const rows=NW.quotes[NW.acc]||[];
  const opts=rows.map(function(r){
    return '<option value="'+esc(r.symbol)+'">'+esc(r.symbol)+
      (r.bid==null?'':' · '+r.bid)+'</option>'
  }).join('');
  const sideBtn=(id,s)=>'<button type="button" class="btn mini'+
    (NW.sel.side===s?' blue':'')+'" id="'+id+'" onclick="newsSetSide(\\''+s+'\\')">'+
    s+'</button>';
  const fixedOn=NW.sel.mode==='orders', fullOn=NW.sel.mode==='full_margin';
  const stopOn=NW.sel.mode==='stop_order';
  box.innerHTML=
   '<div class="fgroup"><label>Account</label><div class="seg">'+
     [1,2].map(function(n){return '<button type="button" class="btn mini'+
       (n===NW.acc?' blue':'')+'" id="newsAcc'+n+'" onclick="newsSetAcc('+n+
       ')">A'+n+'</button>'}).join('')+
   '</div></div>'+
   '<div class="fgroup"><label>Quote · probed live</label>'+
    '<input id="newsSym" list="newsSymList" autocomplete="off" spellcheck="false" '+
    'placeholder="search the broker feed" value="'+esc(NW.sel.symbol||'')+
    '" oninput="newsPickSym()" onchange="newsPickSym()">'+
    '<datalist id="newsSymList">'+opts+'</datalist></div>'+
   '<div class="fgroup" id="newsLotWrap"><label>Lot per position</label>'+
    '<input id="newsLot" type="number" step="0.01" min="0.01" value="'+
    Number(NW.sel.lot||0.01).toFixed(2)+'" oninput="newsPickSym()"></div>'+
   '<div class="fgroup" id="newsOpenWrap"><label>Open before release (s)</label>'+
    '<input id="newsOpenS" type="number" step="0.5" min="0" max="600" value="'+
    newsLeadS()+'" oninput="newsPickTiming()"></div>'+
   '<div class="fgroup"><label>Close after release (s)</label>'+
    '<input id="newsCloseS" type="number" step="1" min="1" max="3600" value="'+
    newsLagS()+'" oninput="newsPickTiming()"></div>'+
   '<div class="fgroup"><label>Direction · one per account</label>'+
    '<div class="seg">'+sideBtn('newsSideBuy','BUY')+sideBtn('newsSideSell','SELL')+
    '</div></div>'+
   '<div class="fgroup wide"><label>Position size · click one</label>'+
    '<div class="news-size">'+
     '<div class="news-sizeopt'+(fixedOn?' on':'')+'" id="newsSizeOrders" '+
      'role="button" tabindex="0" onclick="newsSetMode(\\'orders\\')" '+
      'onkeydown="if(event.key===\\'Enter\\'||event.key===\\' \\')newsSetMode(\\'orders\\')">'+
      '<span class="so-top"><span class="so-dot"></span>FIXED POSITIONS</span>'+
      '<span class="so-body"><input class="so-input" id="newsOrdPos" type="number" '+
       'step="1" min="1" max="500" value="'+Number(NW.sel.positions||1)+'" '+
       'onfocus="newsSetMode(\\'orders\\')" oninput="newsPickSym()">'+
       '<span class="so-sub">opens exactly this many positions</span></span></div>'+
     '<div class="news-sizeopt stop'+(stopOn?' on':'')+'" id="newsSizeStop" '+
      'role="button" tabindex="0" onclick="newsSetMode(\\'stop_order\\')" '+
      'onkeydown="if(event.key===\\'Enter\\'||event.key===\\' \\')newsSetMode(\\'stop_order\\')">'+
      '<span class="so-top"><span class="so-dot"></span>STOP ORDER</span>'+
      '<span class="so-body"><span class="so-grid">'+
       '<span><label>PAIRS</label><input class="so-input" id="newsStopPos" type="number" '+
        'step="1" min="1" max="50" value="'+Number(NW.sel.stops||1)+'" '+
        'onfocus="newsSetMode(\\'stop_order\\')" oninput="newsPickStop()"></span>'+
       '<span><label>LOT EACH</label><input class="so-input" id="newsStopLot" type="number" '+
        'step="0.01" min="0.01" max="100" value="'+newsStopLot().toFixed(2)+'" '+
        'onfocus="newsSetMode(\\'stop_order\\')" oninput="newsPickStop()"></span>'+
       '<span><label>GAP PIPS</label><input class="so-input" id="newsStopGap" type="number" '+
        'step="0.1" min="0.1" max="1000" value="'+Number(NW.sel.gap_pips||8)+'" '+
        'onfocus="newsSetMode(\\'stop_order\\')" oninput="newsPickStop()"></span>'+
       '<span><label>TP PIPS</label><input class="so-input" id="newsStopTp" type="number" '+
        'step="0.1" min="0" max="5000" value="'+Number(NW.sel.tp_pips||0)+'" '+
        'onfocus="newsSetMode(\\'stop_order\\')" oninput="newsPickStop()"></span>'+
       '<span><label>SET (s BEFORE)</label><input class="so-input" id="newsStopLead" '+
        'type="number" step="0.5" min="0" max="600" '+
        'value="'+newsStopLeadS()+'" oninput="newsPickStop()"></span>'+
      '</span><span class="so-sub">'+Number(NW.sel.stops||1)+' buy stop(s) + '+
       Number(NW.sel.stops||1)+' sell stop(s) @ '+newsStopLot().toFixed(2)+
       ' lot each, placed T-'+newsStopLeadS()+' s, '+
       Number(NW.sel.gap_pips||0).toFixed(1)+' pips apart · TP '+
       Number(NW.sel.tp_pips||0).toFixed(1)+' pips · spread-checked</span></span></div>'+
     '<div class="news-sizeopt full'+(fullOn?' on':'')+'" id="newsSizeFull" '+
      'role="button" tabindex="0" onclick="newsSetMode(\\'full_margin\\')" '+
      'onkeydown="if(event.key===\\'Enter\\'||event.key===\\' \\')newsSetMode(\\'full_margin\\')">'+
      '<span class="so-top"><span class="so-dot"></span>FULL MARGIN</span>'+
      '<span class="so-body"><span class="so-val" id="newsMax">'+newsMarginText()+'</span>'+        '<span class="so-sub">up to 5 positions · spends the whole free margin</span></span></div>'+
    '</div></div>'
}
function newsAutoLabel(){
  const m=NW.margin,f=(m&&m.full_margin)||{};
  if(!m||!m.known||!f.known)return 'AUTO';
  if(Number(f.positions||0)<1||Number(f.lot||0)<=0)return 'NO FIT';
  const rng=(f.lot_min!=null&&Number(f.lot_min)<Number(f.lot))
    ? Number(f.lot_min).toFixed(2)+'-'+Number(f.lot).toFixed(2)
    : Number(f.lot).toFixed(2);
  return Number(f.positions)+' × '+rng;
}
function newsMarginText(){
  const m=NW.margin;
  if(!m)return 'reading free margin...';
  if(!m.known)return 'free margin unavailable - cannot auto-size';
  const f=m.full_margin||{};
  if(!f.known||Number(f.positions||0)<1||Number(f.lot||0)<=0){
    const need=Number(f.min_lot_margin||0),free=Number(m.free_margin||0);
    if(need>0)
      return 'not enough free margin - '+Number(f.min_lot||0).toFixed(2)+
        ' lot needs '+fmt(need,2)+' '+esc(m.currency||'')+' · free '+
        fmt(free,2)+' '+esc(m.currency||'');
    return 'not enough free margin for the broker minimum lot'
  }
  const rng=(f.lot_min!=null&&Number(f.lot_min)<Number(f.lot))
    ? fmt(f.lot_min,2)+'-'+fmt(f.lot,2) : fmt(f.lot,2);
  return '<b>'+Number(f.positions)+' × '+rng+'</b> positions · '+
    fmt(f.total_lot,2)+' lot total · free '+
    fmt(m.free_margin,2)+' '+esc(m.currency||'');
}
function newsPlanSize(p){
  const mode=String(p.mode||'orders');
  if(mode==='stop_order'){
    const n=(p.buy_orders!=null?p.buy_orders:p.positions!=null?p.positions:p.orders);
    return Number(n)+'× BUY+SELL @ '+Number(p.lot||0).toFixed(2)+' · gap '+
      Number(p.gap_pips||0).toFixed(1)+'p · TP '+
      Number(p.tp_pips||0).toFixed(1)+'p'
  }
  const full=mode==='full_margin';
  if(!full)return ((p.positions!=null?p.positions:p.orders)+' × '+
    Number(p.lot).toFixed(2));
  if(p.fired_ms&&p.exec_positions!=null&&Number(p.exec_positions)>0){
    return Math.max(0,Number(p.opened||0))+'/'+Number(p.exec_positions)+
      ' × '+Number(p.exec_lot!=null?p.exec_lot:p.lot).toFixed(2);
  }
  return 'AUTO';
}
function newsPickSym(){
  const s=$id('newsSym'),l=$id('newsLot'),p=$id('newsOrdPos');
  if(s&&String(s.value||'').trim()!==NW.sel.symbol)NW.spread=null;
  if(s)NW.sel.symbol=String(s.value||'').trim();
  if(l)NW.sel.lot=parseFloat(l.value)||0.01;
  if(p)NW.sel.positions=Math.max(1,Math.min(500,parseInt(p.value,10)||1));
  newsPaintQuote();newsRefreshMargin();
  if(NW.sel.mode==='stop_order')newsRefreshSpread()
}
function newsPickStop(){
  const n=$id('newsStopPos'),v=$id('newsStopLot'),g=$id('newsStopGap'),
    t=$id('newsStopTp'),l=$id('newsStopLead');
  if(n)NW.sel.stops=Math.max(1,Math.min(50,parseInt(n.value,10)||1));
  if(v)NW.sel.stop_lot=Math.max(0.01,Math.min(100,parseFloat(v.value)||0.01));
  if(g)NW.sel.gap_pips=Math.max(0.1,Math.min(1000,parseFloat(g.value)||0.1));
  if(t)NW.sel.tp_pips=Math.max(0,Math.min(5000,parseFloat(t.value)||0));
  if(l)NW.sel.stop_lead=Math.max(0,Math.min(600,parseFloat(l.value)||0));
  NW.sel.mode='stop_order';
  newsPaintMode();newsPaintQuote();newsRefreshSpread()
}
function newsLeadS(){const v=NW.sel.open_s;
  return (v==null||v===''||!isFinite(Number(v)))?5:Math.max(0,Number(v))}
function newsLagS(){const v=NW.sel.close_s;
  return (v==null||v===''||!isFinite(Number(v)))?21:Math.max(1,Number(v))}
/* Seconds before the release a STOP ORDER bracket is armed.  Its own
   offset, not the market entry's: a straddle only needs to be resting when
   the print lands.  Default matches news.STOP_LEAD_S. */
function newsStopLeadS(){const v=NW.sel.stop_lead;
  return (v==null||v===''||!isFinite(Number(v)))?5:Math.max(0,Math.min(600,Number(v)))}
/* Lot per resting stop in STOP ORDER mode.  Its own field, defaulting to
   the market lot: a straddle often wants a different size than the market
   entry beside it, and news.stopexe sends exactly this lot on every leg. */
function newsStopLot(){
  const v=NW.sel.stop_lot,l=Number(NW.sel.lot);
  const n=(v==null||v===''||!isFinite(Number(v)))?l:Number(v);
  return (!isFinite(n)||n<=0)?0.01:Math.min(100,Number(n))
}
function newsPaintWindow(){const w=$id('newsWin');
  if(w)w.textContent=(NW.sel.mode==='stop_order'
    ?'stops T-'+newsStopLeadS()+'s':'T-'+newsLeadS()+'s')+
    ' → T+'+newsLagS()+'s'}
function newsPickTiming(){
  const o=$id('newsOpenS'),c=$id('newsCloseS');
  if(o)NW.sel.open_s=Math.max(0,Math.min(600,parseFloat(o.value)||0));
  if(c)NW.sel.close_s=Math.max(1,Math.min(3600,parseFloat(c.value)||21));
  newsPaintWindow();newsPaintQuote();newsPaintTradeBtn();newsTick()
}
function newsPaintAcc(){
  [1,2].forEach(function(n){
    const b=$id('newsAcc'+n);if(b)b.classList.toggle('blue',n===NW.acc)
  })
}
function newsPaintSide(){
  const buy=$id('newsSideBuy'),sell=$id('newsSideSell');
  if(buy)buy.classList.toggle('blue',NW.sel.side==='BUY');
  if(sell)sell.classList.toggle('blue',NW.sel.side==='SELL')
}
function newsPaintMode(){
  const fixed=$id('newsSizeOrders'),full=$id('newsSizeFull');
  const stop=$id('newsSizeStop');
  if(fixed)fixed.classList.toggle('on',NW.sel.mode==='orders');
  if(full)full.classList.toggle('on',NW.sel.mode==='full_margin');
  if(stop)stop.classList.toggle('on',NW.sel.mode==='stop_order');
  const max=$id('newsMax');if(max)max.innerHTML=newsMarginText();
  /* The market entry's lead is not what governs a straddle: STOP ORDER has
     its own SET field inside the card, so hide the market one in that mode. */
  const ow=$id('newsOpenWrap'),lw=$id('newsLotWrap');
  if(ow)ow.style.display=(NW.sel.mode==='stop_order')?'none':'';
  if(lw)lw.style.display=(NW.sel.mode==='stop_order')?'none':'';
  newsPaintWindow();
  newsPaintTradeBtn()
}
function newsSetSide(s){
  NW.sel.side=(s==='SELL')?'SELL':'BUY';
  newsPaintSide();newsPaintQuote();newsRefreshMargin()
}
function newsSetMode(m){
  NW.sel.mode=(m==='full_margin')?'full_margin':
    ((m==='stop_order')?'stop_order':'orders');
  newsPaintMode();newsPaintQuote();newsRefreshMargin();
  if(NW.sel.mode==='stop_order')newsRefreshSpread()
}
function newsSpreadChip(){
  const s=NW.spread;
  if(!s||!s.known)return '<span class="chip">SPREAD <b>probe...</b></span>';
  const sp=Number(s.spread_pips||0);
  const gap=(s.gap_pips!=null)?Number(s.gap_pips):null;
  const warn=s.widened||s.spike;
  return '<span class="chip"'+(warn?' style="color:#ffc44d"':'')+'>SPREAD <b>'+
    sp.toFixed(2)+'p</b>'+(gap!=null?' · GAP <b>'+gap.toFixed(1)+'p</b>':'')+
    (s.spike?' · SPIKE':'')+'</span>'
}
function newsRefreshSpread(){
  clearTimeout(NW.spreadTimer);
  if(NW.sel.mode!=='stop_order'||!NW.sel.symbol)return;
  NW.spreadTimer=setTimeout(async function(){
    try{
      const j=await api('/api/news/spread?account='+NW.acc+
        '&symbol='+encodeURIComponent(NW.sel.symbol)+
        '&gap_pips='+encodeURIComponent(NW.sel.gap_pips));
      NW.spread=j;
    }catch(e){NW.spread=null}
    newsPaintQuote()
  },250)
}
function newsSetAcc(n){
  NW.acc=(+n===2)?2:1;NW.sel.symbol='';NW.margin=null;NW.spread=null;
  newsPaintAcc();newsPaintPlans();newsQuotes()
}
function newsRefreshMargin(){
  clearTimeout(NW.marginTimer);
  if(!NW.sel.symbol)return;
  NW.marginTimer=setTimeout(async function(){
    try{
      const j=await api('/api/news/margin?account='+NW.acc+
        '&symbol='+encodeURIComponent(NW.sel.symbol)+
        '&side='+encodeURIComponent(NW.sel.side)+
        '&lot='+encodeURIComponent(NW.sel.lot));
      NW.margin=j;
    }catch(e){
      NW.margin={known:false}
    }
    const max=$id('newsMax');if(max)max.innerHTML=newsMarginText();
    if(NW.sel.mode==='full_margin')newsPaintQuote()
  },250)
}
function newsPaintQuote(){
  const box=$id('newsQuote');if(!box)return;
  const rows=NW.quotes[NW.acc]||[];
  const r=rows.find(function(x){return x.symbol===NW.sel.symbol});
  if(!r){
    box.innerHTML='<span class="chip">QUOTE <b>-</b></span>'+
      '<span class="mut" style="font-size:10px">'+(NW.sel.symbol?
      'not in the probed feed - pick an exact symbol from the list':
      'the broker probe has no tradeable symbol with a live quote on this account')+
      '</span>';
    return
  }
  const dig=(r.digits==null)?5:parseInt(r.digits,10);
  const spr=(r.ask&&r.bid)?(r.ask-r.bid).toFixed(dig):'-';
  const stop=NW.sel.mode==='stop_order';
  const size=(NW.sel.mode==='full_margin')
    ? newsAutoLabel()
    : (stop?(Number(NW.sel.stops||1)+'× BUY+SELL')
            :(Number(NW.sel.positions||1)+'x'));
  box.innerHTML='<span class="chip">BID <b>'+esc(r.bid)+'</b></span>'+
    '<span class="chip">ASK <b>'+(r.ask==null?'-':esc(r.ask))+'</b></span>'+
    '<span class="chip">SPREAD <b>'+esc(spr)+'</b></span>'+
    '<span class="chip">SIDE <b>'+esc(stop?'BUY+SELL':NW.sel.side)+'</b></span>'+
    '<span class="chip">SIZE <b>'+esc(size)+'</b></span>'+
    (stop?'<span class="chip">LOT <b>'+newsStopLot().toFixed(2)+'</b></span>'+
      '<span class="chip">GAP <b>'+Number(NW.sel.gap_pips||0).toFixed(1)+'p</b></span>'+
      '<span class="chip">TP <b>'+Number(NW.sel.tp_pips||0).toFixed(1)+'p</b></span>'+
      newsSpreadChip():'')+
    '<span class="chip">WINDOW <b>T-'+(stop?newsStopLeadS():newsLeadS())+'s → T+'+
    newsLagS()+'s</b></span>'+
    '<span class="mut" style="font-size:10px">'+esc(NW.qsrc||'')+'</span>';
  newsPaintTradeBtn()
}
function newsPaintTradeBtn(){
  const b=$id('newsTradeBtn');if(!b)return;
  const fm=NW.sel.mode==='full_margin', stop=NW.sel.mode==='stop_order';
  b.textContent=stop?('TRADE STOPS ×'+Number(NW.sel.stops||1)):
    ('TRADE '+NW.sel.side+' '+
     (fm?newsAutoLabel():('x'+Number(NW.sel.positions||1))));
  b.classList.toggle('fm',fm);
  const lead=stop?newsStopLeadS():newsLeadS(),lag=newsLagS();
  b.title=stop?('STOP ORDER: arms ' +Number(NW.sel.stops||1)+' BUY STOP(S) + '+
    Number(NW.sel.stops||1)+' SELL STOP(S) @ '+newsStopLot().toFixed(2)+
    ' lot each at T-'+lead+' s, '+Number(NW.sel.gap_pips||0).toFixed(1)+
    ' pips apart across both levels, TP '+Number(NW.sel.tp_pips||0).toFixed(1)+
    ' pips; the probe widens the gap if the live spread is wider. Mandatory close/delete at T+'+lag+' s')
    :(fm?('FULL MARGIN: splits the whole free margin across up to 5 large step-aligned positions plus smaller top-ups in the same batch, opens at T-'+lead+' s, mandatory close at T+'+lag+' s')
    :('fixed position count: opens at T-'+lead+' s, mandatory close at T+'+lag+' s'))
}
async function newsTrade(){
  const e=newsEvent();
  if(!e){toast('no event selected - slide to one first',false);return}
  if(NW.busy)return;
  const rows=NW.quotes[NW.acc]||[];
  if(!rows.some(function(r){return r.symbol===NW.sel.symbol})){
    toast('pick an exact quote from the probed feed first',false);return}
  if(NW.sel.mode==='orders'&&(Number(NW.sel.positions||0)<1)){
    toast('set at least one position',false);return}
  NW.busy=true;
  const btn=$id('newsTradeBtn');if(btn)btn.disabled=true;
  const stopMode=NW.sel.mode==='stop_order';
  try{
    const j=await post('/api/news/plan',{account:NW.acc,symbol:NW.sel.symbol,
      lot:stopMode?newsStopLot():parseFloat(NW.sel.lot),side:NW.sel.side,mode:NW.sel.mode,
      positions:Number(stopMode?NW.sel.stops:NW.sel.positions||1),
      gap_pips:stopMode?Number(NW.sel.gap_pips||0):undefined,
      tp_pips:stopMode?Number(NW.sel.tp_pips||0):undefined,
      stop_before_s:stopMode?newsStopLeadS():undefined,
      open_before_s:newsLeadS(),close_after_s:newsLagS(),
      event:{dt:e.dt,dt_ms:e.dt_ms,currency:e.currency,
      impact:e.impact,title:e.title,forecast:e.forecast,previous:e.previous,
      country:e.country}});
    toast(j.detail||'news trade armed',true);
    newsLoadPlans()
  }catch(err){toast('NEWS: '+err.message,false)}
  finally{NW.busy=false;if(btn)btn.disabled=false;newsPaintTradeBtn()}
}
async function newsLoadPlans(){
  if(!NW.open)return;
  NW.plansTs=Date.now();
  try{
    const j=await api('/api/news/plans',{poll:1});
    const rows=j.plans||[];
    const sig=JSON.stringify(rows);
    if(sig!==NW.plansSig){NW.plansSig=sig;NW.plans=rows;newsPaintPlans()}
  }catch(e){}
}
/* "open 15:59:55 · close 16:00:21 local" from the exact times the scheduler
   will use (open_ms / close_ms), so the operator can check a plan against
   the offsets they set instead of trusting the T-5s chips.  The event time
   on this row is local too - the UTC copy lives in the event card above. */
function newsPlanClock(p){
  const ev=Number(p.event_ms||0);if(!ev)return '';
  const lead=newsPlanLead(p);
  const lag=Number(p.close_lag_s!=null?p.close_lag_s:21);
  const openMs=Number(p.open_ms!=null?p.open_ms:ev-lead*1000);
  const closeMs=Number(p.close_ms!=null?p.close_ms:ev+lag*1000);
  const hm=function(ms){const d=new Date(ms);return String(d.getHours()).padStart(2,'0')+
    ':'+String(d.getMinutes()).padStart(2,'0')+':'+String(d.getSeconds()).padStart(2,'0')};
  return 'open '+hm(openMs)+' \u00b7 close '+hm(closeMs)+' local'}
function newsPaintPlans(){
  const box=$id('newsPlans');if(!box)return;
  const rows=(NW.plans||[]).filter(function(p){
    return String(p.account)===String(NW.acc)||
      ['scheduled','arming','armed','closing'].indexOf(String(p.status))>=0
  });
  if(!rows.length){
    box.innerHTML='<span class="mut" style="font-size:10px">no news trade '+
      'armed - TRADE '+(NW.sel.mode==='stop_order'?'arms the stops at T-':
        'opens the selected release at T-')+
      (NW.sel.mode==='stop_order'?newsStopLeadS():newsLeadS())+
      ' s and closes at T+'+newsLagS()+' s</span>';
    return
  }
  box.innerHTML=rows.map(function(p){
    const t=new Date(p.event_ms);
    const st=String(p.status||'');
    const bad=/fail|expired|cancel/.test(st);
    const ev=p.event||{};
    const stopOrder=String(p.mode||'')==='stop_order';
    const side=stopOrder?'BOTH':String(p.side||'BUY').toUpperCase();
    const size=newsPlanSize(p);
    const canCancel=!p.fired_ms&&['scheduled','arming'].indexOf(st)>=0;
    return '<div class="prow"><span class="st'+(bad?' bad':'')+'">'+esc(st)+
      '</span><span class="mono">'+esc(p.symbol)+'</span>'+
      '<span class="side '+esc(side)+'">'+esc(side)+'</span>'+
      '<span class="mut">'+esc(size)+'</span>'+
      '<span class="mut">'+esc(t.toLocaleTimeString('en-GB'))+'</span>'+
      '<span class="chip">T-'+newsPlanLead(p)+
      's → T+'+Number(p.close_lag_s!=null?p.close_lag_s:21)+'s</span>'+
      '<span class="mono" style="font-size:10px">'+esc(newsPlanClock(p))+'</span>'+
      '<span class="mut" style="flex:1;min-width:110px;overflow:hidden;'+
      'text-overflow:ellipsis;white-space:nowrap">'+esc(ev.title||'')+'</span>'+
      (canCancel?'<button class="xbtn" data-plan="'+esc(p.id)+'">CANCEL</button>':'')+
      '</div>'
  }).join('');
  for(const b of box.querySelectorAll('button[data-plan]'))
    b.onclick=function(){newsCancel(this.getAttribute('data-plan'))}
}
async function newsCancel(id){
  try{
    const j=await post('/api/news/cancel',{id:String(id)});
    toast(j.detail||('news plan #'+id+' cancelled'),true);
    newsLoadPlans()
  }catch(e){toast(e.message,false)}
}
$id('newsBg').addEventListener('click',function(e){
  if(e.target===this)closeNews()
});
"""

# Account Integration moved to its own page (front.render_accounts); the
# trading panel no longer carries it, so its engine UI/JS lives here.
ENGINE_JS = """
/* ---------------- account integration engine ---------------- */
let ENG=null,ENGOPS=null;
function engState(s){
 if(s.running){const tgt=(s.running.args||{}).login||'';
  return '<span style="color:var(--yellow,#eab308)">● '+esc(s.running.op)+
   (tgt?' '+esc(tgt):'')+'…</span>'}
 /* verified only means MT5's own journal proves the login - it says
    nothing about the EA. An authorized account with no feed has no
    balance, no positions and cannot trade, so never label it "synced". */
 if(s.no_ea)return '<span style="color:#ef4444">● authorized - EA NOT RUNNING</span>';
 if(s.syncing)return '<span style="color:var(--yellow,#eab308)">● authorized - syncing</span>';
 if(s.verified&&s.feed_age_s!=null&&s.feed_age_s<5)return '<span style="color:#22c55e">● synced</span>';
 if(s.verified)return '<span style="color:var(--yellow,#eab308)">● authorized - NO FEED</span>';
 if(s.phantom)return '<span style="color:#ef4444">● NOT LOGGED IN</span>';
 if(s.login)return '<span style="color:var(--yellow,#eab308)">● adopted '+esc(s.login)+'</span>';
 return '<span class="mut">○ logged out</span>'}
function engMode(s){
 if(!s.mode)return '';
 const live=String(s.mode).toLowerCase()==='live';
 const demo=String(s.mode).toLowerCase()==='demo';
 const col=live?'#ef4444':(demo?'#22c55e':'#eab308');
 return ' <span style="color:'+col+';font-weight:700">['+esc(String(s.mode).toUpperCase())+']</span>'}
function engRender(){
 if(!ENG)return;
 const slots=ENG.slots||[];
 $id('engSlots').innerHTML=slots.map(s=>{
  const srv=s.want_server||s.server||'?';
  /* An unknown trade server with no access point can never connect: MT5
     echoes the requested login but dials nothing. Say so here instead of
     letting the row look 'adopted'. */
  const warn=s.want_unreachable
   ?'<div class="mut sub" style="width:100%;color:#ef4444;padding-top:4px">'+
    'MT5 has never seen server '+esc(srv)+' and has no access point - '+
    'logins to it cannot connect '+
    '<button class="btn mini blue" onclick="engApOpen(\\''+esc(srv)+'\\')">ADD ACCESS POINT</button></div>'
   :(s.no_ea?'<div class="mut sub" style="width:100%;color:#ef4444;padding-top:4px">'+
     'MT5 accepted '+esc(s.login||srv)+' on '+esc(srv)+', but this server sends no '+
     'bars/ticks here, so SpotDump never starts: no balance, no positions, no '+
     'trading. Market Watch quotes alone are not enough - the chart must print.'+
     '</div>'
   :(s.access_point?'<div class="mut sub" style="width:100%;padding-top:4px">'+
     'via access point '+esc(s.access_point)+'</div>':''));
  return '<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;'+
   'padding:10px;background:var(--panel)">'+
   '<b>T'+s.terminal+'</b>'+
   '<span class="mono">'+esc(s.login||'-')+'</span>'+engMode(s)+
   '<span class="mut sub">'+esc(s.server||'-')+'</span>'+
   '<span class="mut sub">'+esc(s.broker||'-')+'</span>'+
   '<span class="sub">bal '+esc(s.balance||'-')+'</span>'+
   '<span class="sub">eq '+esc(s.equity||'-')+'</span>'+
   '<span class="mut sub">feed '+(s.feed_age_s!=null?s.feed_age_s+'s':'-')+'</span>'+
   '<span class="spacer" style="flex:1"></span>'+engState(s)+
   '<button class="btn mini" onclick="engLogin('+s.terminal+')">LOGIN</button>'+
   '<button class="btn mini" onclick="engAdopt('+s.terminal+')">ADOPT</button>'+
   '<button class="btn mini" onclick="engRestart('+s.terminal+')">RESTART</button>'+
   '<button class="btn mini danger" onclick="engLogout('+s.terminal+')">LOGOUT</button>'+
   warn+'</div>'}).join('');
 const busy=(ENG.slots||[]).some(s=>s.running);
 const chip=$id('engBusy');
 chip.textContent=busy?'SYNCING':'IDLE';
 chip.style.color=busy?'var(--yellow,#eab308)':'';}
let ENG_SIG='',ENG_TIMER=null;
async function engPoll(){
 try{const j=await api('/api/engine/status');
  /* Rebuilding this block on every 2 s poll re-created the whole terminal
     list and every button while the operator was mid-click.  Repaint only
     when the status actually moved, and while a login/restart is running
     poll faster so the switch reports progress instead of sitting still. */
  const sig=JSON.stringify({slots:j.slots,ops:j.ops});
  if(sig!==ENG_SIG){ENG_SIG=sig;ENG=j;ENGOPS=j.ops||[];engRender()}}
 catch(e){/* supervisor may be down - keep the last frame */}
 finally{
  clearTimeout(ENG_TIMER);
  const busy=((ENG&&ENG.ops)||[]).length>0;
  /* tighter while an op runs: the switch should feel like it is moving */
  ENG_TIMER=setTimeout(engPoll,busy?350:2000)}}
function engRefresh(){engPoll();toast('engine status refreshed',true)}
async function engAct(path,body){
 try{const j=await post(path,body);
  toast(j.detail||'executed',true);engPoll();return j}
 catch(e){toast(e.message,false);return null}}
async function engAdopt(t){await engAct('/api/engine/adopt',{terminal:t})}
async function engRestart(t){await engAct('/api/engine/restart',{terminal:t})}
async function engLogout(t){
 if(!confirm('Log terminal '+t+' out and scrub its stored credentials?'))return;
 await engAct('/api/engine/logout',{terminal:t})}
/* inline login form: replaces the old blocking prompt() chain so the
   operator can pick a saved account, see the server, and keep the whole
   panel responsive while the terminal restarts into the new account. */
let ENGFORM_T=null;
async function engFillKnown(){
 const sel=$id('engKnownIn');if(!sel)return;
 try{const j=await api('/api/engine/accounts');
  const accs=(j.accounts||[]);
  sel.innerHTML='<option value="">- pick a saved account -</option>'+
   accs.map(a=>'<option value="'+esc(a.login)+'" data-server="'+esc(a.server||'')+'" '+
     'data-pw="'+(a.has_password?'1':'0')+'">'+esc(a.login)+
     (a.server?' \u00b7 '+esc(a.server):'')+(a.has_password?' \u00b7 saved pw':' \u00b7 no pw')+
     (a.label?' \u00b7 '+esc(a.label):'')+'</option>').join('');
 }catch(e){/* keep an empty picker if the book is unavailable */}}
function engPickKnown(){
 const sel=$id('engKnownIn');const o=sel.options[sel.selectedIndex];
 if(!o||!o.value)return;
 $id('engLoginIn').value=o.value;
 $id('engServerIn').value=o.getAttribute('data-server')||'';
 $id('engPassIn').value='';
 const fb=$id('engFeedback');
 fb.textContent=(o.getAttribute('data-pw')==='1')
  ?'saved password will be used - leave the password blank'
  :'no saved password - type the password to log in';
 fb.className='feedback'}
function engOpenForm(t){
 ENGFORM_T=t;
 $id('engFormT').textContent=String(t);
 $id('engForm').style.display='';
 $id('engFeedback').textContent='';
 $id('engFeedback').className='feedback';
 engFillKnown();
 const f=$id('engLoginIn');if(f)f.focus()}
function engCloseForm(){
 ENGFORM_T=null;$id('engForm').style.display='none'}
/* access point: the one-time fix for a broker MT5 does not list yet. */
let ENGAP_SERVER=null;
function engApOpen(server){
 ENGAP_SERVER=server;
 $id('engApServer').textContent=server;
 $id('engApForm').style.display='';
 $id('engApFeedback').textContent='';
 $id('engApFeedback').className='feedback';
 const f=$id('engApAddrIn');if(f){f.value='';f.focus()}}
function engApClose(){ENGAP_SERVER=null;$id('engApForm').style.display='none'}
async function engApSubmit(){
 if(ENGAP_SERVER==null)return;
 const addr=($id('engApAddrIn').value||'').trim();
 const fb=$id('engApFeedback');
 if(!addr){fb.textContent='host:port is required (e.g. mt5.cxmdirect.com:443)';
  fb.className='feedback err';return}
 fb.textContent='saving...';fb.className='feedback';
 try{const j=await post('/api/engine/access-point',
   {server:ENGAP_SERVER,access_point:addr});
  fb.textContent='';fb.className='feedback ok';
  toast(j.detail||'access point saved',true);engApClose();engPoll()}
 catch(e){fb.textContent=e.message;fb.className='feedback err'}}
async function engSubmitLogin(){
 if(ENGFORM_T==null)return;
 const login=($id('engLoginIn').value||'').trim();
 const server=($id('engServerIn').value||'').trim();
 const password=$id('engPassIn').value||'';
 const fb=$id('engFeedback');
 if(!login){fb.textContent='account number is required';
  fb.className='feedback err';return}
 if(!server){fb.textContent='server is required (e.g. HFM-Real or MetaQuotes-Demo)';
  fb.className='feedback err';return}
 fb.textContent='logging in...';fb.className='feedback';
 toast('switching terminal '+ENGFORM_T+' to '+login+'…',true);
 const j=await engAct('/api/engine/login',{terminal:ENGFORM_T,login:login,
  password:password,server:server});
 if(j){fb.textContent='';fb.className='feedback ok';engCloseForm();engPollSaved()}}
function engLogin(t){engOpenForm(t)}
/* ---------- saved accounts: store once, log in with one click ---------- */
let ENGSAVED=null;
function engSavedRender(){
 const box=$id('engSaved');if(!box)return;
 if(!ENGSAVED){box.innerHTML='<div class="empty">loading...</div>';return}
 if(!ENGSAVED.length){box.innerHTML='<div class="empty">no saved accounts yet - press + SAVE ACCOUNT</div>';return}
 box.innerHTML=ENGSAVED.map(a=>
  '<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;'+
   'padding:10px;background:var(--panel)">'+
   '<b class="mono">'+esc(a.login)+'</b>'+
   '<span class="mut sub">'+esc(a.server||'-')+'</span>'+
   (a.label?'<span class="sub">'+esc(a.label)+'</span>':'')+
   '<span class="sub" style="color:'+(a.has_password?'#22c55e':'#eab308')+'">'+
    (a.has_password?'● pw saved':'○ no pw')+'</span>'+
   '<span class="spacer" style="flex:1"></span>'+
   '<button class="btn mini blue" onclick="engSavedLogin(\\''+esc(a.login)+'\\',1)">T1 LOGIN</button>'+
   '<button class="btn mini blue" onclick="engSavedLogin(\\''+esc(a.login)+'\\',2)">T2 LOGIN</button>'+
   '<button class="btn mini" onclick="engSavedEdit(\\''+esc(a.login)+'\\')">EDIT</button>'+
   '<button class="btn mini danger" onclick="engSavedDel(\\''+esc(a.login)+'\\')">DEL</button>'+
  '</div>').join('')}
async function engPollSaved(){
 try{const j=await api('/api/engine/accounts',{poll:1});
  ENGSAVED=j.accounts||[];engSavedRender()}catch(e){}}
async function engSavedLogin(login,t){
 const a=(ENGSAVED||[]).find(x=>String(x.login)===String(login));
 if(!a||!a.has_password){
  /* No stored password: open the inline login form prefilled instead of
     sending an empty one and failing with "password is required". */
  engOpenForm(t);
  $id('engLoginIn').value=login;
  $id('engServerIn').value=(a&&a.server)||'';
  $id('engPassIn').value='';
  const fb=$id('engFeedback');
  if(fb){fb.textContent='this account has no saved password - type it once';
   fb.className='feedback'}
  return}
 toast('switching terminal '+t+' to '+login+'…',true);
 await engAct('/api/engine/login',{terminal:t,login:login,
  password:'',server:''})}
async function engSavedDel(login){
 const j=await engAct('/api/engine/forget',{login:login});
 if(j)engPollSaved()}
function engToggleSave(hide){
 const f=$id('engSaveForm');if(!f)return;
 f.style.display=(hide||f.style.display!=='none')?'none':'';
 if(f.style.display!=='none'){
  $id('engSaveFeedback').textContent='';
  $id('engSaveFeedback').className='feedback';
  const l=$id('engSaveLoginIn');if(l)l.focus()}}
function engSavedEdit(login){
 const a=(ENGSAVED||[]).find(x=>String(x.login)===String(login));
 if(!a)return;
 $id('engSaveLoginIn').value=a.login;
 $id('engSaveServerIn').value=a.server||'';
 $id('engSavePassIn').value='';
 $id('engSaveLabelIn').value=a.label||'';
 const f=$id('engSaveForm');if(f)f.style.display='';
 $id('engSaveFeedback').textContent=a.has_password
  ?'leave the password blank to keep the saved one'
  :'no saved password - type one to store it';
 $id('engSaveFeedback').className='feedback'}
async function engSaveSubmit(){
 const login=($id('engSaveLoginIn').value||'').trim();
 const server=($id('engSaveServerIn').value||'').trim();
 const password=$id('engSavePassIn').value||'';
 const label=($id('engSaveLabelIn').value||'').trim();
 const fb=$id('engSaveFeedback');
 if(!/^\\d+$/.test(login)){fb.textContent='account number must be digits';
  fb.className='feedback err';return}
 if(!server){fb.textContent='server is required (e.g. FxPro-MT5)';
  fb.className='feedback err';return}
 fb.textContent='saving...';fb.className='feedback';
 try{const j=await post('/api/engine/save',{login:login,server:server,
   password:password,label:label});
  fb.textContent='';fb.className='feedback ok';
  $id('engSaveLoginIn').value='';$id('engSavePassIn').value='';
  $id('engSaveLabelIn').value='';
  toast(j.detail||'saved',true);engPollSaved();engFillKnown()}
 catch(e){fb.textContent=e.message;fb.className='feedback err'}}
engPoll();
engPollSaved();setInterval(engPollSaved,10000);
"""

ACCOUNTS_JS = COMMON_JS + ENGINE_JS

def render_panel() -> str:
    return _render_page(PANEL_TMPL, css=CSS, js=PANEL_JS)

def render_accounts() -> str:
    return _render_page(ACCOUNTS_TMPL, css=CSS, js=ACCOUNTS_JS)

ACCOUNTS_TMPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, user-scalable=no, viewport-fit=cover">
<title>MT5 TERMINAL - ACCOUNTS</title>
<style>{{ css|safe }}</style></head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="sb-brand"><div class="logo"></div>MT5<b>//</b>TERM</div>
    <div class="sb-sub">trading terminal</div>
    <div class="sb-section">Workspace</div>
    <a class="sb-item" href="/"><span class="ic">◈</span>Dashboard</a>
    <a class="sb-item on" href="/accounts"><span class="ic">◫</span>Accounts</a>
    <a class="sb-item" href="/panel"><span class="ic">▣</span>Trading Panel</a>
    <a class="sb-item" href="/scheduled"><span class="ic">◇</span>Scheduled Trades</a>
    <a class="sb-item" href="/charts"><span class="ic">▤</span>Charts</a>
    <a class="sb-item" href="/factory"><span class="ic">◈</span>Factory</a>
    <div class="sb-foot">SPOTDUMP EA · v2</div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div>
        <div class="page-title">ACCOUNTS</div>
        <div class="page-sub">account integration · saved accounts · two terminal slots</div>
      </div>
      <div class="spacer"></div>
      <div class="status-pill" id="sysPill"><span class="dot" id="sysdot"></span>
        <span id="sysLbl"></span></div>
      <div id="clock" class="mono"></div>
    </header>
    <div class="wrap">
      <section class="panel" id="engineCard">
        <div class="sect"><h4>Account Integration</h4>
          <div class="right">
            <span class="chip" id="engBusy">IDLE</span>
            <button class="btn mini" onclick="engRefresh()">REFRESH</button>
          </div></div>
        <div class="tblwrap" id="engSlots"><div class="empty">loading...</div></div>
        <div class="sect"><h4>Saved accounts</h4>
          <div class="right"><button class="btn mini blue" onclick="engToggleSave()">+ SAVE ACCOUNT</button></div></div>
        <div class="tblwrap" id="engSaved"><div class="empty">loading...</div></div>
        <div id="engSaveForm" style="display:none;margin-top:4px;
          padding-top:10px">
          <div class="frow" style="margin-top:8px">
            <div class="fgroup" style="grid-column:span 2"><label>Account number</label>
              <input id="engSaveLoginIn" type="text" inputmode="numeric" autocomplete="off" placeholder="e.g. 51234567"></div>
            <div class="fgroup" style="grid-column:span 2"><label>Server</label>
              <input id="engSaveServerIn" type="text" autocomplete="off" placeholder="FxPro-MT5 / HFM-Real"></div>
            <div class="fgroup" style="grid-column:span 2"><label>Password</label>
              <input id="engSavePassIn" type="password" autocomplete="new-password" placeholder="saved password"></div>
            <div class="fgroup" style="grid-column:span 2"><label>Label (optional)</label>
              <input id="engSaveLabelIn" type="text" autocomplete="off" placeholder="e.g. FxPro live"></div>
          </div>
          <div class="feedback" id="engSaveFeedback"></div>
          <div class="frow" style="margin-top:6px">
            <button class="btn blue" style="grid-column:span 2" onclick="engSaveSubmit()">SAVE</button>
            <button class="btn" style="grid-column:span 2" onclick="engToggleSave(true)">CANCEL</button>
          </div>
          <div class="body mut" style="font-size:11px;padding-top:6px">
            saving never touches a terminal - it just stores the info so the
            account can be logged in later with one click (T1 / T2).</div>
        </div>
        <style>
          /* compact switch sheet: it used to be a full-width form that
             pushed the saved list down for a two-field switch */
          #engForm,#engApForm{max-width:360px;background:var(--panel2);
            border:1px solid var(--panel3);border-radius:10px;
            padding:8px 10px 10px;margin-top:10px}
          #engForm .sect,#engApForm .sect{padding:0 0 4px}
          #engForm .frow,#engApForm .frow{grid-template-columns:1fr 1fr;gap:6px}
          #engForm .fgroup,#engApForm .fgroup{grid-column:auto}
          #engForm .fgroup.full,#engApForm .fgroup.full{grid-column:1 / -1}
          #engForm input,#engForm select,#engApForm input{
            padding:5px 7px;font-size:12px;height:auto}
          #engForm .btn,#engApForm .btn{padding:6px 10px;font-size:11px}
          #engForm .feedback,#engApForm .feedback{margin-top:4px;
            min-height:14px;font-size:11px}
        </style>
        <div id="engForm" style="display:none">
          <div class="sect"><h4>Log in - Terminal <span id="engFormT">1</span></h4>
            <div class="right"><button class="btn mini" onclick="engCloseForm()">CANCEL</button></div></div>
          <div class="frow" style="margin-top:2px">
            <div class="fgroup full"><label>Saved account</label>
              <select id="engKnownIn" onchange="engPickKnown()"><option value="">- pick a saved account -</option></select></div>
            <div class="fgroup"><label>Account</label>
              <input id="engLoginIn" type="text" inputmode="numeric" autocomplete="off" placeholder="51234567"></div>
            <div class="fgroup"><label>Server</label>
              <input id="engServerIn" type="text" autocomplete="off" placeholder="HFM-Real"></div>
            <div class="fgroup full"><label>Password</label>
              <input id="engPassIn" type="password" autocomplete="current-password" placeholder="blank = saved password"></div>
          </div>
          <div class="feedback" id="engFeedback"></div>
          <div class="frow" style="margin-top:6px">
            <button class="btn blue" style="grid-column:1 / -1" onclick="engSubmitLogin()">LOG IN</button>
          </div>
        </div>
        <div id="engApForm" style="display:none">
          <div class="sect"><h4>Access point for <span id="engApServer">-</span></h4>
            <div class="right"><button class="btn mini" onclick="engApClose()">CANCEL</button></div></div>
          <div class="frow" style="margin-top:2px">
            <div class="fgroup full"><label>host:port</label>
              <input id="engApAddrIn" type="text" autocomplete="off" placeholder="mt5.cxmdirect.com:443"></div>
          </div>
          <div class="feedback" id="engApFeedback"></div>
          <div class="frow" style="margin-top:6px">
            <button class="btn blue" style="grid-column:1 / -1" onclick="engApSubmit()">SAVE</button>
          </div>
          <div class="body mut" style="font-size:10px;padding-top:4px">
            MT5 only dials a server it already lists - host:port teaches it once.</div>
        </div>
        <div class="body mut" style="font-size:11px;padding-top:8px">
          any account (live or demo) into either terminal - TIP: already
          logged in inside MT5? just press ADOPT.</div>
      </section>
    </div>
  </main>
</div>
<div class="toast" id="toast"></div>
<script>{{ js|safe }}</script>
</body></html>"""

SCHEDULED_TMPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, user-scalable=no, viewport-fit=cover">
<title>MT5 TERMINAL - SCHEDULED TRADES</title>
<style>{{ css|safe }}</style></head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="sb-brand"><div class="logo"></div>MT5<b>//</b>TERM</div>
    <div class="sb-sub">trading terminal</div>
    <div class="sb-section">Workspace</div>
    <a class="sb-item" href="/"><span class="ic">\u25c8</span>Dashboard</a>
    <a class="sb-item" href="/accounts"><span class="ic">◫</span>Accounts</a>
    <a class="sb-item" href="/panel"><span class="ic">\u25a3</span>Trading Panel</a>
    <a class="sb-item on" href="/scheduled"><span class="ic">\u25c7</span>Scheduled Trades</a>
    <a class="sb-item" href="/charts"><span class="ic">▤</span>Charts</a>
    <a class="sb-item" href="/factory"><span class="ic">\u25c8</span>Factory</a>
    <div class="sb-foot">SPOTDUMP EA \u00b7 v2</div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div>
        <div class="page-title">SCHEDULED TRADES</div>
        <div class="page-sub">future trades &amp; past-24 h fired log \u00b7 live countdown \u00b7 times are YOUR clock</div>
      </div>
      <div class="spacer"></div>
      <div class="status-pill" id="sysPill"><span class="dot" id="sysdot"></span>
        <span id="sysLbl"></span></div>
      <div id="clock" class="mono"></div>
    </header>
    <div class="wrap">
      <section class="kpi-grid" id="kpiGrid"></section>
      <div class="grid" style="grid-template-columns:1fr;gap:14px">
        <section class="panel">
          <div class="sect"><h4>Schedules</h4>
            <div class="right">
              <span class="chip filter on" id="fltALL" onclick="setFilter('ALL')">ALL <b id="cntALL">0</b></span>
              <span class="chip filter" id="fltACTIVE" onclick="setFilter('ACTIVE')">ACTIVE <b id="cntACTIVE">0</b></span>
              <span class="chip filter" id="fltOFF" onclick="setFilter('OFF')">OFF <b id="cntOFF">0</b></span>
              <button class="btn mini blue" onclick="openModal(1)">+ NEW SCHEDULE</button></div></div>
          <div class="tblwrap" id="schedTbl"><div class="empty">loading...</div></div>
        </section>
        <section class="panel">
          <div class="sect"><h4>Fired Log</h4>
            <div class="right"><button class="btn mini danger" onclick="clearHistory()">CLEAR HISTORY</button>
            <button class="btn mini" id="seeAllBtn" onclick="toggleFired()">SEE ALL</button></div></div>
          <div class="tblwrap" id="firedTbl"><div class="empty">loading...</div></div>
        </section>
      </div>
    </div>
  </main>
</div>
<div class="modal-bg" id="modalBg">
  <div class="modal" id="modalBody"></div>
</div>
<div class="toast" id="toast"></div>
<script>{{ js|safe }}</script>
</body></html>"""

SCHEDULED_JS = COMMON_JS + """
let S=null,F=null,SYS=null,BUILT=false,MODAL_ACC=null,FIRED_EXPANDED=false,FILTER='ALL';
const FIRED_PREVIEW = 20;  // show only last 20 by default
/* next_fire is stored UTC; show the operator their own wall clock */
function localFire(iso){try{return new Date(iso).toLocaleTimeString('en-GB')+
 ' \u00b7 '+new Date(iso).toLocaleDateString('en-GB')}catch(e){return String(iso||'')}}
let NEWS_PLANS=[];
/* News plans load in the background: the schedule table must paint even
   when /api/news/plans is slow (a blocking await here left the section on
   "loading..." forever). */
function loadNewsPlans(){
 return api('/api/news/plans',{poll:1}).then(function(j){
  NEWS_PLANS=j.plans||[];renderSched()
 }).catch(function(){})}
/* fired log = past 24 h only (the server also prunes old rows) */
function fresh24(rows){const cut=Date.now()-86400000;
 return (rows||[]).filter(r=>{try{return new Date(r.at).getTime()>=cut}catch(e){return true}})}
function hhmmss(h,m,s){return String(h).padStart(2,'0')+':'+String(m).padStart(2,'0')+':'+String(s).padStart(2,'0')}
function optRange(a,b,sel){let o='';for(let i=a;i<=b;i++){o+='<option value="'+i+'"'+
 (i==sel?' selected':'')+'>'+String(i).padStart(2,'0')+'</option>'}return o}
/* countdown: 'in 3 s' / 'in 2 m 10 s' / 'in 1 h 03 m' / 'tomorrow' */
function countdown(iso){try{const t=new Date(iso),now=new Date();
 let ds=Math.round((t-now)/1000);if(isNaN(ds))return '';
 if(ds<0)return 'due';
 if(ds>=86400)return 'tomorrow';
 const hh=Math.floor(ds/3600),mm=Math.floor(ds%3600/60),ss=ds%60;
 return 'in '+(hh?hh+' h '+String(mm).padStart(2,'0')+' m':(mm?mm+' m '+String(ss).padStart(2,'0')+' s':ss+' s'))}catch(e){return ''}}
function setFilter(f){FILTER=f;
 for(const k of ['ALL','ACTIVE','OFF']){const el=$id('flt'+k);
  if(el)el.className='chip filter'+(k===f?' on':'')}
 renderSched()}
function renderKpis(){
  /* count the news plans too - a stop-order straddle is exactly the kind
     of "armed & counting down" trade this card is about. */
  const active=(S||[]).filter(s=>s.active).length+
   (NEWS_PLANS||[]).filter(isNewsActive).length;
  const fired=fresh24(F).length;
  const ok=fresh24(F).filter(r=>r.ok).length;
  const cards=[
   {k:'ACTIVE SCHEDULES',v:String(active),c:'',sub:'armed & counting down'},
   {k:'FIRED TOTAL',v:String(fired),c:'',sub:'executions in past 24 h'},
   {k:'FIRED OK',v:String(ok),c:'up',sub:'successful executions'},
   {k:'FIRED ERR',v:String(fired-ok),c:fired>ok?'down':'',sub:'failed executions'},
  ];
  $id('kpiGrid').innerHTML=cards.map(c=>
   '<div class="kpi"><div class="k">'+c.k+'</div>'+
   '<div class="v '+(c.c||'')+'">'+c.v+'</div>'+
   '<div class="sub">'+(c.sub||'')+'</div></div>').join('')}
/* Live full-margin preview for the schedule table (cached ~30 s).  The plan
   itself re-sizes from free margin at T-5 s, so this is a forecast, not a
   locked size - but it is the number the operator was shown when arming. */
let NEWS_EST={},NEWS_EST_Q={};
const NEWS_EST_TTL=30000;
function newsEstKey(p){
  return p.account+'|'+p.symbol+'|'+String(p.side||'BUY').toUpperCase()}
function primeNewsEstimates(list){
  const now=Date.now();
  for(const p of list){
    const k=newsEstKey(p);
    if(NEWS_EST_Q[k])continue;
    const had=NEWS_EST[k];
    if(had&&now-had.ts<NEWS_EST_TTL)continue;
    NEWS_EST_Q[k]=1;
    api('/api/news/margin?account='+encodeURIComponent(p.account)+
        '&symbol='+encodeURIComponent(p.symbol)+
        '&side='+encodeURIComponent(String(p.side||'BUY').toUpperCase())+
        '&lot=0.01')
     .then(function(j){const f=(j&&j.full_margin)||{};
       NEWS_EST[k]={lot:(f.known&&Number(f.lot)>0)?Number(f.lot):null,
                    n:(f.known&&Number(f.positions)>0)?Number(f.positions):null,
                    ts:Date.now()}})
     .catch(function(){NEWS_EST[k]={lot:null,n:null,ts:Date.now()}})
     .then(function(){delete NEWS_EST_Q[k];renderSched()})
  }
}
/* Clock parts of a news plan's entry and mandatory exit: open_ms is the
   release time minus open_lead_s, close_ms is plus close_lag_s.  This page
   speaks the operator's wall clock ("times are YOUR clock"), and the news
   rows used to print UTC here while "next fire" was local - the same plan
   read 3 h apart in neighbouring columns.  Render local and keep the exact
   UTC value in the cell tooltip. */
function newsOpenClose(p){
  const ev=Number(p.event_ms||0),blank={exec_h:'',exec_m:'',exec_s:'',
    close_h:'',close_m:'',close_s:'',exec_utc:'',close_utc:''};
  if(!ev)return blank;
  const lead=newsPlanLead(p);
  const lag=Number(p.close_lag_s!=null?p.close_lag_s:21);
  const o=new Date(Number(p.open_ms!=null?p.open_ms:ev-lead*1000));
  const c=new Date(Number(p.close_ms!=null?p.close_ms:ev+lag*1000));
  if(isNaN(o.getTime())||isNaN(c.getTime()))return blank;
  const utc=function(d){return String(d.getUTCHours()).padStart(2,'0')+':'+
    String(d.getUTCMinutes()).padStart(2,'0')+':'+
    String(d.getUTCSeconds()).padStart(2,'0')};
  return {exec_h:o.getHours(),exec_m:o.getMinutes(),exec_s:o.getSeconds(),
          close_h:c.getHours(),close_m:c.getMinutes(),close_s:c.getSeconds(),
          exec_utc:utc(o),close_utc:utc(c)}}
function isNewsActive(p){
 return ['scheduled','arming','armed','closing'].indexOf(
  String(p.status||'scheduled'))>=0}
/* One news plan -> one table row.  Kept in its own function so a single
   malformed plan can never abort the whole table (it is mapped with a
   per-row try/catch below). */
function newsRow(p){
 const stopOrder=String(p.mode||'')==='stop_order';
 const full=String(p.mode||'orders')==='full_margin';
 const est=(full&&!p.fired_ms)?NEWS_EST[newsEstKey(p)]:null;
 const autoN=(full&&p.fired_ms&&p.exec_positions!=null)
   ? (Math.max(0,Number(p.opened||0))+'/'+Number(p.exec_positions))
   : (est&&est.n!=null?String(est.n):'AUTO');
 const pairs=Number(p.positions!=null?p.positions:(p.orders||1));
 const gap=Number(p.gap_pips||0),tp=Number(p.tp_pips||0);
 const note=stopOrder?(pairs+' BUY STOP + '+pairs+' SELL STOP'+
   (gap?' \u00b7 gap '+gap+'p':'')+(tp?' \u00b7 TP '+tp+'p':'')):'';
 const fireMs=Number(p.open_ms!=null?p.open_ms:p.event_ms);
 return {
  id: 'news-'+p.id,
  news_id: String(p.id),
  news: true,
  account: p.account,
  pair: p.symbol,
  side: stopOrder?'BOTH':String(p.side||'BUY').toUpperCase(),
  auto: full,
  lot: full?(p.exec_lot!=null?p.exec_lot:(est?est.lot:null)):p.lot,
  n_positions: stopOrder?(pairs+'\u00d72'):(full?autoN:pairs),
  note: note,
  ...newsOpenClose(p),
  next_fire: fireMs?new Date(fireMs).toISOString():'',
  active: isNewsActive(p),
  status: String(p.status||'scheduled'),
  closer: p.closer||false,
  cancellable: !p.fired_ms && ['scheduled','arming'].indexOf(
    String(p.status||'scheduled'))>=0,
 };
}
function renderSched(){
  for(const k of ['ALL','ACTIVE','OFF']){const el=$id('flt'+k);
   if(el)el.className='chip filter'+(k===FILTER?' on':'')}
  const newsActive=(NEWS_PLANS||[]).filter(isNewsActive).length;
  const cnt={ALL:(S||[]).length+(NEWS_PLANS||[]).length,
   ACTIVE:(S||[]).filter(s=>s.active).length+newsActive,
   OFF:(S||[]).filter(s=>!s.active).length+
    ((NEWS_PLANS||[]).length-newsActive)};
  for(const k in cnt){const el=$id('cnt'+k);if(el)el.textContent=String(cnt[k])}
  let rows=S||[];
  if(FILTER==='ACTIVE')rows=rows.filter(s=>s.active);
  if(FILTER==='OFF')rows=rows.filter(s=>!s.active);
  rows=rows.slice().sort((a,b)=>String(a.next_fire||'').localeCompare(String(b.next_fire||'')));
  /* FULL-MARGIN PLANS ARE SIZED AT T-5 s from live free margin; the lot stored
     with the plan is only the 0.01 floor the API requires.  Printing that
     floor in the lot column read like a contradiction next to the NEWS
     panel's "5 x 0.08" preview, so show what the account would open now. */
  primeNewsEstimates((NEWS_PLANS||[]).filter(function(p){
    return String(p.mode||'orders')==='full_margin'&&!p.fired_ms}));
  const newsRows=(NEWS_PLANS||[]).map(function(p){
   try{return newsRow(p)}catch(e){return null}
  }).filter(function(s){return s&&(FILTER==='ALL'||
   (FILTER==='ACTIVE'?s.active:!s.active))});
  window.__retryState={};
  for(const s of rows)if(s.slot_retry)window.__retryState[s.id]=s.slot_retry;
  if(!rows.length&&newsRows.length===0){$id('schedTbl').innerHTML='<div class="empty">'+
   (FILTER==='ACTIVE'?'no active schedules - create one with + NEW SCHEDULE (or arm one +30 s away)':'no schedules here')+'</div>';return}
  const allRows=[...rows,...newsRows].sort((a,b)=>String(a.next_fire||'').localeCompare(String(b.next_fire||'')));
  $id('schedTbl').innerHTML='<table><tr><th>#</th><th>account</th><th>pair</th><th>side</th>'+
   '<th class="num">lot</th><th class="num">x</th><th>open at</th><th>close at</th>'+
   '<th>next fire</th><th>status</th><th></th></tr>'+
   allRows.map(s=>'<tr><td class="mut">'+(s.news?'NEWS':s.id)+
    (s.slot_retry?'<div style="color:#eab308;font-weight:600">RETRYING x'+s.slot_retry.tries+
     ' <span class="cd" data-retry="'+s.id+'"></span></div>':'')+'</td><td>acc'+s.account+'</td>'+
    '<td class="mono"'+(s.note?' title="'+esc(s.note)+'"':'')+'>'+esc(s.pair)+'</td>'+
    '<td><span class="side '+esc(s.side)+'">'+esc(s.side)+'</span></td>'+
    '<td class="num"'+(s.auto?' title="full margin - auto-sized at T-5 s from live free margin"':
     (s.note?' title="volume of EACH resting stop"':''))+'>'+
     (s.auto&&s.lot==null?'AUTO':fmt(s.lot,2))+'</td>'+
    '<td class="num"'+(s.note?' title="'+esc(s.note)+'"':'')+'>'+s.n_positions+'</td>'+
    '<td class="mono" title="'+(s.exec_utc?esc(s.exec_utc)+' UTC':'')+'">'+
     (s.exec_h!==''&&s.exec_h!=null?hhmmss(s.exec_h,s.exec_m,s.exec_s):'-')+'</td>'+
    '<td class="mono" title="'+(s.close_utc?esc(s.close_utc)+' UTC':'')+'">'+
     (s.close_h!==''&&s.close_h!=null?hhmmss(s.close_h,s.close_m,s.close_s):'-')+'</td>'+
    '<td class="mut" style="font-size:11px" data-fire="'+esc(String(s.next_fire||''))+'">'+(s.active?
     '<span class="cd up"></span> \u00b7 ':'')+
    esc(localFire(s.next_fire))+'</td>'+
    '<td>'+(s.news?'<span class="'+(s.active?'up':'mut')+'">'+esc(s.status.toUpperCase())+'</span>'+
     (s.note?'<div class="mut" style="font-size:10px">'+esc(s.note)+'</div>':''):
     (s.active?'<span class="up">ACTIVE</span>':'<span class="mut">OFF</span>'))+'</td>'+
    '<td style="white-space:nowrap">'+
    (s.news?(s.cancellable?'<button class="xbtn" data-news="'+esc(s.news_id)+'" onclick="cancelNewsPlan(this.dataset.news)">CANCEL</button>':'<span class="mut" style="font-size:11px">'+(
      ['firing','armed','closing'].indexOf(s.status)>=0?'CLOSER ON':'')+'</span>'):
     '<button class="xbtn" onclick="editSchedule('+s.id+')">EDIT</button> '+
     '<button class="xbtn" onclick="toggleSchedule('+s.id+','+s.active+')">'+(s.active?'PAUSE':'ARM')+'</button> '+
     '<button class="xbtn" onclick="delSchedule('+s.id+')">DEL</button>')+'</td></tr>').join('')+
    '</table>'}
async function cancelNewsPlan(id){
  try{const j=await post('/api/news/cancel',{id:String(id)});
   toast(j.detail||('news plan #'+id+' cancelled'),true);refresh()}
  catch(e){toast(e.message,false)}}
function renderFired(){
  const all = fresh24(F);
  if(!all.length){$id('firedTbl').innerHTML='<div class="empty">no fired trades in the past 24 h</div>';return}
  /* COLLAPSE N-TUPLE FIRES: a schedule of n positions writes n fired rows
     in the same second - same schedule, pair, side, price - and that block
     read exactly like a duplicate schedule had fired.  Collapse every run
     of identical rows (OK and ERR alike) into ONE row with a 'x N' badge,
     so a 4-position schedule shows a single 4-position fire.  The detail
     string embeds the per-position ticket (price|ticket|volume), so the
     ticket is stripped before comparing - that is the ONLY way OK rows of
     one batch differ. */
  const collapsed=[];
  const stripTicket=(v,t)=>t?String(v||'').split(String(t)).join(''):String(v||'');
  for(const r of all){
   const last=collapsed[collapsed.length-1];
   if(last && last.schedule_id===r.schedule_id &&
      last.account===r.account && last.kind===r.kind &&
      last.pair===r.pair && last.side===r.side &&
      last.ok===r.ok &&
      String(last.at).slice(0,16)===String(r.at).slice(0,16) &&
      stripTicket(last.detail,last.ticket)===stripTicket(r.detail,r.ticket)){
    last._n=(last._n||1)+1}
   else collapsed.push(r)}
  /* "SEE ALL" used to recompute a `show` slice that nothing rendered, so
     the log always painted every row.  Slice the COLLAPSED rows now. */
  const shown=FIRED_EXPANDED?collapsed:collapsed.slice(0,FIRED_PREVIEW);
  const btn=$id('seeAllBtn');
  if(btn)btn.textContent=FIRED_EXPANDED?'SHOW LESS':
   (collapsed.length>FIRED_PREVIEW?'SEE ALL ('+(collapsed.length-FIRED_PREVIEW)+' more)':'SEE ALL');
  $id('firedTbl').innerHTML='<table><tr><th>at</th><th>schedule</th><th>account</th><th>kind</th>'+
   '<th>pair</th><th>side</th><th class="num">lot</th><th>ticket</th><th>result</th>'+
   '<th>detail</th><th class="num">ms</th></tr>'+
   shown.map(r=>'<tr><td class="mut" style="font-size:11px" title="'+esc(String(r.at))+'">'+esc(String(r.at).slice(11,19))+'</td>'+
    '<td class="mut">#'+r.schedule_id+(r._n?' <span class="down">x'+r._n+'</span>':'')+'</td><td>acc'+r.account+'</td>'+
    '<td>'+esc(r.kind)+'</td><td class="mono">'+esc(r.pair)+'</td>'+
    '<td><span class="side '+esc(r.side)+'">'+esc(r.side)+'</span></td>'+
    '<td class="num">'+fmt(r.lot,2)+'</td><td class="mono mut">'+esc(r.ticket||'-')+'</td>'+
    '<td>'+(r.ok?'<span class="up">OK</span>':'<span class="down">ERR</span>')+'</td>'+
    '<td class="mut" style="font-size:11px;max-width:220px;overflow:hidden;text-overflow:ellipsis">'+esc(r.detail)+'</td>'+
    '<td class="num">'+(r.ms?fmt(r.ms,0):'-')+'</td></tr>').join('')+
   '</table>'}
function toggleFired(){
  FIRED_EXPANDED = !FIRED_EXPANDED;
  renderFired();
}
async function clearHistory(){
  try{const j=await post('/api/history/clear',{});
   toast(j.detail||('cleared '+j.deleted+' rows'),true);refresh()}
  catch(e){toast(e.message,false)}}
function editSchedule(id){const s=(S||[]).find(x=>x.id===id);if(!s)return;
 openSchedModal(s.account,{id:s.id,pair:s.pair,side:s.side,lot:s.lot,n:s.n_positions,
  h:s.exec_h,m:s.exec_m,s:s.exec_s,ch:s.close_h,cm:s.close_m,cs:s.close_s})}
async function toggleSchedule(id,isActive){
 try{const j=await post('/api/schedule/update',{id:id,active:!isActive});
  toast('schedule #'+id+(isActive?' paused':' armed')+' - next fire '+(j.next_fire_local||''),true);
  refresh()}catch(e){toast(e.message,false)}}
function render(){
 /* Each section paints in its own try/catch: one malformed plan or a
    helper that is missing used to abort render() at renderSched, which
    left BOTH tables on "loading..." forever. */
 try{renderSched()}catch(e){
  const t=$id('schedTbl');
  if(t)t.innerHTML='<div class="err">schedule render error - '+
   esc(e&&e.message?e.message:e)+'</div>'}
 try{renderKpis()}catch(e){}
 try{renderFired()}catch(e){}
 try{liveLink((SYS&&SYS.system)||{})}catch(e){}}
let REFRESHING=false;
async function refresh(){
  if(REFRESHING||document.hidden)return;
  REFRESHING=true;
  try{const [sch,fired,sys]=await Promise.all([api('/api/schedules',{poll:1}),
   api('/api/fired',{poll:1}),api('/api/dashboard',{poll:1})]);
   S=sch.schedules||[];F=fired.fired||[];SYS=sys;render()}
  catch(e){linkOffline();
   /* first load failed: show why instead of sitting on "loading..."
      forever; the poll keeps retrying and replaces it on success. */
   const st=$id('schedTbl'),ft=$id('firedTbl');
   if(S===null&&st)st.innerHTML='<div class="err">schedules unavailable - '+
    esc(e&&e.message?e.message:e)+' - retrying</div>';
   if(F===null&&ft)ft.innerHTML='<div class="err">fired log unavailable - '+
    esc(e&&e.message?e.message:e)+' - retrying</div>'}
  finally{REFRESHING=false}}
/* ---------- future-trade modal (shared dial-picker version in COMMON_JS) ---------- */
function openModal(n){openSchedModal(n,null)}
function closeModal(){$id('modalBg').classList.remove('open');MODAL_ACC=null}
$id('modalBg').addEventListener('click',function(e){
 /* a click-through while a save is in flight used to close the modal and
    leave the operator staring at the schedule page - looking like the save
    was lost - so they opened the modal and saved AGAIN (duplicate). */
 if(e.target===this&&!SCHED_SAVING)closeModal()});
async function delSchedule(id){
  try{await post('/api/schedule/delete',{id:id,hard:true});
  toast('schedule #'+id+' deleted',true);refresh()}catch(e){toast(e.message,false)}}
function renderCountdowns(){
  const tds=document.querySelectorAll('#schedTbl td[data-fire]');
  if(tds.length)for(const td of tds){
   const sp=td.querySelector('.cd');
   if(sp)sp.textContent=countdown(td.getAttribute('data-fire'))}
  const rst=window.__retryState||{};
  for(const el of document.querySelectorAll('#schedTbl .cd[data-retry]')){
   const st=rst[el.getAttribute('data-retry')];
   if(st&&st.next_in!=null)el.textContent='\u00b7 next try '+st.next_in+'s'}}
setInterval(renderCountdowns,1000);
document.addEventListener('DOMContentLoaded', render);
/* Returning to the tab should repaint at once instead of waiting for the
   next poll slot (a hidden tab skips polls and can sleep up to 15 s). */
document.addEventListener('visibilitychange',function(){
 if(!document.hidden){loadNewsPlans();refresh()}});
pollLoop(loadNewsPlans,5000);
pollLoop(refresh,2000);
"""

def render_scheduled() -> str:
    return _render_page(SCHEDULED_TMPL, css=CSS, js=SCHEDULED_JS)


# ---------------------------------------------------------------------------
# FACTORY - forex news globe + LED ticker (sits right below Scheduled Trades).
# The tkinter/PIL HUD from factory.py is re-rendered in the browser: static
# Natural Earth geometry comes from /api/factory/map once, the ForexFactory
# feed from /api/factory/news, and every frame (clock + globe) is painted
# locally on a canvas with requestAnimationFrame.  No per-frame round-trip,
# so the clock keeps sub-millisecond resolution and the globe stays smooth
# even when the network stalls ("enhanced latency" = local render loop).
# ---------------------------------------------------------------------------
FACTORY_TMPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, user-scalable=no, viewport-fit=cover">
<title>MT5 TERMINAL - FACTORY</title>
<style>{{ css|safe }}</style></head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="sb-brand"><div class="logo"></div>MT5<b>//</b>TERM</div>
    <div class="sb-sub">trading terminal</div>
    <div class="sb-section">Workspace</div>
    <a class="sb-item" href="/"><span class="ic">\u25c8</span>Dashboard</a>
    <a class="sb-item" href="/accounts"><span class="ic">◫</span>Accounts</a>
    <a class="sb-item" href="/panel"><span class="ic">\u25a3</span>Trading Panel</a>
    <a class="sb-item" href="/scheduled"><span class="ic">\u25c7</span>Scheduled Trades</a>
    <a class="sb-item" href="/charts"><span class="ic">▤</span>Charts</a>
    <a class="sb-item on" href="/factory"><span class="ic">\u25c8</span>Factory</a>
    <div class="sb-foot">SPOTDUMP EA \u00b7 v2</div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div>
        <div class="page-title">FACTORY</div>
        <div class="page-sub">forex news globe \u00b7 LED ticker \u00b7 local canvas render \u00b7 live ms/us</div>
      </div>
      <div class="spacer"></div>
      <div class="status-pill" id="sysPill"><span class="dot" id="sysdot"></span>
        <span id="sysLbl"></span></div>
      <div id="clock" class="mono"></div>
    </header>
    <div class="wrap">
      <div class="factory-grid">
        <section class="panel">
          <div class="sect"><h4>LED Ticker</h4>
            <div class="right"><span class="fsrc" id="clockTz">LOCAL</span></div></div>
          <div class="clockbox"><canvas id="clockCv"></canvas></div>
          <div class="sect"><h4>News Globe</h4>
            <div class="right"><span class="fsrc" id="mapSrc">loading map\u2026</span></div></div>
          <div class="globebox" id="globeBox" style="touch-action:none">
            <canvas id="globeCv"></canvas>
            <div class="fhover" id="hoverBanner">\u2014 hover globe \u2014</div>
            <div class="fcoord" id="hoverCoord"></div>
            <div class="fhud"><div><b id="fps">0</b> fps</div>
              <div><b id="lat">0</b> ms frame</div>
              <div><b id="dotsN">0</b> dots</div>
              <div id="zoomLbl">x1.00</div></div>
          </div>
          <div class="sect"><h4>News Log</h4>
            <div class="right"><span class="fsrc" id="newsSrc">loading feed\u2026</span>
              <button class="btn mini" onclick="refreshNews(true)">REFRESH</button></div></div>
          <div class="tblwrap" id="newsTbl"><div class="empty">loading\u2026</div></div>
        </section>
        <section class="panel">
          <div class="sect"><h4>Next Release</h4></div>
          <div class="body">
            <div class="fnext" id="nextCd">--:--:--</div>
            <div id="nextInfo" class="mut" style="font-size:11px">waiting for feed\u2026</div>
          </div>
          <div class="sect"><h4>States On Alert</h4></div>
          <div class="body falert" id="alertBox">\u2014</div>
          <div class="sect"><h4>Controls</h4></div>
          <div class="body">
            <div class="fctrl">
              <button class="btn" id="tzBtn" onclick="toggleTz()">UTC</button>
              <button class="btn" id="h12Btn" onclick="toggle12h()">12H</button>
              <button class="btn on" id="autoBtn" onclick="toggleAuto()">PAUSE</button>
              <button class="btn on" id="highBtn" onclick="toggleHigh()">HIGH ONLY</button>
            </div>
            <div class="fctrl">
              <button class="btn" onclick="zoomBy(1.25)">Z+</button>
              <button class="btn" onclick="zoomBy(0.8)">Z-</button>
              <button class="btn" onclick="zoomReset()">1:1</button>
            </div>
            <div class="fsrc" style="margin-top:8px">drag = spin \u00b7 pinch / wheel = zoom \u00b7 double-tap = 1:1</div>
          </div>
          <div class="sect"><h4>Hover</h4></div>
          <div class="body fhoverpanel" id="hoverPanel">\u2014 hover globe \u2014</div>
          <div class="sect"><h4>Feed</h4></div>
          <div class="body"><div class="fsrc" id="feedMeta">\u2014</div></div>
        </section>
      </div>
    </div>
  </main>
</div>
<div class="toast" id="toast"></div>
<script>{{ js|safe }}</script>
</body></html>"""

FACTORY_JS = COMMON_JS + """
/* ================= factory HUD: local, low-latency canvas render ========= */
const FC = {lon0:-40, lat0:22, zoom:1, auto:true, utc:false, use12h:false,
 highOnly:true, lastDrag:0, lastGlobe:0, dragging:false, dragX:0, dragY:0,
 hoverLatLon:null, hoverIso:null, hoverCcy:null, hoverName:null,
 fps:0, latMs:0, lastHud:0};
let FMAP=null, FEV=[], FSRC='loading', FAGE=null, FLOADING=false, FERR='';
let ALERTS={}, NEXT=null, ALERT_IDX=new Set(), ALERT_ISO=new Set();
let GIMG=null, CAM={sinLat0:0,cosLat0:1,lon0:0};
const DEG=Math.PI/180;
const RGB_N=[], RGB_A=[], RGB_H=[];
const SEG7={0:'abcdef',1:'bc',2:'abged',3:'abgcd',4:'fgbc',5:'afgcd',
 6:'afgedc',7:'abc',8:'abcdefg',9:'abcfgd','-':'g',' ':'',':':''};

function col32(r,g,b){return ((255<<24)|(b<<16)|(g<<8)|r)>>>0}
function buildPal(out,a,b){
 for(let i=0;i<16;i++){
  const t=i/15;
  out.push([Math.round(a[0]+(b[0]-a[0])*t),
   Math.round(a[1]+(b[1]-a[1])*t),Math.round(a[2]+(b[2]-a[2])*t)])}}
buildPal(RGB_N,[40,40,40],[178,178,178]);
buildPal(RGB_A,[122,58,58],[255,154,154]);
buildPal(RGB_H,[50,90,160],[170,205,255]);
const PAL_N=RGB_N.map(function(c){return col32(c[0],c[1],c[2])});
const PAL_A=RGB_A.map(function(c){return col32(c[0],c[1],c[2])});
const PAL_H=RGB_H.map(function(c){return col32(c[0],c[1],c[2])});

function pad2(n){return String(n).padStart(2,'0')}
function pad3(n){return String(n).padStart(3,'0')}
function b64buf(s){
 const bin=atob(s),u=new Uint8Array(bin.length);
 for(let i=0;i<bin.length;i++)u[i]=bin.charCodeAt(i);
 return u.buffer}

/* ---------- map payload once; trig precomputed for every dot ---------- */
function decodeMap(j){
 const lat=new Int16Array(b64buf(j.dots.lat));
 const lon=new Int16Array(b64buf(j.dots.lon));
 const ccy=new Int8Array(b64buf(j.dots.ccy));
 const n=lat.length;
 const sinLat=new Float32Array(n),cosLat=new Float32Array(n);
 const sinLon=new Float32Array(n),cosLon=new Float32Array(n);
 for(let i=0;i<n;i++){
  const la=lat[i]/100*DEG,lo=lon[i]/100*DEG;
  sinLat[i]=Math.sin(la);cosLat[i]=Math.cos(la);
  sinLon[i]=Math.sin(lo);cosLon[i]=Math.cos(lo)}
 const rings={},byIso={};
 const borders=j.borders.map(function(b){
  const a=new Int16Array(b64buf(b.p));
  (rings[b.i]=rings[b.i]||[]).push(a);
  return {i:b.i,a:a}});
 for(const c of j.countries)byIso[c.i]=c;
 return {lat:lat,lon:lon,ccy:ccy,sinLat:sinLat,cosLat:cosLat,
  sinLon:sinLon,cosLon:cosLon,n:n,borders:borders,rings:rings,
  byIso:byIso,ccyList:j.ccy,iso2ccy:j.iso2ccy,centers:j.centers,
  extra:j.extra,countries:j.countries,source:j.source}};

async function loadMap(){
 try{
  const j=await api('/api/factory/map');
  FMAP=decodeMap(j);
  /* markers that arrived before the map can only be coloured once it is
     here - do it now instead of waiting for the next 500 ms fastTick */
  recomputeAlerts();
  $id('mapSrc').textContent=FMAP.source+' \u00b7 '+Math.round(FMAP.n/1000)+'k dots';
  $id('dotsN').textContent=FMAP.n.toLocaleString();
  const pill=$id('sysPill');if(pill)pill.className='status-pill';
  $id('sysLbl').textContent='';
 }catch(e){
  $id('mapSrc').textContent='map unavailable: '+e.message;
  $id('hoverBanner').textContent='factory map unavailable - '+e.message;
  const pill=$id('sysPill');if(pill)pill.className='status-pill bad';
  $id('sysLbl').textContent='HUD OFFLINE';}}

/* ---------- news + alert windows (same math as factory.py) ---------- */
function minsTo(iso){return (new Date(iso).getTime()-Date.now())/60000}
function alertsNow(){
 const al={};
 for(const e of FEV){
  if(FC.highOnly && e.impact!=='High')continue;
  const m=minsTo(e.dt);
  if(m>=-30 && m<=48*60){
   const a=al[e.currency]||(al[e.currency]={count:0,next_min:1e18,events:[]});
   a.count++;a.next_min=Math.min(a.next_min,m);a.events.push(e)}}
 for(const c in al)al[c].events.sort(function(a,b){
  return new Date(a.dt)-new Date(b.dt)});
 return al}
function nextEvent(){
 let best=null;
 for(const e of FEV){
  if(FC.highOnly && e.impact!=='High')continue;
  if(minsTo(e.dt)>=-5 && (!best || new Date(e.dt)<new Date(best.dt)))best=e}
 return best}
function recomputeAlerts(){
 ALERTS=alertsNow();NEXT=nextEvent();
 ALERT_IDX=new Set();ALERT_ISO=new Set();
 if(!FMAP)return;
 for(const c in ALERTS){
  const i=FMAP.ccyList.indexOf(c);
  if(i>=0)ALERT_IDX.add(i)}
 for(const iso in FMAP.iso2ccy){
  if(ALERTS[FMAP.iso2ccy[iso]])ALERT_ISO.add(iso)}}
function fmtCountdown(m){
 if(m>=-5 && m<=5)return 'LIVE';
 if(m<0){const x=Math.round(-m);
  return x<60?x+'m ago':Math.floor(x/60)+'h '+(x%60)+'m ago'}
 const s=Math.max(0,m*60);
 const hh=Math.floor(s/3600),mm=Math.floor(s%3600/60),ss=Math.floor(s%60);
 if(hh)return 'in '+hh+'h '+pad2(mm)+'m';
 return 'in '+mm+'m '+pad2(ss)+'s'}

async function refreshNews(force){
 if(force)$id('newsSrc').textContent='refreshing\u2026';
 try{
  const j=await api('/api/factory/news'+(force?'?force=1':''),{poll:1});
  FEV=j.events||[];FSRC=j.source||'feed';FAGE=j.age_s;
  FLOADING=!!j.loading;FERR=j.error||'';
  recomputeAlerts();renderNewsMeta();renderLog();
 }catch(e){FERR=e.message;renderNewsMeta()}}
function renderNewsMeta(){
 const bits=[];
 if(FLOADING)bits.push('fetching\u2026');
 bits.push(FSRC||'feed');
 if(FAGE!==null && FAGE!==undefined)bits.push('updated '+Math.round(FAGE)+'s ago');
 if(FERR)bits.push('ERR '+FERR);
 const txt=bits.join(' \u00b7 ');
 const el=$id('newsSrc');if(el){el.textContent=txt;el.title=txt}
 const fm=$id('feedMeta');
 if(fm)fm.textContent=(FEV.length?FEV.length+' events known':'no events')+' \u00b7 '+txt}

/* ---------- 7-segment LED clock (same geometry as factory.SevenSeg) ------ */
function hpoly(x,y,L,T){const h=T/2;
 return [[x+h,y],[x+L-h,y],[x+L,y+h],[x+L-h,y+T],[x+h,y+T],[x,y+h]]}
function vpoly(x,y,L,T){const h=T/2;
 return [[x+h,y],[x+T,y+h],[x+T,y+L-h],[x+h,y+L],[x,y+L-h],[x,y+h]]}
function polyPath(ctx,p){
 ctx.beginPath();ctx.moveTo(p[0][0],p[0][1]);
 for(let i=1;i<p.length;i++)ctx.lineTo(p[i][0],p[i][1]);
 ctx.closePath()}
function segDigit(ctx,x,y,w,h,ch){
 const T=Math.max(3,w*0.24),pad=T*0.7,vlen=h/2-pad*1.2,H=w-2*pad;
 const segs={a:hpoly(x+pad,y,H,T),
  g:hpoly(x+pad,y+h/2-T/2,H,T),
  d:hpoly(x+pad,y+h-T,H,T),
  f:vpoly(x,y+pad,vlen,T),b:vpoly(x+w-T,y+pad,vlen,T),
  e:vpoly(x,y+h/2+pad*0.2,vlen,T),
  c:vpoly(x+w-T,y+h/2+pad*0.2,vlen,T)};
 const on=SEG7[ch]||'';
 for(const k in segs){
  polyPath(ctx,segs[k]);
  if(on.indexOf(k)>=0){
   ctx.save();ctx.fillStyle='#ffffff';ctx.shadowColor='#b4b4b4';
   ctx.shadowBlur=9;ctx.fill();ctx.restore();
  }else{ctx.fillStyle='#1c1c1c';ctx.fill()}}
 return w+T*0.55}
function segNumber(ctx,x,y,w,h,text,blink,subsec){
 let cx=x;
 for(const ch of String(text)){
  if(ch===':'){cx+=segColon(ctx,cx,y,w*0.5,h,!blink||(subsec%1000)<600)}
  else cx+=segDigit(ctx,cx,y,w,h,ch)}
 return cx-x}
function segColon(ctx,x,y,w,h,on){
 const T=Math.max(3,w*0.24);
 for(const cy of [y+h*0.30,y+h*0.66]){
  ctx.fillStyle=on?'#ffffff':'#1c1c1c';
  ctx.fillRect(x,cy,T,T)}
 return T+w*0.3}
function tzName(d){
 try{
  const p=new Intl.DateTimeFormat('en-GB',{timeZoneName:'short'})
   .formatToParts(d);
  for(const x of p)if(x.type==='timeZoneName')return x.value
 }catch(e){}
 return 'LOCAL'}
function drawClock(){
 const cv=$id('clockCv');if(!cv)return;
 const W=cv.clientWidth||1000,H=cv.clientHeight||206;
 if(!W||!H)return;
 const dpr=Math.min(window.devicePixelRatio||1,2);
 if(cv.width!==Math.round(W*dpr)||cv.height!==Math.round(H*dpr)){
  cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr)}
 const ctx=cv.getContext('2d');
 ctx.setTransform(1,0,0,1,0,0);
 ctx.clearRect(0,0,cv.width,cv.height);
 ctx.fillStyle='#000000';ctx.fillRect(0,0,cv.width,cv.height);
 const sc=Math.min(W/1000,H/206);
 ctx.setTransform(dpr*sc,0,0,dpr*sc,
  (W-1000*sc)*dpr/2,(H-206*sc)*dpr/2);
 ctx.strokeStyle='#070707';ctx.lineWidth=1;
 for(let gx=0;gx<1000;gx+=44){ctx.beginPath();
  ctx.moveTo(gx,0);ctx.lineTo(gx,206);ctx.stroke()}
 const t=performance.timeOrigin+performance.now();
 const d=new Date(t);
 const ms=Math.floor(t)%1000,us=Math.floor(t*1000)%1000;
 const utc=FC.utc;
 let hr=utc?d.getUTCHours():d.getHours();
 const mi=utc?d.getUTCMinutes():d.getMinutes();
 const se=utc?d.getUTCSeconds():d.getSeconds();
 let ampm='';
 if(FC.use12h){ampm=hr<12?' AM':' PM';hr=hr%12||12}
 const hrTxt=(!FC.use12h||hr>=10)?pad2(hr):' '+hr;
 const x0=26,y0=12,bw=60,bh=104;
 let x=x0;
 x+=segNumber(ctx,x,y0,bw,bh,hrTxt,false,ms);
 x+=8;
 x+=segColon(ctx,x,y0,bw*0.5,bh,(ms<600));
 x+=8;
 x+=segNumber(ctx,x,y0,bw,bh,pad2(mi),false,ms);
 const sx=x+2*(bw+16)+22;
 segNumber(ctx,sx,y0+6,27,46,pad2(se),false,ms);
 ctx.textAlign='left';ctx.textBaseline='alphabetic';
 ctx.fillStyle='#ffffff';ctx.font='bold 13px "Courier New",monospace';
 ctx.fillText(pad3(ms)+' '+pad3(us),sx+4,y0+64);
 ctx.fillStyle='#8f8f8f';ctx.font='bold 9px "Courier New",monospace';
 ctx.fillText('MS   US',sx+4,y0+86);
 if(ampm){ctx.fillStyle='#ffffff';ctx.font='bold 26px "Courier New",monospace';
  ctx.textAlign='right';ctx.fillText(ampm,1000-30,34)}
 else{ctx.fillStyle='#8f8f8f';ctx.font='bold 12px "Courier New",monospace';
  ctx.textAlign='right';ctx.fillText('HR  MN',1000-30,34)}
 const months=['JANUARY','FEBRUARY','MARCH','APRIL','MAY','JUNE','JULY',
  'AUGUST','SEPTEMBER','OCTOBER','NOVEMBER','DECEMBER'];
 const wdays=['SUNDAY','MONDAY','TUESDAY','WEDNESDAY','THURSDAY','FRIDAY','SATURDAY'];
 const day=utc?d.getUTCDate():d.getDate();
 const mon=utc?d.getUTCMonth():d.getMonth();
 const year=utc?d.getUTCFullYear():d.getFullYear();
 const wd=wdays[utc?d.getUTCDay():d.getDay()];
 const tzn=utc?'UTC':tzName(d);
 ctx.textAlign='left';ctx.fillStyle='#ffffff';
 ctx.font='bold 17px "Courier New",monospace';
 ctx.fillText(months[mon]+' '+pad2(day)+' '+year+'   '+wd+'   '+tzn,30,148);
 ctx.fillStyle='#8f8f8f';ctx.font='bold 10px "Courier New",monospace';
 ctx.fillText('HR : MN : SC : MS : US',30,176)}

/* ---------- globe ---------- */
let PX=0,PY=0,PC=0;
function proj(lat,lon){
 const la=lat*DEG,dlo=lon*DEG-CAM.lon0;
 const sla=Math.sin(la),cla=Math.cos(la);
 const cdl=Math.cos(dlo),sdl=Math.sin(dlo);
 PC=CAM.sinLat0*sla+CAM.cosLat0*cla*cdl;
 PX=cla*sdl;PY=CAM.cosLat0*sla-CAM.sinLat0*cla*cdl;
 return PC}
function ringHit(a,lon,lat){
 /* points are interleaved [lat, lon] in hundredths of a degree */
 let inside=false;
 const n=a.length;
 for(let i=0,j=n-2;i<n;j=i,i+=2){
  const lati=a[i]/100,loni=a[i+1]/100;
  const latj=a[j]/100,lonj=a[j+1]/100;
  if(((lati>lat)!==(latj>lat)) &&
     (lon<(lonj-loni)*(lat-lati)/((latj-lati)||1e-12)+loni))inside=!inside}
 return inside}
function countryAt(lat,lon){
 let best=null,bestArea=1e18;
 if(!FMAP)return null;
 for(const c of FMAP.countries){
  const b=c.b;
  if(lon<b[0]-0.4||lon>b[2]+0.4||lat<b[1]-0.4||lat>b[3]+0.4)continue;
  const rings=FMAP.rings[c.i];
  if(!rings)continue;
  let hit=false;
  for(const a of rings)if(ringHit(a,lon,lat))hit=!hit;
  if(hit){
   const ar=Math.max(0.05,b[2]-b[0])*Math.max(0.05,b[3]-b[1]);
   if(ar<bestArea){bestArea=ar;best=c}}}
 if(best)return best;
 let nd=0.8,nc=null;
 for(const c of FMAP.countries){
  const dx=(c.c[0]-lon)*Math.cos(lat*DEG),dy=c.c[1]-lat;
  const dd=Math.sqrt(dx*dx+dy*dy);
  if(dd<nd){nd=dd;nc=c}}
 return nc}
function angDist(lat1,lon1,lat2,lon2){
 const s1=Math.sin(lat1*DEG),s2=Math.sin(lat2*DEG);
 const c1=Math.cos(lat1*DEG),c2=Math.cos(lat2*DEG);
 const c=Math.max(-1,Math.min(1,s1*s2+c1*c2*Math.cos((lon1-lon2)*DEG)));
 return Math.acos(c)/DEG}
function ccyAt(lat,lon){
 if(!FMAP)return null;
 let best=null,bd=1e18;
 for(const c in FMAP.centers){
  const v=FMAP.centers[c],dd=angDist(lat,lon,v[0],v[1]);
  if(dd<=v[2]&&dd<bd){best=c;bd=dd}}
 for(const c in FMAP.extra){
  for(const v of FMAP.extra[c]){
   const dd=angDist(lat,lon,v[0],v[1]);
   if(dd<=v[2]&&dd<bd){best=c;bd=dd}}}
 return best}

function drawGlobe(ts){
 const cv=$id('globeCv');if(!cv)return;
 const W=cv.clientWidth,H=cv.clientHeight;
 if(!W||!H)return;
 const dpr=Math.min(window.devicePixelRatio||1,2);
 /* Globe raster is capped at 1.25x: a 2x full-canvas ImageData fill +
    putImageData costs ~37 ms/frame, which made the globe stutter.  The
    clock still renders at the full dpr; the dotted globe is soft only
    at the sub-pixel level and stays 60 fps. */
 const rdpr=Math.min(dpr,1.25);
 if(cv.width!==Math.round(W*rdpr)||cv.height!==Math.round(H*rdpr)){
  cv.width=Math.round(W*rdpr);cv.height=Math.round(H*rdpr);GIMG=null}
 const ctx=cv.getContext('2d');
 const S=Math.min(W,H),R=(S/2-26)*FC.zoom;
 const cx=W/2,cy=H/2;
 const dtG=Math.min(0.15,(ts-(FC.lastGlobe||ts))/1000);
 FC.lastGlobe=ts;
 if(FC.auto && ts-FC.lastDrag>3000)FC.lon0=(FC.lon0+6.1*dtG)%360;
 CAM.sinLat0=Math.sin(FC.lat0*DEG);CAM.cosLat0=Math.cos(FC.lat0*DEG);
 CAM.lon0=FC.lon0*DEG;
 const imgW=cv.width,imgH=cv.height;
 if(!GIMG||GIMG.width!==imgW||GIMG.height!==imgH)
  GIMG=ctx.createImageData(imgW,imgH);
 const u32=new Uint32Array(GIMG.data.buffer);
 u32.fill(0xff000000);
 /* Grid belongs to the globe's square, not the full wide canvas:
    painting it edge-to-edge made the circular globe look like a
    separate overlay floating on a rectangular map.  factory.py draws
    its grid on the square SxS render surface, so match that. */
 const gsq=Math.round(S*rdpr);
 const gx0=Math.round((imgW-gsq)/2), gy0=Math.round((imgH-gsq)/2);
 const gx1=gx0+gsq, gy1=gy0+gsq;
 const gstep=Math.max(4,Math.round(40*rdpr));
 for(let gx=gx0;gx<=gx1;gx+=gstep){
  for(let y=gy0;y<gy1;y++)u32[y*imgW+gx]=0xff0b0b0b}
 for(let gy=gy0;gy<=gy1;gy+=gstep){
  const o=gy*imgW;
  for(let x=gx0;x<gx1;x++)u32[o+x]=0xff0b0b0b}
 if(FMAP && FMAP.n){
  /* Camera basis: sda/cda rotate by LON0, cc/x/y tilt by LAT0.
     Using sin/cos(lat0) for the longitude terms (the old bug) put the
     dotted map on a different angle than the border mesh and hover. */
  const sinp0=CAM.sinLat0,cosp0=CAM.cosLat0;
  const sinl0=Math.sin(CAM.lon0),cosl0=Math.cos(CAM.lon0);
  const sl=FMAP.sinLat,cl=FMAP.cosLat;
  const so=FMAP.sinLon,co=FMAP.cosLon,ci=FMAP.ccy,n=FMAP.n;
  const hoverIdx=(FC.hoverCcy?FMAP.ccyList.indexOf(FC.hoverCcy):-1);
  const hi=(hoverIdx===undefined)?-1:hoverIdx;
  const immIdx=(NEXT&&NEXT.currency)?FMAP.ccyList.indexOf(NEXT.currency):-1;
  const alertCcy=new Uint8Array(FMAP.ccyList.length);
  for(const ix of ALERT_IDX)if(ix>=0&&ix<alertCcy.length)alertCcy[ix]=1;
  /* 5.3x-dense lattice (~200k dots): normal dots are a single device
     pixel (2 device px once the render scale passes 1.2x), alerts/hover
     get one extra pixel.  Colours come straight from the u32 palettes so
     the inner loop stays tight enough at this density; the old per-dot
     size/colour maths would be too slow. */
  const blink=0.75+0.25*Math.sin(performance.now()/1000*2);
  const immG=Math.round(120*blink+60),immB=immG;
  const immPal=new Uint32Array(16);
  for(let d=0;d<16;d++){
   const t=d/15,r=RGB_A[d];
   immPal[d]=col32(Math.round(r[0]+(255-r[0])*t),
    Math.round(r[1]+(immG-r[1])*t),
    Math.round(r[2]+(immB-r[2])*t))}
  const psize=rdpr>=1.2?2:1;
  for(let i=0;i<n;i++){
   const sda=so[i]*cosl0-co[i]*sinl0;
   const cda=co[i]*cosl0+so[i]*sinl0;
   const cc=sinp0*sl[i]+cosp0*cl[i]*cda;
   if(cc<=0.03)continue;
   const x=cl[i]*sda;
   const y=cosp0*sl[i]-sinp0*cl[i]*cda;
   const px=((cx+x*R)*rdpr)|0,py=((cy-y*R)*rdpr)|0;
   const ps=psize+(((ci[i]>=0)&&(alertCcy[ci[i]]===1||ci[i]===hi))?1:0);
   if(px<1||py<1||px+ps>=imgW||py+ps>=imgH)continue;
   const d=Math.min(15,Math.max(0,((cc-0.03)/0.97*15.999)|0));
   const id=ci[i];
   let col=PAL_N[d];
   if(id>=0){
    if(alertCcy[id]===1)col=(id===immIdx)?immPal[d]:PAL_A[d];
    else if(id===hi)col=PAL_H[d]}
   const o=py*imgW+px;
   u32[o]=col;
   if(ps>1){u32[o+1]=col;u32[o+imgW]=col;u32[o+imgW+1]=col;
    if(ps>2){u32[o+2]=col;u32[o+imgW+2]=col;
     u32[o+2*imgW]=col;u32[o+2*imgW+1]=col;u32[o+2*imgW+2]=col}}}}
 ctx.putImageData(GIMG,0,0);
 ctx.setTransform(rdpr,0,0,rdpr,0,0);
 /* graticule */
 const grat=new Path2D();
 for(let lat=-60;lat<=60;lat+=30){
  let pen=false;
  for(let k=0;k<=96;k++){
   const c=proj(lat,-180+k*3.75);
   if(c>0.02){const px=cx+PX*R,py=cy-PY*R;
    if(!pen){grat.moveTo(px,py);pen=true}else grat.lineTo(px,py)}
   else pen=false}}
 for(let lon=-180;lon<180;lon+=30){
  let pen=false;
  for(let k=0;k<=96;k++){
   const c=proj(-90+k*1.875,lon);
   if(c>0.02){const px=cx+PX*R,py=cy-PY*R;
    if(!pen){grat.moveTo(px,py);pen=true}else grat.lineTo(px,py)}
   else pen=false}}
 ctx.strokeStyle='#2e2e2e';ctx.lineWidth=1;ctx.stroke(grat);
 /* Natural Earth borders, batched by colour */
 if(FMAP){
  const paths={base:new Path2D(),alert:new Path2D(),hover:new Path2D()};
  const hiIso=FC.hoverIso;
  for(const b of FMAP.borders){
   let key='base';
   if(b.i&&b.i===hiIso)key='hover';
   else if(ALERT_ISO.has(b.i))key='alert';
   const p=paths[key],a=b.a;
   let pen=false;
   for(let k=0;k<a.length;k+=2){
    const c=proj(a[k]/100,a[k+1]/100);
    if(c>0.02){const px=cx+PX*R,py=cy-PY*R;
     if(!pen){p.moveTo(px,py);pen=true}else p.lineTo(px,py)}
    else pen=false}}
  ctx.lineWidth=1;
  ctx.strokeStyle='#696969';ctx.stroke(paths.base);
  ctx.strokeStyle='#d28282';ctx.stroke(paths.alert);
  ctx.strokeStyle='#93c5fd';ctx.stroke(paths.hover)}
 ctx.strokeStyle='#5a5a5a';ctx.lineWidth=1;
 ctx.beginPath();ctx.arc(cx,cy,R,0,Math.PI*2);ctx.stroke();
 /* alert spikes + cross-links (same geometry as factory.py) */
 const imm=NEXT?NEXT.currency:null;
 for(const cur in ALERTS){
  if(!FMAP)break;
  const cc=FMAP.centers[cur];if(!cc)continue;
  if(proj(cc[0],cc[1])<=0.05)continue;
  const x=cx+PX*R,y=cy-PY*R;
  const dx=x-cx,dy=y-cy,n=Math.hypot(dx,dy)||1;
  const ux=dx/n,uy=dy/n;
  const L=Math.min(64,12+7*ALERTS[cur].count);
  const isNext=cur===imm;
  ctx.strokeStyle=isNext?'#ff2a2a':'#ffa726';
  ctx.lineWidth=isNext?3:2;
  ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x+ux*L,y+uy*L);ctx.stroke();
  ctx.fillStyle=ctx.strokeStyle;
  const tip=isNext?3:2;
  ctx.beginPath();ctx.arc(x+ux*L,y+uy*L,tip,0,Math.PI*2);ctx.fill()}
 if(FMAP){
  const tops=[];
  for(const c in ALERTS)if(FMAP.centers[c])tops.push(c);
  if(tops.length>4)tops.length=4;
  for(let i=0;i<tops.length;i++)for(let j=i+1;j<tops.length;j++){
   const a=FMAP.centers[tops[i]],b=FMAP.centers[tops[j]];
   const dlo=((b[1]-a[1]+540)%360)-180;
   const pts=[];
   for(let k=0;k<=32;k++){
    const t=k/32;
    const la=a[0]+(b[0]-a[0])*t+Math.sin(t*Math.PI)*12;
    const lo=a[1]+dlo*t;
    const c=proj(la,lo);
    pts.push({x:cx+PX*R,y:cy-PY*R,v:c})}
   ctx.strokeStyle='#787878';ctx.lineWidth=1;ctx.beginPath();
   for(let k=0;k<pts.length-1;k+=2){
    if(pts[k].v>0.05&&pts[k+1].v>0.05){
     ctx.moveTo(pts[k].x,pts[k].y);ctx.lineTo(pts[k+1].x,pts[k+1].y)}}
   ctx.stroke()}}
 /* hover ring + crosshair */
 if(FMAP&&FC.hoverCcy&&FMAP.centers[FC.hoverCcy]){
  const cc=FMAP.centers[FC.hoverCcy];
  if(proj(cc[0],cc[1])>0.03){
   const rr=14+2*Math.sin(performance.now()/1000*2);
   ctx.strokeStyle='#93c5fd';ctx.lineWidth=2;
   ctx.beginPath();ctx.arc(cx+PX*R,cy-PY*R,rr,0,Math.PI*2);ctx.stroke();
   ctx.fillStyle='#93c5fd';
   ctx.beginPath();ctx.arc(cx+PX*R,cy-PY*R,3,0,Math.PI*2);ctx.fill()}}
 if(FC.hoverLatLon&&proj(FC.hoverLatLon[0],FC.hoverLatLon[1])>0){
  const hx=cx+PX*R,hy=cy-PY*R;
  ctx.strokeStyle='#93c5fd';ctx.lineWidth=1;ctx.beginPath();
  ctx.moveTo(hx-8,hy);ctx.lineTo(hx+8,hy);
  ctx.moveTo(hx,hy-8);ctx.lineTo(hx,hy+8);ctx.stroke()}}

/* ---------- hover / interaction ---------- */
function pointerGeo(e){
 const cv=$id('globeCv'),r=cv.getBoundingClientRect();
 const S=Math.min(r.width,r.height),R=(S/2-26)*FC.zoom;
 if(!R)return null;
 const x=(e.clientX-r.left-r.width/2)/R;
 const y=(r.height/2-(e.clientY-r.top))/R;
 const rho=Math.hypot(x,y);
 if(rho>1)return null;
 const lat0=FC.lat0*DEG,lon0=FC.lon0*DEG;
 let lat,lon;
 if(rho<1e-9){lat=lat0;lon=lon0}
 else{
  const c=Math.asin(Math.min(1,rho));
  lat=Math.asin(Math.cos(c)*Math.sin(lat0)+
   (y*Math.sin(c)*Math.cos(lat0))/rho);
  lon=lon0+Math.atan2(x*Math.sin(c),
   rho*Math.cos(c)*Math.cos(lat0)-y*Math.sin(c)*Math.sin(lat0))}
 let dLat=lat/DEG,dLon=lon/DEG;
 while(dLon<-180)dLon+=360;
 while(dLon>180)dLon-=360;
 return [dLat,dLon]}
function setHover(lat,lon){
 FC.hoverLatLon=[lat,lon];
 const c=countryAt(lat,lon);
 const cur=ccyAt(lat,lon);
 FC.hoverIso=c?c.i:null;
 FC.hoverName=c?c.n:null;
 FC.hoverCcy=cur||(c&&FMAP.iso2ccy[c.i])||null;
 let banner='\u25cb '+lat.toFixed(1)+', '+lon.toFixed(1);
 let panel='<div class="iso">POINT</div>'+
  '<div>'+lat.toFixed(2)+', '+lon.toFixed(2)+'</div>';
 if(c){
  const iso=c.i?' ('+c.i+')':'';
  const tag=FC.hoverCcy?'\u25b6 '+FC.hoverCcy+' ':'\u25cf ';
  banner=tag+c.n.toUpperCase()+iso;
  panel='<div class="iso">COUNTRY</div><div style="color:#fff;font-weight:600">'+
   esc(c.n)+iso+'</div>';
  if(FC.hoverCcy)panel+='<div class="iso" style="margin-top:6px">STATE</div>'+
   '<div style="color:#9ec5ff">'+esc(FC.hoverCcy)+'</div>';
  panel+='<div class="iso" style="margin-top:6px">COORD</div><div>'+
   lat.toFixed(2)+', '+lon.toFixed(2)+'</div>'}
 else panel+='<div class="iso" style="margin-top:6px">OCEAN / NO STATE</div>';
 $id('hoverBanner').textContent=banner;
 $id('hoverBanner').className='fhover'+(c?' hit':'');
 $id('hoverPanel').innerHTML=panel;
 $id('hoverCoord').textContent='LON '+lon.toFixed(1)+'  LAT '+lat.toFixed(1)}
function clearHover(){
 FC.hoverLatLon=null;FC.hoverIso=null;FC.hoverCcy=null;FC.hoverName=null;
 $id('hoverBanner').textContent='\u2014 hover globe \u2014';
 $id('hoverBanner').className='fhover';
 $id('hoverPanel').textContent='\u2014 hover globe \u2014';
 $id('hoverCoord').textContent=''}
function initGlobe(){
 const cv=$id('globeCv'),box=$id('globeBox');
 if(!cv)return;
 /* Live pointers: one finger spins the globe exactly like the mouse,
    two fingers pinch-zoom it.  A phone has no wheel, so before this the
    only way to zoom was the Z+/Z- buttons in the Controls panel. */
 const pts=new Map();
 let pinch=0,lastTap=0;
 function spread(){
  const a=Array.from(pts.values());
  return Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y)}
 cv.addEventListener('pointerdown',function(e){
  pts.set(e.pointerId,{x:e.clientX,y:e.clientY});
  FC.lastDrag=performance.now();
  if(pts.size===1){
   FC.dragging=true;FC.dragX=e.clientX;FC.dragY=e.clientY;
   box.classList.add('dragging')}
  else{FC.dragging=false;pinch=spread()}
  try{cv.setPointerCapture(e.pointerId)}catch(err){}});
 cv.addEventListener('pointermove',function(e){
  if(pts.has(e.pointerId))pts.set(e.pointerId,{x:e.clientX,y:e.clientY});
  if(pts.size>=2){
   const d=spread();
   if(pinch>0&&d>0)zoomBy(d/pinch);
   pinch=d;FC.dragging=false;FC.lastDrag=performance.now();
   clearHover();return}
  if(FC.dragging){
   const dx=e.clientX-FC.dragX,dy=e.clientY-FC.dragY;
   FC.dragX=e.clientX;FC.dragY=e.clientY;
   FC.lon0=(FC.lon0-dx*0.45)%360;
   FC.lat0=Math.max(-60,Math.min(60,FC.lat0+dy*0.3));
   FC.lastDrag=performance.now()}
  const g=pointerGeo(e);
  if(g)setHover(g[0],g[1]);else clearHover()});
 function endDrag(e){
  pts.delete(e.pointerId);
  FC.lastDrag=performance.now();pinch=0;
  if(pts.size===1){
   const p=Array.from(pts.values())[0];
   FC.dragging=true;FC.dragX=p.x;FC.dragY=p.y}
  else{FC.dragging=false;box.classList.remove('dragging')}
  try{cv.releasePointerCapture(e.pointerId)}catch(err){}}
 cv.addEventListener('pointerup',endDrag);
 cv.addEventListener('pointercancel',endDrag);
 cv.addEventListener('pointerleave',function(e){
  if(!pts.has(e.pointerId)&&!FC.dragging)clearHover()});
 cv.addEventListener('wheel',function(e){
  e.preventDefault();zoomBy(e.deltaY>0?0.9:1.1)},{passive:false});
 cv.addEventListener('dblclick',zoomReset);
 /* double-tap = 1:1: a touchscreen does not reliably fire dblclick */
 cv.addEventListener('pointerup',function(e){
  if(e.pointerType!=='touch'||pts.size)return;
  const now=performance.now();
  if(now-lastTap<320){zoomReset();lastTap=0}else lastTap=now})}
function zoomBy(f){FC.zoom=Math.max(0.5,Math.min(5,FC.zoom*f));
 $id('zoomLbl').textContent='x'+FC.zoom.toFixed(2)}
function zoomReset(){FC.zoom=1;$id('zoomLbl').textContent='x1.00'}
function toggleTz(){FC.utc=!FC.utc;
 const b=$id('tzBtn');b.textContent=FC.utc?'LOCAL':'UTC';
 b.className='btn'+(FC.utc?' on':'');
 $id('clockTz').textContent=FC.utc?'UTC':'LOCAL';
 renderLog()}
function toggle12h(){FC.use12h=!FC.use12h;
 const b=$id('h12Btn');b.textContent=FC.use12h?'24H':'12H';
 b.className='btn'+(FC.use12h?' on':'')}
function toggleAuto(){FC.auto=!FC.auto;FC.lastDrag=performance.now();
 const b=$id('autoBtn');b.textContent=FC.auto?'PAUSE':'RESUME';
 b.className='btn'+(FC.auto?' on':'')}
function toggleHigh(){FC.highOnly=!FC.highOnly;
 const b=$id('highBtn');b.textContent=FC.highOnly?'HIGH ONLY':'ALL IMPACTS';
 b.className='btn'+(FC.highOnly?' on':'');
 recomputeAlerts();renderAlerts();renderLog()}

/* ---------- side panel + log ---------- */
function renderNext(){
 const el=$id('nextCd'),info=$id('nextInfo');
 if(!NEXT){el.textContent='--:--:--';el.className='fnext';
  info.textContent='no events in the 48 h window';return}
 const m=minsTo(NEXT.dt),s=Math.max(0,Math.floor(m*60));
 const hh=Math.floor(s/3600),mm=Math.floor(s%3600/60),ss=s%60;
 el.textContent=hh+':'+pad2(mm)+':'+pad2(ss);
 el.className='fnext'+((m>=-5&&m<=5)?' live':'');
 info.innerHTML='<b>'+esc(NEXT.currency)+'</b> \u00b7 '+esc(NEXT.title)+
  '<br><span class="'+(m>=-5&&m<=5?'down':'mut')+'">'+fmtCountdown(m)+
  '</span> \u00b7 fcast '+esc(NEXT.forecast)+' \u00b7 prev '+esc(NEXT.previous)+
  '<br><span class="mut">'+fmtEventTime(NEXT.dt)+'</span>'}
function renderAlerts(){
 const el=$id('alertBox');if(!el)return;
 const keys=[];
 for(const c in ALERTS)if(FMAP&&FMAP.centers[c])keys.push(c);
 keys.sort(function(a,b){return ALERTS[a].next_min-ALERTS[b].next_min});
 if(!keys.length){el.innerHTML='<span class="mut">no high-impact states in the next 48 h</span>';return}
 el.innerHTML=keys.map(function(c){
  const a=ALERTS[c],nm=(FMAP.centers[c]&&FMAP.centers[c][3])||c;
  return '<div><b>'+esc(c)+'</b> '+esc(nm)+
   ' <span class="mut">'+a.count+' event'+(a.count>1?'s':'')+' \u00b7 '+
   fmtCountdown(a.next_min)+'</span></div>'}).join('')}
function fmtEventTime(iso){
 const d=new Date(iso);
 if(isNaN(d.getTime()))return String(iso||'');
 if(FC.utc)return pad2(d.getUTCHours())+':'+pad2(d.getUTCMinutes())+' UTC';
 return d.toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit'})}
function fmtEventDate(iso){
 const d=new Date(iso);
 if(isNaN(d.getTime()))return '';
 if(FC.utc)return pad2(d.getUTCDate())+'/'+pad2(d.getUTCMonth()+1);
 return d.toLocaleDateString('en-GB',{day:'2-digit',month:'short'})}
function renderLog(){
 const el=$id('newsTbl');if(!el)return;
 const rows=[];
 for(const e of FEV){
  if(FC.highOnly&&e.impact!=='High')continue;
  const m=minsTo(e.dt);
  if(m>=-120&&m<=7*24*60)rows.push({m:m,e:e})}
 rows.sort(function(a,b){return a.m-b.m});
 if(rows.length>60)rows.length=60;
 if(!rows.length){el.innerHTML='<div class="empty">no events in window \u00b7 press REFRESH</div>';return}
 el.innerHTML='<table class="flog"><tr><th>in</th><th>time</th><th>cur</th>'+
  '<th>event</th><th>fcast</th><th>prev</th></tr>'+
  rows.map(function(r){
   const e=r.e,live=(r.m>=-5&&r.m<=5);
   return '<tr'+(live?' class="frow-live"':'')+'><td class="mono">'+
    (live?'LIVE':fmtCountdown(r.m))+'</td><td class="mono mut">'+
    fmtEventDate(e.dt)+' '+fmtEventTime(e.dt)+'</td><td class="mono">'+esc(e.currency)+
    '</td><td>'+esc(e.title)+'</td><td class="mono mut">'+esc(e.forecast)+
    '</td><td class="mono mut">'+esc(e.previous)+'</td></tr>'}).join('')+
  '</table>'}

/* ---------- frame loop ---------- */
function updateHud(){
 const f=$id('fps'),l=$id('lat');
 if(f)f.textContent=Math.round(FC.fps);
 if(l)l.textContent=FC.latMs.toFixed(1);
 $id('zoomLbl').textContent='x'+FC.zoom.toFixed(2)}
let LAST_TS=0;
function frame(ts){
 const t0=performance.now();
 const dt=Math.max(1,ts-(LAST_TS||ts));
 LAST_TS=ts;
 drawClock();
 if(ts-FC.lastGlobe>=33)drawGlobe(ts);
 const cost=performance.now()-t0;
 FC.latMs=FC.latMs?FC.latMs*0.88+cost*0.12:cost;
 FC.fps=FC.fps?FC.fps*0.9+(1000/dt)*0.1:1000/dt;
 if(ts-FC.lastHud>400){FC.lastHud=ts;updateHud()}
 requestAnimationFrame(frame)}
function fastTick(){
 recomputeAlerts();renderNext();renderAlerts();
 if(Math.floor(Date.now()/1000)%2===0)renderLog()}

/* News first: the events payload is a few KB while the dotted map is a
   1.4 MB download, so the log/countdown populate straight away and the
   globe colours its markers as soon as the map lands.  While the feed is
   loading (or came back empty) re-ask every 2 s instead of waiting for
   the 15 s beat; a feed that reported an error backs off to 5 s. */
let NEWS_T=null;
async function newsLoop(){
 if(NEWS_T){clearTimeout(NEWS_T);NEWS_T=null}
 await refreshNews();
 const wait=FLOADING?1000:(!FEV.length?(FERR?5000:2000):15000);
 NEWS_T=setTimeout(newsLoop,wait)}
initGlobe();
newsLoop();
loadMap();
setInterval(fastTick,500);
requestAnimationFrame(frame);
"""


def render_factory() -> str:
    return _render_page(FACTORY_TMPL, css=CSS, js=FACTORY_JS)


CHARTS_TMPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, minimum-scale=1, user-scalable=no, viewport-fit=cover">
<title>MT5 TERMINAL - CHARTS</title>
<style>{{ css|safe }}</style></head>
<body>
<div class="layout">
  <aside class="sidebar">
    <div class="sb-brand"><div class="logo"></div>MT5<b>//</b>TERM</div>
    <div class="sb-sub">trading terminal</div>
    <div class="sb-section">Workspace</div>
    <a class="sb-item" href="/"><span class="ic">◈</span>Dashboard</a>
    <a class="sb-item" href="/accounts"><span class="ic">◫</span>Accounts</a>
    <a class="sb-item" href="/panel"><span class="ic">▣</span>Trading Panel</a>
    <a class="sb-item" href="/scheduled"><span class="ic">◇</span>Scheduled Trades</a>
    <a class="sb-item on" href="/charts"><span class="ic">▤</span>Charts</a>
    <a class="sb-item" href="/factory"><span class="ic">◈</span>Factory</a>
    <div class="sb-foot">SPOTDUMP EA · v2</div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div>
        <div class="page-title">CHARTS</div>
        <div class="page-sub">live candles · 15 s to 1 week · drawn from the terminal tick feed</div>
      </div>
      <div class="spacer"></div>
      <div class="status-pill" id="sysPill"><span class="dot" id="sysdot"></span>
        <span id="sysLbl"></span></div>
      <div id="clock" class="mono"></div>
    </header>
    <div class="wrap">
      <section class="panel chart-panel" id="chPanel">
        <div class="chart-bar">
          <div class="chart-sym">
            <input id="chSym" list="chSyms" autocomplete="off" spellcheck="false"
              placeholder="symbol - XAUUSD default · e.g. XAUUSD, EURUSD, GBPUSD"></div>
          <datalist id="chSyms"></datalist>
          <div class="chart-tfs" id="chTfs"></div>
          <div class="spacer" style="flex:1"></div>
          <span class="chip">BID <b id="chBid">-</b></span>
          <span class="chip">ASK <b id="chAsk">-</b></span>
          <span class="chip">TF <b id="chTf">15s</b></span>
          <button class="chart-ico" id="chFull" title="fullscreen">⛶</button>
        </div>
        <div class="chart-tools" id="chTools">
          <span class="ct-lab">IND</span>
          <button class="ctool ind on" data-ind="ema9">EMA 9</button>
          <button class="ctool ind on" data-ind="ema21">EMA 21</button>
          <button class="ctool ind" data-ind="sma50">SMA 50</button>
          <button class="ctool ind" data-ind="sma200">SMA 200</button>
          <button class="ctool ind" data-ind="bb">BB 20</button>
          <button class="ctool ind" data-ind="vwap">VWAP</button>
          <button class="ctool ind on" data-ind="vol">VOL</button>
          <button class="ctool ind" data-ind="rsi">RSI 14</button>
          <button class="ctool ind" data-ind="macd">MACD</button>
          <button class="ctool ind on" data-ind="signals">L/S</button>
          <button class="ctool ind on" data-ind="positions">POS</button>
          <span class="ct-sep"></span>
          <span class="ct-lab">DRAW</span>
          <button class="ctool tool on" data-tool="cross" title="crosshair / pan">✛</button>
          <button class="ctool tool" data-tool="hline" title="horizontal line">―</button>
          <button class="ctool tool" data-tool="trend" title="trend line">╱</button>
          <button class="ctool tool" data-tool="rect" title="rectangle">▭</button>
          <button class="ctool tool" data-tool="fib" title="fib retracement">fib</button>
          <button class="ctool tool" data-tool="measure" title="measure move">↔</button>
          <button class="ctool" id="chClearDraw" title="clear drawings">⌫</button>
          <span class="spacer"></span>
          <span class="mut" id="chHint">drag to pan · scroll to zoom</span>
        </div>
        <div class="chart-wrap empty" id="chWrap">
          <canvas id="chCv"></canvas>
          <div class="chart-trade" id="chTrade">
            <div class="ct-head">
              <span class="ct-title">TRADE</span>
              <span class="ct-accs" id="ctAccs">
                <button data-acc="1" class="on">A1</button><button data-acc="2">A2</button>
              </span>
              <span class="ct-sym" id="ctSym">-</span>
              <span class="ct-quote" id="ctQuote">- / -</span>
              <button class="ct-min" id="ctMin" title="collapse">−</button>
            </div>
            <div class="ct-body">
              <div class="ct-row">
                <span class="ct-k">LOT</span>
                <button class="ct-step" data-lot="-0.01">−</button>
                <input id="ctLot" type="number" min="0.01" step="0.01" value="0.01">
                <button class="ct-step" data-lot="0.01">+</button>
                <span class="ct-chips" id="ctLotChips"></span>
              </div>
              <div class="ct-row">
                <span class="ct-k">QTY</span>
                <button class="ct-step" data-qty="-1">−</button>
                <input id="ctQty" type="number" min="1" max="50" step="1" value="1">
                <button class="ct-step" data-qty="1">+</button>
                <span class="ct-chips" id="ctQtyChips"></span>
              </div>
              <div class="ct-btns">
                <button class="ct-btn sell" id="ctSell"><span>SELL</span><b id="ctSellPx">-</b></button>
                <button class="ct-btn buy" id="ctBuy"><span>BUY</span><b id="ctBuyPx">-</b></button>
                <button class="ct-btn close wide" id="ctClose"
                  title="close every open position on the selected account">CLOSE ALL
                  <b id="ctCloseN">0</b></button>
              </div>
              <div class="ct-fb" id="ctFb">market execution</div>
            </div>
          </div>
          <div class="chart-legend" id="chLegend"></div>
          <div class="chart-empty" id="chEmpty">waiting for the feed...</div>
        </div>
        <div class="chart-foot">
          <span class="mut">scroll = zoom · drag = pan · double-click = reset · live 250 ms</span>
          <span class="spacer"></span>
          <span class="mut" id="chStat">-</span>
        </div>
      </section>
    </div>
  </main>
</div>
<div class="toast" id="toast"></div>
<script>{{ js|safe }}</script>
</body></html>"""

CHARTS_JS = COMMON_JS + """
/* ---------- live candles, TradingView-style, pure canvas ----------
   Bars come from /api/charts (ms.py's ChartStore: live 15 s bars from the
   same spot feed MT5 quotes, resampled to every timeframe).  The renderer
   draws only the visible window, so a 700-bar payload costs the same as a
   screenful; panning/zooming never hits the network and the poll just
   refreshes the newest bars every 250 ms.  Indicators, drawings and the
   order ticket are all client-side; execution posts to /api/trade. */
const CH={symbol:'',tf:15,label:'15s',bars:[],digits:5,quote:null,
 zoom:9,offset:0,follow:true,hover:null,hoverIdx:-1,tfs:[],syms:[],
 loading:false,err:0,history:{pending:false,loaded:false,bars:0},
 ind:{ema9:true,ema21:true,sma50:false,sma200:false,bb:false,vwap:false,
  vol:true,rsi:false,macd:false,signals:true,positions:true},
 tool:'cross',drawings:{},pending:null,preview:null,measure:null,
 acc:1,lot:0.01,qty:1,book:null,busy:false,calc:null,layout:null,
 sig:'',legendHTML:'',
 fb:{text:'',kind:'',ts:0},pmul:1,pshift:0};
const TV={bg:'#131722',grid:'#1e222d',text:'#b2b5be',dim:'#787b86',
 up:'#26a69a',down:'#ef5350',cross:'#758696',last:'#2962ff',
 border:'#2a2e39',label:'#d1d4dc',draw:'#f0b90b'};
let CH_PENDING=false,CH_REQ=0,CH_DRAG=null,CH_CLOSING=false,CH_RAF=0;
const CH_SET_KEY='mt5.chart.settings.v1';
const CH_TOOLS=['cross','hline','trend','rect','fib','measure'];
let CH_SAVE_T=0,CH_BOOK_SIG='',CH_BOOK_LOADING=false;
function chClamp(v,a,b){return Math.max(a,Math.min(b,v))}
function chSaveSettings(){
 try{localStorage.setItem(CH_SET_KEY,JSON.stringify({symbol:CH.symbol,tf:CH.tf,
  acc:CH.acc,lot:CH.lot,qty:CH.qty,ind:CH.ind,tool:CH.tool,zoom:CH.zoom,
  pmul:CH.pmul,pshift:CH.pshift}))}
 catch(e){}}
function chSaveSoon(){clearTimeout(CH_SAVE_T);CH_SAVE_T=setTimeout(chSaveSettings,250)}
function chLoadSettings(){
 try{const s=JSON.parse(localStorage.getItem(CH_SET_KEY)||'{}')||{};
  if(s.symbol)CH.symbol=String(s.symbol);
  if(+s.tf>0)CH.tf=+s.tf;
  if(+s.acc===2)CH.acc=2;
  if(+s.lot>0)CH.lot=chClamp(+s.lot,0.01,100);
  if(+s.qty>0)CH.qty=chClamp(Math.round(+s.qty),1,50);
  if(s.ind&&typeof s.ind==='object')
   for(const k in CH.ind)if(typeof s.ind[k]==='boolean')CH.ind[k]=s.ind[k];
  if(CH_TOOLS.indexOf(s.tool)>=0)CH.tool=s.tool;
  if(+s.zoom>0)CH.zoom=chClamp(+s.zoom,3,42);
  if(+s.pmul>0)CH.pmul=chClamp(+s.pmul,0.2,20);
  if(typeof s.pshift==='number'&&isFinite(s.pshift))CH.pshift=chClamp(s.pshift,-5,5);
 }catch(e){}}
function chNum(v){const d=Math.max(0,Math.min(8,+CH.digits||5));
 return Number(v).toLocaleString('en-US',{minimumFractionDigits:d,
  maximumFractionDigits:d})}
function chPad(n){return String(n).padStart(2,'0')}
function chVol(v){v=+v||0;
 if(v>=1e9)return (v/1e9).toFixed(2)+'B';
 if(v>=1e6)return (v/1e6).toFixed(2)+'M';
 if(v>=1e3)return (v/1e3).toFixed(1)+'K';
 return String(Math.round(v))}
function chTime(t,tf){
 const d=new Date(t*1000);
 if(tf<60)return chPad(d.getHours())+':'+chPad(d.getMinutes())+':'+chPad(d.getSeconds());
 if(tf<86400)return chPad(d.getHours())+':'+chPad(d.getMinutes());
 return chPad(d.getDate())+' '+d.toLocaleString('en-GB',{month:'short'});}
function chSMA(vals,p){
 const out=new Array(vals.length).fill(null);
 if(!(p>0))return out;
 let sum=0;
 for(let i=0;i<vals.length;i++){
  sum+=vals[i];
  if(i>=p)sum-=vals[i-p];
  if(i>=p-1)out[i]=sum/p}
 return out}
function chEMA(vals,p){
 const out=new Array(vals.length).fill(null);
 if(!vals.length||!(p>0))return out;
 const k=2/(p+1);let prev=vals[0];out[0]=prev;
 for(let i=1;i<vals.length;i++){prev=vals[i]*k+prev*(1-k);out[i]=prev}
 return out}
function chBB(bars,p,m){
 const closes=bars.map(function(b){return b.c});
 const mid=chSMA(closes,p);
 const up=new Array(mid.length).fill(null);
 const lo=new Array(mid.length).fill(null);
 for(let i=0;i<mid.length;i++){
  if(mid[i]==null)continue;
  let s=0;
  for(let j=i-p+1;j<=i;j++){const d=closes[j]-mid[i];s+=d*d}
  const sd=Math.sqrt(s/p);
  up[i]=mid[i]+m*sd;lo[i]=mid[i]-m*sd}
 return {mid:mid,up:up,lo:lo}}
function chVWAP(bars){
 let pv=0,v=0;
 return bars.map(function(b){
  const tp=(b.h+b.l+b.c)/3;
  const vol=Math.max(1,+b.v||1);
  pv+=tp*vol;v+=vol;
  return pv/v})}
function chRSI(bars,p){
 const out=new Array(bars.length).fill(null);
 if(bars.length<=p||!(p>0))return out;
 let gain=0,loss=0;
 for(let i=1;i<=p;i++){
  const d=bars[i].c-bars[i-1].c;
  if(d>=0)gain+=d;else loss-=d}
 gain/=p;loss/=p;
 out[p]=loss===0?100:100-100/(1+gain/loss);
 for(let i=p+1;i<bars.length;i++){
  const d=bars[i].c-bars[i-1].c;
  gain=(gain*(p-1)+Math.max(d,0))/p;
  loss=(loss*(p-1)+Math.max(-d,0))/p;
  out[i]=loss===0?100:100-100/(1+gain/loss)}
 return out}
function chMACD(bars,f,s,sig){
 const closes=bars.map(function(b){return b.c});
 const ef=chEMA(closes,f),es=chEMA(closes,s);
 const macd=closes.map(function(_,i){
  return (ef[i]==null||es[i]==null)?null:ef[i]-es[i]});
 const signal=new Array(macd.length).fill(null);
 let prev=null,k=2/(sig+1);
 for(let i=0;i<macd.length;i++){
  if(macd[i]==null)continue;
  prev=prev==null?macd[i]:macd[i]*k+prev*(1-k);
  signal[i]=prev}
 const hist=macd.map(function(v,i){
  return (v==null||signal[i]==null)?null:v-signal[i]});
 return {macd:macd,signal:signal,hist:hist}}
function chSignals(closes,fast,slow){
 const ef=chEMA(closes,fast),es=chEMA(closes,slow),out=[];
 for(let i=1;i<closes.length;i++){
  if(ef[i-1]==null||es[i-1]==null||ef[i]==null||es[i]==null)continue;
  if(ef[i-1]<=es[i-1]&&ef[i]>es[i])out.push({i:i,dir:1});
  else if(ef[i-1]>=es[i-1]&&ef[i]<es[i])out.push({i:i,dir:-1})}
 return out}
function chCalc(){
 const bars=CH.bars||[];
 const closes=bars.map(function(b){return b.c});
 const c={};
 c.ema9=chEMA(closes,9);c.ema21=chEMA(closes,21);
 c.sma50=chSMA(closes,50);c.sma200=chSMA(closes,200);
 c.bb=chBB(bars,20,2);c.vwap=chVWAP(bars);
 c.rsi=chRSI(bars,14);c.macd=chMACD(bars,12,26,9);
 c.signals=chSignals(closes,9,21);
 CH.calc=c;
 return c}
function chPaintTfs(){
 const box=$id('chTfs');if(!box)return;
 const tfs=CH.tfs.length?CH.tfs:[['15s',15],['30s',30],['1m',60]];
 box.innerHTML=tfs.map(function(x){
  return '<button class="'+(+x[1]===+CH.tf?'on':'')+'" data-tf="'+x[1]+'">'+esc(x[0])+'</button>'}).join('');
 for(const b of box.querySelectorAll('button'))
  b.onclick=function(){chSetTf(+this.getAttribute('data-tf'))}}
function chSetTf(tf){
 if(+tf===+CH.tf)return;  CH.tf=+tf;CH.offset=0;CH.follow=true;CH.pending=null;CH.preview=null;
 chSaveSoon();
 CH.measure=null;CH.hoverIdx=-1;
 CH.bars=[];  // never paint the old timeframe's candles under the new label
 const m=(CH.tfs||[]).find(function(x){return +x[1]===+tf});
 CH.label=m?m[0]:String(tf)+'s';
 $id('chTf').textContent=CH.label;
 chPaintTfs();chLoad(true)}
function chLegendHTML(b,idx){
 if(!b)return '';
 const chg=b.o?((b.c-b.o)/b.o*100):0;
 const col=chg>=0?TV.up:TV.down;
 let out='<span style="color:'+TV.label+'">'+esc(CH.symbol)+' · '+esc(CH.label)+'</span>'+
  '<span style="color:'+col+'">   O '+chNum(b.o)+'  H '+chNum(b.h)+
  '  L '+chNum(b.l)+'  C '+chNum(b.c)+'  '+
  (chg>=0?'+':'')+chg.toFixed(2)+'%</span>'+
  '<span style="color:'+TV.dim+'">'+
  new Date(b.t*1000).toLocaleString('en-GB')+' · V '+chVol(b.v)+'</span>';
 const c=CH.calc;
 if(c&&idx!=null){
  const bits=[];
  const add=function(label,v,col){
   if(v==null||!isFinite(+v))return;
   bits.push('<span style="color:'+col+'">'+label+' '+chNum(v)+'</span>')};
  if(CH.ind.ema9)add('EMA9',c.ema9[idx],'#f5c542');
  if(CH.ind.ema21)add('EMA21',c.ema21[idx],'#42a5f5');
  if(CH.ind.sma50)add('SMA50',c.sma50[idx],'#ab47bc');
  if(CH.ind.sma200)add('SMA200',c.sma200[idx],'#26c6da');
  if(CH.ind.bb){add('BBU',c.bb.up[idx],'#8f9bb3');add('BBL',c.bb.lo[idx],'#8f9bb3')}
  if(CH.ind.vwap)add('VWAP',c.vwap[idx],'#ff9800');
  if(CH.ind.rsi&&c.rsi[idx]!=null)bits.push('<span style="color:#ce93d8">RSI '+c.rsi[idx].toFixed(1)+'</span>');
  if(CH.ind.macd&&c.macd.macd[idx]!=null){
   bits.push('<span style="color:#42a5f5">MACD '+chNum(c.macd.macd[idx])+'</span>');
   if(c.macd.signal[idx]!=null)bits.push('<span style="color:#ff9800">SIG '+chNum(c.macd.signal[idx])+'</span>')}
   if(bits.length)out+=' <span style="color:#434651">|</span> '+bits.join('  ')}
 return out}
function chPaintMeta(){
 const q=CH.quote||{};
 $id('chBid').textContent=(q.bid!=null&&q.bid!=='')?chNum(q.bid):'-';
 $id('chAsk').textContent=(q.ask!=null&&q.ask!=='')?chNum(q.ask):'-';
 $id('chTf').textContent=CH.label;
 const wrap=$id('chWrap'),hist=CH.history||{};
 if(!CH.bars.length){
  wrap.classList.add('empty');
  $id('chEmpty').textContent=(CH.tf>=60
   ?('loading '+CH.symbol+' '+CH.label+' history from the terminal...')
   :('warming up '+CH.symbol+' '+CH.label+
     ' - live bars fill in as ticks arrive'));
  $id('chStat').textContent='0 bars';
  $id('chLegend').innerHTML='';
  return}
 wrap.classList.remove('empty');
 const b=CH.bars[CH.bars.length-1];
 const chg=b.o?((b.c-b.o)/b.o*100):0;
 $id('chStat').textContent=CH.bars.length+' bars'+
  (CH.tf>=60?(' · history '+(hist.bars||0)+(hist.pending?' (loading more...)':'')):'')+
  ' · live '+CH.timeAgo(b.t)+' · session '+(chg>=0?'+':'')+chg.toFixed(2)+'%'}
CH.timeAgo=function(t){
 const s=Math.max(0,Math.round(Date.now()/1000-t));
 return s<2?'now':(s<60?s+'s ago':Math.round(s/60)+'m ago')};
async function chLoadSymbols(){
 try{const j=await api('/api/charts/symbols');
  CH.syms=j.symbols||[];
  const dl=$id('chSyms');
  if(dl)dl.innerHTML=CH.syms.map(function(s){return '<option value="'+esc(s)+'">'}).join('');
  /* A saved symbol the broker has stopped quoting (XAUUSD goes dead while
     XAUUSDc/.Z keeps trading) would freeze the chart on old candles with
     no hint why - fall back to the live default instead. */
  const known=(CH.syms||[]).map(function(s){return String(s).toUpperCase()});
  if((!CH.symbol||known.indexOf(String(CH.symbol).toUpperCase())<0)&&j.default){
   CH.symbol=j.default;const inp=$id('chSym');if(inp)inp.value=j.default}
  chLoad(true)
 }catch(e){chFail(e.message)}}
async function chLoad(force){
 if(CH.loading){if(force)CH_PENDING=true;return}
 CH.loading=true;
 const req=++CH_REQ;
 /* a request that never settles used to leave CH.loading stuck true, so the
    250 ms poll returned immediately forever and the chart froze until a
    reload.  Abort it instead, and the finally below clears the flag. */
 const ctl=(typeof AbortController!=='undefined')?new AbortController():null;
 const abort=ctl?setTimeout(function(){ctl.abort()},8000):null;
 try{
  const j=await api('/api/charts?symbol='+encodeURIComponent(CH.symbol||'')+
   '&tf='+CH.tf+'&n=700',ctl?{signal:ctl.signal}:undefined);
  if(req!==CH_REQ)return;
  CH.bars=j.bars||[];CH.digits=j.digits||CH.digits;CH.quote=j.quote||null;
  CH.history=j.history||{pending:false,loaded:false,bars:0};
  if((j.tfs||[]).length&&!CH.tfs.length){CH.tfs=j.tfs;chPaintTfs()}
  if(!CH.symbol&&j.symbol){CH.symbol=j.symbol;$id('chSym').value=j.symbol}
  /* a recovered chart must also clear the CHART OFFLINE pill: chFail pins
     it and nothing on this page used to unpin it, so one tunnel hiccup left
     a live chart labelled offline until a reload. */
  if(CH.err>0){const p=$id('sysPill'),l=$id('sysLbl');
   if(p&&l&&l.textContent==='CHART OFFLINE'){p.className='status-pill';
    l.textContent='';const d=$id('sysdot');if(d)d.className='dot'}}
  CH.err=0;chPaintMeta();
  const tm=CH.tfs.find(function(x){return +x[1]===+CH.tf});
  if(tm)CH.label=tm[0];
  /* Repaint only when the candles actually changed.  The 250 ms poll hits
     an unchanged payload most of the time, and repainting an identical
     chart four times a second is pure flicker and wasted canvas work.  A
     live bar still changes on every tick, so new data paints immediately. */
  const last=CH.bars.length?CH.bars[CH.bars.length-1]:null;
  const sig=CH.symbol+'|'+CH.tf+'|'+CH.bars.length+'|'+
   (last?last.t+'|'+last.c+'|'+last.h+'|'+last.l:'');
  if(sig!==CH.sig||!CH.layout){CH.sig=sig;chCalc();drawChart()}
 }catch(e){if(req===CH_REQ)chFail(e.message)}
 finally{clearTimeout(abort);CH.loading=false;
  if(CH_PENDING){CH_PENDING=false;chLoad(true)}}}
function chFail(msg){
 CH.err++;
 const wrap=$id('chWrap');
 if(!CH.bars.length){
  wrap.classList.add('empty');
  const el=$id('chEmpty');
  if(el)el.textContent='chart offline - '+msg+' (retrying)'}
 const pill=$id('sysPill');
 if(pill&&CH.err>2){pill.className='status-pill bad';
  $id('sysLbl').textContent='CHART OFFLINE'}}
function chLoadDrawings(){
 try{CH.drawings=JSON.parse(localStorage.getItem('mt5.chart.drawings.v1')||'{}')||{}}
 catch(e){CH.drawings={}}}
function chSaveDrawings(){
 try{localStorage.setItem('mt5.chart.drawings.v1',JSON.stringify(CH.drawings))}
 catch(e){}}
function chDrawKey(){return (CH.symbol||'-').toUpperCase()+'|'+CH.tf}
function chDrawList(){
 const k=chDrawKey();
 if(!CH.drawings[k])CH.drawings[k]=[];
 return CH.drawings[k]}
function chXAt(i){
 const L=CH.layout;if(!L)return 0;
 return L.drawW-L.bw*(L.count-1-i)-L.bw/2}
function chYAt(p){
 const L=CH.layout;if(!L||L.hi===L.lo)return 0;
 return L.padT+(L.hi-p)/(L.hi-L.lo)*L.priceH}
function chXForTime(t){
 const L=CH.layout,v=CH.bars;
 if(!L||!v.length)return 0;
 const start=L.start,end=start+L.count;
 if(t<=v[start].t)
  return chXAt(0)-(v[start].t-t)/Math.max(1,L.tf)*L.bw;
 if(t>=v[end-1].t)
  return chXAt(L.count-1)+(t-v[end-1].t)/Math.max(1,L.tf)*L.bw;
 let lo=start,hi=end-1;
 while(lo<hi){const mid=(lo+hi)>>1;if(v[mid].t<t)lo=mid+1;else hi=mid}
 const i=lo;
 if(v[i].t===t)return chXAt(i-start);
 const i0=i-1,t0=v[i0].t,t1=v[i].t;
 const f=(t-t0)/Math.max(1,t1-t0);
 return chXAt(i0-start)+(chXAt(i-start)-chXAt(i0-start))*f}
function chTimeForX(x){
 const L=CH.layout,v=CH.bars;
 if(!L||!v.length)return 0;
 // floor, not round: a bar spans [centre-bw/2, centre+bw/2), so rounding
  // sent the right half of every bar to the next one and drawings landed
  // half a bar off where they were clicked
  const i=Math.max(0,Math.min(L.count-1,
  Math.floor((x-(L.drawW-L.count*L.bw))/L.bw)));
 return v[L.start+i].t}
function chPriceForY(y){
 const L=CH.layout;if(!L)return 0;
 return L.hi-(y-L.padT)/L.priceH*(L.hi-L.lo)}
function chPoint(e){
 const cv=$id('chCv'),r=cv.getBoundingClientRect();
 const x=e.clientX-r.left,y=e.clientY-r.top;
 return {x:x,y:y,t:chTimeForX(x),p:chPriceForY(y)}}
function chSeries(ctx,vals,start,count,yFn,color,width,dash){
 if(!vals)return;
 ctx.strokeStyle=color;ctx.lineWidth=width||1.2;
 ctx.setLineDash(dash||[]);ctx.beginPath();
 let begun=false;
 for(let i=0;i<count;i++){
  const v=vals[start+i];
  if(v==null||!isFinite(+v)){begun=false;continue}
  const x=chXAt(i),y=yFn(v);
  if(!begun){ctx.moveTo(x,y);begun=true}else ctx.lineTo(x,y)}
 ctx.stroke();ctx.setLineDash([])}
function chBand(ctx,up,lo,start,count,yFn,fill){
 if(!up||!lo)return;
 ctx.beginPath();
 let begun=false;
 for(let i=0;i<count;i++){
  const v=up[start+i];if(v==null)continue;
  const x=chXAt(i),y=yFn(v);
  if(!begun){ctx.moveTo(x,y);begun=true}else ctx.lineTo(x,y)}
 for(let i=count-1;i>=0;i--){
  const v=lo[start+i];if(v==null)continue;
  ctx.lineTo(chXAt(i),yFn(v))}
 ctx.closePath();ctx.fillStyle=fill;ctx.fill()}
function chSameSymbol(a,b){
 a=String(a||'').toUpperCase();b=String(b||'').toUpperCase();
 if(!a||!b)return false;
 if(a===b)return true;
 const ab=a.split('.')[0],bb=b.split('.')[0];
 return ab===bb||a.indexOf(bb)===0||b.indexOf(ab)===0}
function chPositions(){
 const acc=((CH.book&&CH.book.accounts)||{})[String(CH.acc)]||{};
 const ps=acc.positions||[];
 return ps.filter(function(p){return chSameSymbol(p.symbol,CH.symbol)})}
function chDrawPositions(ctx,L){
 if(!CH.ind.positions)return;
 const ps=chPositions();
 ctx.font='9px ui-monospace,Consolas,monospace';ctx.textBaseline='middle';
 for(const p of ps){
  const price=+p.open;if(!(price>0))continue;
  const y=chYAt(price);if(y<L.padT||y>L.padT+L.priceH)continue;
  const side=String(p.side||'').toUpperCase();
  const col=side==='BUY'?TV.up:TV.down;
  ctx.strokeStyle=col;ctx.lineWidth=1;ctx.setLineDash([5,3]);
  ctx.beginPath();ctx.moveTo(0,Math.round(y)+.5);
  ctx.lineTo(L.drawW,Math.round(y)+.5);ctx.stroke();ctx.setLineDash([]);
  const txt=(side==='BUY'?'LONG':'SHORT')+' '+fmt(p.lot,2)+' @ '+chNum(price);
  ctx.textAlign='right';ctx.fillStyle=col;
  ctx.fillText(txt,L.drawW-4,y-7);
  const sl=+p.sl,tp=+p.tp;
  if(sl>0){
   const sy=chYAt(sl);
   if(sy>=L.padT&&sy<=L.padT+L.priceH){
    ctx.strokeStyle='rgba(239,83,80,.7)';ctx.setLineDash([2,3]);
    ctx.beginPath();ctx.moveTo(0,Math.round(sy)+.5);ctx.lineTo(L.drawW,Math.round(sy)+.5);ctx.stroke();
    ctx.setLineDash([]);ctx.fillStyle='rgba(239,83,80,.9)';
    ctx.textAlign='right';ctx.fillText('SL',L.drawW-4,sy-6)}}
  if(tp>0){
   const ty=chYAt(tp);
   if(ty>=L.padT&&ty<=L.padT+L.priceH){
    ctx.strokeStyle='rgba(38,166,154,.7)';ctx.setLineDash([2,3]);
    ctx.beginPath();ctx.moveTo(0,Math.round(ty)+.5);ctx.lineTo(L.drawW,Math.round(ty)+.5);ctx.stroke();
    ctx.setLineDash([]);ctx.fillStyle='rgba(38,166,154,.9)';
    ctx.textAlign='right';ctx.fillText('TP',L.drawW-4,ty-6)}}}}
function chDrawShape(ctx,d,alpha){
 const x1=chXForTime(d.t1),x2=chXForTime(d.t2);
 const y1=chYAt(d.p1),y2=chYAt(d.p2);
 ctx.save();ctx.globalAlpha=alpha==null?1:alpha;
 ctx.strokeStyle=TV.draw;ctx.fillStyle='rgba(240,185,11,.10)';
 ctx.lineWidth=1.3;ctx.setLineDash([]);
 if(d.type==='trend'){
  ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
  ctx.fillStyle=TV.draw;
  ctx.beginPath();ctx.arc(x1,y1,2.4,0,Math.PI*2);ctx.fill();
  ctx.beginPath();ctx.arc(x2,y2,2.4,0,Math.PI*2);ctx.fill()}
 else if(d.type==='rect'){
  ctx.beginPath();ctx.rect(Math.min(x1,x2),Math.min(y1,y2),
   Math.abs(x2-x1),Math.abs(y2-y1));
  ctx.fill();ctx.stroke()}
 else if(d.type==='fib'){
  const levels=[0,0.236,0.382,0.5,0.618,0.786,1];
  const xa=Math.min(x1,x2),xb=Math.max(x1,x2);
  ctx.font='9px ui-monospace,Consolas,monospace';
  ctx.textBaseline='middle';
  for(const lv of levels){
   const p=d.p1+(d.p2-d.p1)*lv;
   const y=chYAt(p);
   ctx.strokeStyle=lv===0||lv===1?'#f0b90b':'rgba(240,185,11,.55)';
   ctx.setLineDash(lv===0||lv===1?[]:[3,3]);
   ctx.beginPath();ctx.moveTo(xa,y);ctx.lineTo(xb,y);ctx.stroke();
   ctx.setLineDash([]);
   ctx.fillStyle='#d1a80b';ctx.textAlign='left';
   ctx.fillText(lv.toFixed(3)+'  '+chNum(p),xb+4,y)}
  ctx.strokeStyle='rgba(240,185,11,.35)';
  ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke()}
 ctx.restore()}
function chDrawMeasure(ctx,L){
 const m=CH.measure;if(!m)return;
 const x1=chXForTime(m.t1),x2=chXForTime(m.t2);
 const y1=chYAt(m.p1),y2=chYAt(m.p2);
 const up=m.p2>=m.p1,col=up?TV.up:TV.down;
 ctx.save();ctx.strokeStyle=col;ctx.fillStyle=up?'rgba(38,166,154,.12)':'rgba(239,83,80,.12)';
 ctx.lineWidth=1.2;ctx.setLineDash([4,3]);
 ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
 ctx.setLineDash([]);
 ctx.beginPath();ctx.rect(Math.min(x1,x2),Math.min(y1,y2),
  Math.abs(x2-x1),Math.abs(y2-y1));ctx.fill();
 ctx.fillStyle=col;
 ctx.beginPath();ctx.arc(x1,y1,2.5,0,Math.PI*2);ctx.fill();
 ctx.beginPath();ctx.arc(x2,y2,2.5,0,Math.PI*2);ctx.fill();
 const pip=Math.pow(10,-Math.max(0,(CH.digits||5)-1));
 const d=m.p2-m.p1,pct=m.p1?(d/m.p1*100):0;
 const txt=(d>=0?'+':'')+(d/pip).toFixed(1)+' pips  '+
  (pct>=0?'+':'')+pct.toFixed(2)+'%';
 ctx.font='10px ui-monospace,Consolas,monospace';ctx.textBaseline='middle';
 const tw=ctx.measureText(txt).width+10;
 const tx=Math.max(2,Math.min(L.drawW-tw-2,(x1+x2)/2-tw/2));
 const ty=Math.max(L.padT+10,Math.min(L.padT+L.priceH-10,(y1+y2)/2-12));
 ctx.fillStyle='rgba(19,23,34,.92)';ctx.fillRect(tx,ty-8,tw,16);
 ctx.strokeStyle=col;ctx.strokeRect(tx+.5,ty-7.5,tw-1,15);
 ctx.fillStyle=col;ctx.textAlign='center';ctx.fillText(txt,tx+tw/2,ty);
 ctx.restore()}
function chDrawingsRender(ctx,L){
 ctx.save();
 ctx.beginPath();ctx.rect(0,L.padT,L.drawW,L.priceH);ctx.clip();
 const list=chDrawList();
 for(const d of list){
  if(d.type==='hline'){
   const y=chYAt(d.p);
   if(y<L.padT||y>L.padT+L.priceH)continue;
   ctx.strokeStyle=TV.draw;ctx.lineWidth=1;ctx.setLineDash([6,3]);
   ctx.beginPath();ctx.moveTo(0,Math.round(y)+.5);
   ctx.lineTo(L.drawW,Math.round(y)+.5);ctx.stroke();ctx.setLineDash([]);
   ctx.font='9px ui-monospace,Consolas,monospace';ctx.textBaseline='middle';
   const txt=chNum(d.p),tw=ctx.measureText(txt).width+10;
   ctx.fillStyle=TV.draw;ctx.fillRect(L.drawW-tw-2,y-8,tw,16);
   ctx.fillStyle='#131722';ctx.textAlign='center';
   ctx.fillText(txt,L.drawW-tw/2-2,y)}
  else chDrawShape(ctx,d,1)}
 if(CH.pending&&CH.preview)
  chDrawShape(ctx,{type:CH.pending.tool,t1:CH.pending.t1,p1:CH.pending.p1,
   t2:CH.preview.t,p2:CH.preview.p},0.75);
 chDrawMeasure(ctx,L);
 ctx.restore()}
function chDrawVolume(ctx,L,start,count,view){
 if(!CH.ind.vol)return;
 const top=L.volTop,h=L.volH;
 let vmax=1;
 for(const b of view){const v=+b.v||0;if(v>vmax)vmax=v}
 ctx.fillStyle=TV.dim;ctx.font='9px ui-monospace,Consolas,monospace';
 ctx.textAlign='left';ctx.textBaseline='middle';
 ctx.fillText('VOL',4,top+9);
 ctx.textAlign='right';
 ctx.fillText('V '+chVol(view[view.length-1]?view[view.length-1].v:0),
  L.drawW-4,top+9);
 for(let i=0;i<count;i++){
  const b=view[i],v=+b.v||0;
  const bh=Math.max(1,v/vmax*h);
  const x=chXAt(i);
  ctx.fillStyle=b.c>=b.o?'rgba(38,166,154,.55)':'rgba(239,83,80,.55)';
  ctx.fillRect(x-L.bw*0.33,top+h-bh,L.bw*0.66,bh)}
 ctx.strokeStyle=TV.grid;ctx.beginPath();
 ctx.moveTo(0,top+.5);ctx.lineTo(L.drawW,top+.5);ctx.stroke()}
function chDrawOsc(ctx,L,start,count,kind){
 if(!kind)return;
 const top=L.oscTop,h=L.oscH;
 ctx.font='9px ui-monospace,Consolas,monospace';ctx.textBaseline='middle';
 if(kind==='rsi'){
  const yFn=function(v){return top+(100-v)/100*h};
  ctx.fillStyle='rgba(239,83,80,.05)';ctx.fillRect(0,top,L.drawW,h*0.3);
  ctx.fillStyle='rgba(38,166,154,.05)';ctx.fillRect(0,top+h*0.7,L.drawW,h*0.3);
  for(const lv of [30,50,70]){
   const y=yFn(lv);
   ctx.strokeStyle=lv===50?'rgba(117,134,150,.35)':'rgba(117,134,150,.5)';
   ctx.setLineDash(lv===50?[3,3]:[]);
   ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(L.drawW,y);ctx.stroke();
   ctx.setLineDash([]);
   ctx.fillStyle=TV.dim;ctx.textAlign='left';ctx.fillText(String(lv),4,y)}
  chSeries(ctx,CH.calc.rsi,start,count,yFn,'#ce93d8',1.3);
  const last=CH.calc.rsi[CH.bars.length-1];
  ctx.fillStyle='#ce93d8';ctx.textAlign='right';
  ctx.fillText('RSI 14'+(last!=null?' '+last.toFixed(1):''),L.drawW-4,top+9)}
 else{
  const m=CH.calc.macd;
  let lo=0,hi=0;
  for(let i=0;i<count;i++){
   const vals=[m.macd[start+i],m.signal[start+i],m.hist[start+i]];
   for(const v of vals){if(v==null||!isFinite(+v))continue;
    if(v<lo)lo=v;if(v>hi)hi=v}}
  if(hi-lo<1e-12){hi=1;lo=-1}
  const pad=(hi-lo)*0.15;lo-=pad;hi+=pad;
  const yFn=function(v){return top+(hi-v)/(hi-lo)*h};
  const y0=yFn(0);
  ctx.strokeStyle='rgba(117,134,150,.45)';ctx.setLineDash([3,3]);
  ctx.beginPath();ctx.moveTo(0,y0);ctx.lineTo(L.drawW,y0);ctx.stroke();
  ctx.setLineDash([]);
  for(let i=0;i<count;i++){
   const v=m.hist[start+i];if(v==null)continue;
   const x=chXAt(i),y=yFn(v);
   ctx.fillStyle=v>=0?'rgba(38,166,154,.55)':'rgba(239,83,80,.55)';
   ctx.fillRect(x-L.bw*0.3,Math.min(y,y0),L.bw*0.6,Math.max(1,Math.abs(y-y0)))}
  chSeries(ctx,m.macd,start,count,yFn,'#42a5f5',1.3);
  chSeries(ctx,m.signal,start,count,yFn,'#ff9800',1.3);
  const mv=m.macd[CH.bars.length-1],sv=m.signal[CH.bars.length-1];
  ctx.fillStyle=TV.dim;ctx.textAlign='right';
  ctx.fillText('MACD 12 26 9'+(mv!=null?'  '+chNum(mv):'')+
   (sv!=null?' / '+chNum(sv):''),L.drawW-4,top+9)}
 ctx.strokeStyle=TV.grid;ctx.beginPath();
 ctx.moveTo(0,top+.5);ctx.lineTo(L.drawW,top+.5);ctx.stroke()}
function drawChart(){
 const cv=$id('chCv'),wrap=$id('chWrap');
 if(!cv||!wrap)return;
 const W=wrap.clientWidth,H=wrap.clientHeight;
 if(!W||!H)return;
 const dpr=Math.min(window.devicePixelRatio||1,2);
 if(cv.width!==Math.round(W*dpr)||cv.height!==Math.round(H*dpr)){
  cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr)}
 const ctx=cv.getContext('2d');
 ctx.setTransform(dpr,0,0,dpr,0,0);
 ctx.fillStyle=TV.bg;ctx.fillRect(0,0,W,H);
 const bars=CH.bars;
 if(!bars.length){CH.layout=null;return}
 if(!CH.calc)chCalc();
 const padR=66,padB=22,padT=8;
 const bw=Math.max(2,CH.zoom);
 const plotW=Math.max(80,W-padR);
 const rightGap=Math.max(30,Math.round(bw*4.5));
 const drawW=Math.max(60,plotW-rightGap);
 const maxBars=Math.max(8,Math.floor(drawW/bw));
 if(CH.follow)CH.offset=0;
 CH.offset=Math.max(0,Math.min(CH.offset,Math.max(0,bars.length-maxBars)));
 const count=Math.min(maxBars,bars.length);
 const end=bars.length-CH.offset;
 const start=Math.max(0,end-count);
 const view=bars.slice(start,end);
 const volOn=!!CH.ind.vol;
 const osc=CH.ind.rsi?'rsi':(CH.ind.macd?'macd':null);
 const volH=volOn?Math.max(34,Math.round(H*0.11)):0;
 const oscH=osc?Math.max(64,Math.round(H*0.18)):0;
 const gapV=volOn?6:0,gapO=osc?6:0;
 const priceH=Math.max(70,H-padB-padT-volH-oscH-gapV-gapO);
 const volTop=padT+priceH+gapV;
 const oscTop=volTop+volH+gapO;
 let lo=Infinity,hi=-Infinity;
 /* Data guard for the auto-fit: one bad print (a broken history bar whose
    open is a whole minute away, a 50$ wick on a 15 s candle) used to define
    the whole scale, which squashed every real candle into a strip at the
    top of the pane and read as "the chart is empty".  Bars whose range is
    wildly wider than this window's median are left out of the fit - they
    still draw, just clipped outside the visible band.  Manual axis zoom
    (pmul/pshift) is unaffected. */
 const ranges=view.map(function(b){return (+b.h)-(+b.l)})
  .sort(function(a,b){return a-b});
 const medRange=ranges[ranges.length>>1]||0;
 const maxRange=medRange>0?medRange*8:0;
 for(const b of view){
  if(maxRange>0&&((+b.h)-(+b.l))>maxRange)continue;
  if(b.h>hi)hi=b.h;if(b.l<lo)lo=b.l}
 if(!isFinite(lo)||!isFinite(hi)){
  lo=Infinity;hi=-Infinity;
  for(const b of view){if(b.h>hi)hi=b.h;if(b.l<lo)lo=b.l}}
 const inc=function(arr){
  if(!arr)return;
  for(let i=0;i<count;i++){
   const v=arr[start+i];
   if(v==null||!isFinite(+v))continue;
   if(v<lo)lo=v;if(v>hi)hi=v}};
 if(CH.ind.ema9)inc(CH.calc.ema9);
 if(CH.ind.ema21)inc(CH.calc.ema21);
 if(CH.ind.sma50)inc(CH.calc.sma50);
 if(CH.ind.sma200)inc(CH.calc.sma200);
 if(CH.ind.vwap)inc(CH.calc.vwap);
 if(CH.ind.bb){inc(CH.calc.bb.up);inc(CH.calc.bb.lo)}
 if(!isFinite(lo)||!isFinite(hi))return;
 if(hi-lo<1e-9){const m=Math.max(Math.abs(hi)*0.0002,1e-9);hi+=m;lo-=m}  const room=(hi-lo)*0.08;hi+=room;lo-=room;
  const rng0=hi-lo;
  /* manual price scale: pmul stretches/shrinks the visible range, pshift
     moves it up/down as a fraction of the range.  1 / 0 = auto fit */
  const mid0=(hi+lo)/2+CH.pshift*rng0,half0=rng0/2*CH.pmul;
  hi=mid0+half0;lo=mid0-half0;
  const xAt=function(i){return drawW-bw*(count-1-i)-bw/2};
 const yAt=function(p){return padT+(hi-p)/(hi-lo)*priceH};
 const L={W:W,H:H,padR:padR,padB:padB,padT:padT,plotW:plotW,drawW:drawW,
  priceH:priceH,volH:volH,oscH:oscH,volTop:volTop,oscTop:oscTop,
  bw:bw,count:count,start:start,lo:lo,hi:hi,tf:CH.tf};
 CH.layout=L;
 ctx.font='11px ui-monospace,Consolas,monospace';
 ctx.textBaseline='middle';
 ctx.lineWidth=1;
 for(let k=0;k<=5;k++){
  const p=hi-(hi-lo)*k/5,y=Math.round(yAt(p))+.5;
  ctx.strokeStyle=TV.grid;ctx.beginPath();ctx.moveTo(0,y);
  ctx.lineTo(plotW,y);ctx.stroke();
  ctx.fillStyle=TV.dim;ctx.textAlign='left';
  ctx.fillText(chNum(p),plotW+8,y)}
 const ticks=Math.max(2,Math.min(8,Math.floor(drawW/120)));
 for(let k=0;k<=ticks;k++){
  const x=k===ticks?drawW-1:(k*(drawW-1)/ticks);
  const bi=Math.max(0,Math.min(count-1,
   Math.floor((x-(drawW-count*bw))/bw)));
  ctx.strokeStyle=TV.grid;ctx.beginPath();
  ctx.moveTo(Math.round(x)+.5,padT);
  ctx.lineTo(Math.round(x)+.5,H-padB);ctx.stroke();
  const lbl=chTime(view[bi].t,CH.tf);
  ctx.fillStyle=TV.dim;
  if(x<34){ctx.textAlign='left';ctx.fillText(lbl,3,H-9)}
  else if(x>drawW-34){ctx.textAlign='right';ctx.fillText(lbl,drawW-3,H-9)}
  else{ctx.textAlign='center';ctx.fillText(lbl,x,H-9)}}
 ctx.strokeStyle=TV.border;ctx.lineWidth=1;
 ctx.beginPath();ctx.moveTo(plotW+.5,0);ctx.lineTo(plotW+.5,H);ctx.stroke();
 ctx.beginPath();ctx.moveTo(0,H-padB+.5);ctx.lineTo(plotW,H-padB+.5);ctx.stroke();
 if(volOn){ctx.beginPath();ctx.moveTo(0,volTop+.5);ctx.lineTo(plotW,volTop+.5);ctx.stroke()}
 if(osc){ctx.beginPath();ctx.moveTo(0,oscTop+.5);ctx.lineTo(plotW,oscTop+.5);ctx.stroke()}
 const bodyW=Math.max(1,Math.min(bw*0.66,bw-1));
 for(let i=0;i<count;i++){
  const b=view[i],up=b.c>=b.o,x=xAt(i);
  const col=up?TV.up:TV.down;
  const yH=yAt(b.h),yL=yAt(b.l),yO=yAt(b.o),yC=yAt(b.c);
  ctx.strokeStyle=col;ctx.lineWidth=1;
  ctx.beginPath();ctx.moveTo(Math.round(x)+.5,Math.round(yH));
  ctx.lineTo(Math.round(x)+.5,Math.round(yL));ctx.stroke();
  const top=Math.min(yO,yC),bot=Math.max(yO,yC);
  ctx.fillStyle=col;
  ctx.fillRect(Math.round(x-bodyW/2),Math.round(top),
   Math.max(1,Math.round(bodyW)),Math.max(1,Math.round(bot-top)))}
 ctx.save();
 ctx.beginPath();ctx.rect(0,padT,drawW,priceH);ctx.clip();
 if(CH.ind.bb){
  chBand(ctx,CH.calc.bb.up,CH.calc.bb.lo,start,count,yAt,'rgba(41,98,255,.06)');
  chSeries(ctx,CH.calc.bb.up,start,count,yAt,'#8f9bb3',1,[3,3]);
  chSeries(ctx,CH.calc.bb.mid,start,count,yAt,'#8f9bb3',1);
  chSeries(ctx,CH.calc.bb.lo,start,count,yAt,'#8f9bb3',1,[3,3])}
 if(CH.ind.ema9)chSeries(ctx,CH.calc.ema9,start,count,yAt,'#f5c542',1.3);
 if(CH.ind.ema21)chSeries(ctx,CH.calc.ema21,start,count,yAt,'#42a5f5',1.3);
 if(CH.ind.sma50)chSeries(ctx,CH.calc.sma50,start,count,yAt,'#ab47bc',1.3);
 if(CH.ind.sma200)chSeries(ctx,CH.calc.sma200,start,count,yAt,'#26c6da',1.3);
 if(CH.ind.vwap)chSeries(ctx,CH.calc.vwap,start,count,yAt,'#ff9800',1.3,[5,3]);
 if(CH.ind.signals){
  for(const s of CH.calc.signals){
   if(s.i<start||s.i>=start+count)continue;
   const b=bars[s.i],x=xAt(s.i-start);
   if(s.dir>0){
    const y=Math.max(padT+4,Math.min(padT+priceH-4,yAt(b.l)+9));
    ctx.fillStyle=TV.up;ctx.beginPath();ctx.moveTo(x,y-4);
    ctx.lineTo(x-4,y+4);ctx.lineTo(x+4,y+4);ctx.closePath();ctx.fill()}
   else{
    const y=Math.max(padT+4,Math.min(padT+priceH-4,yAt(b.h)-9));
    ctx.fillStyle=TV.down;ctx.beginPath();ctx.moveTo(x,y+4);
    ctx.lineTo(x-4,y-4);ctx.lineTo(x+4,y-4);ctx.closePath();ctx.fill()}}}
 chDrawPositions(ctx,L);
 ctx.restore();
 chDrawingsRender(ctx,L);
 chDrawVolume(ctx,L,start,count,view);
 chDrawOsc(ctx,L,start,count,osc);
 const last=view[view.length-1];
 const ly=Math.round(yAt(last.c))+.5;
 ctx.strokeStyle=TV.last;ctx.setLineDash([4,3]);ctx.beginPath();
 ctx.moveTo(0,ly);ctx.lineTo(plotW,ly);ctx.stroke();ctx.setLineDash([]);
 ctx.fillStyle=TV.last;ctx.fillRect(plotW,ly-9,padR,18);
 ctx.fillStyle='#fff';ctx.textAlign='left';
 ctx.fillText(chNum(last.c),plotW+6,ly);
 CH.hoverIdx=-1;
 if(CH.hover&&CH.hover.x>=0&&CH.hover.x<=drawW&&
    CH.hover.y>=padT&&CH.hover.y<=H-padB){
  const i=Math.max(0,Math.min(count-1,
   Math.floor((CH.hover.x-(drawW-count*bw))/bw)));
  const hx=Math.round(xAt(i))+.5,hy=Math.round(CH.hover.y)+.5;
  CH.hoverIdx=start+i;
  ctx.strokeStyle=TV.cross;ctx.setLineDash([3,3]);ctx.lineWidth=1;
  ctx.beginPath();ctx.moveTo(hx,padT);ctx.lineTo(hx,H-padB);ctx.stroke();
  ctx.beginPath();ctx.moveTo(0,hy);ctx.lineTo(plotW,hy);ctx.stroke();
  ctx.setLineDash([]);
  if(hy>=padT&&hy<=padT+priceH){
   const p=hi-(hy-padT)/priceH*(hi-lo);
   ctx.fillStyle='#363a45';ctx.fillRect(plotW,hy-9,padR,18);
   ctx.fillStyle=TV.label;ctx.textAlign='left';
   ctx.fillText(chNum(p),plotW+6,hy)}
  ctx.fillStyle='#363a45';ctx.textAlign='center';
  const lbl=chTime(view[i].t,CH.tf),lw=ctx.measureText(lbl).width+12;
  ctx.fillRect(Math.max(0,Math.min(plotW-lw,hx-lw/2)),H-19,lw,18);
  ctx.fillStyle=TV.label;
  ctx.fillText(lbl,Math.max(lw/2,Math.min(plotW-lw/2,hx)),H-9)}
 const hb=CH.hoverIdx>=0?CH.bars[CH.hoverIdx]:bars[bars.length-1];
 const html=chLegendHTML(hb,CH.hoverIdx>=0?CH.hoverIdx:bars.length-1);
 if(html!==CH.legendHTML){CH.legendHTML=html;$id('chLegend').innerHTML=html}}
function chQuote(){
 if(CH.quote&&(CH.quote.bid!=null||CH.quote.ask!=null))return CH.quote;
 const spots=(CH.book&&CH.book.spots)||{};
 let q=spots[CH.symbol];
 if(q==null){
  for(const k in spots){
   if(chSameSymbol(k,CH.symbol)){q=spots[k];break}}}
 if(Array.isArray(q))return {bid:q[0],ask:q[1]};
 return q||{}}
function chFb(text,kind){
 CH.fb={text:text,kind:kind||'',ts:Date.now()};
 chPaintTrade()}
function chPaintTrade(){
 const tw=$id('chTrade');if(!tw)return;
 const q=chQuote();
 const bid=+q.bid,ask=+q.ask,has=isFinite(bid)&&bid>0;
 $id('ctSym').textContent=CH.symbol||'-';
 $id('ctQuote').textContent=(has?chNum(bid):'-')+' / '+
  (isFinite(ask)&&ask>0?chNum(ask):'-');
 $id('ctSellPx').textContent=has?chNum(bid):'-';
 $id('ctBuyPx').textContent=(isFinite(ask)&&ask>0)?chNum(ask):'-';
 for(const b of document.querySelectorAll('#ctAccs button'))
  b.classList.toggle('on',+b.getAttribute('data-acc')===+CH.acc);
 const lot=$id('ctLot');if(lot&&document.activeElement!==lot)
  lot.value=(+CH.lot).toFixed(2);
 const qty=$id('ctQty');if(qty&&document.activeElement!==qty)
  qty.value=String(CH.qty);
 for(const b of document.querySelectorAll('#ctLotChips button'))
  b.classList.toggle('on',Math.abs(+b.getAttribute('data-lot')-CH.lot)<1e-9);
 for(const b of document.querySelectorAll('#ctQtyChips button'))
  b.classList.toggle('on',+b.getAttribute('data-qty')===CH.qty);
 const a=((CH.book&&CH.book.accounts)||{})[String(CH.acc)]||{};
 const bal=+a.balance,free=+a.margin_free;
 let fb='market execution · A'+CH.acc;
 if(isFinite(bal)&&isFinite(free))
  fb='A'+CH.acc+' · bal '+fmt(bal,2)+' · free '+fmt(free,2);
 let kind='';
 if(CH.busy){fb='sending order...';kind=''}
 else if(CH.fb.text&&Date.now()-CH.fb.ts<7000){fb=CH.fb.text;kind=CH.fb.kind}
 const fbEl=$id('ctFb');
 if(fbEl){fbEl.textContent=fb;fbEl.className='ct-fb'+(kind?' '+kind:'')}
 const off=!has||CH.busy;
 for(const id of ['ctSell','ctBuy']){
  const b=$id(id);if(!b)continue;
  b.disabled=off;b.classList.toggle('off',off)}
 const cbtn=$id('ctClose');
 if(cbtn){
  const n=chAccPositions().length;
  const cn=$id('ctCloseN');if(cn)cn.textContent=String(n);
  cbtn.disabled=!n||CH_CLOSING;
  cbtn.classList.toggle('off',cbtn.disabled)}}
function chSetAcc(n){
 CH.acc=+n===2?2:1;
 chSaveSoon();chPaintTrade();chLoadBook();drawChart()}
function chSetLot(v){
 v=parseFloat(v);
 if(!isFinite(v))v=0.01;
 v=Math.max(0.01,Math.min(100,Math.round(v*100)/100));
 CH.lot=v;chSaveSoon();chPaintTrade()}
function chSetQty(v){
 v=parseInt(v,10);
 if(!isFinite(v))v=1;
 v=Math.max(1,Math.min(50,v));
 CH.qty=v;chSaveSoon();chPaintTrade()}
async function chTrade(side){
 if(CH.busy)return;
 const lot=+CH.lot,qty=+CH.qty;
 if(!(lot>0)||!(qty>0)){chFb('bad lot / qty','err');return}
 if(!CH.symbol){chFb('pick a symbol first','err');return}
 const q=chQuote(),px=side==='BUY'?+q.ask:+q.bid;
 CH.busy=true;chFb('sending '+side+' '+qty+'x'+lot+'...','');
 try{
  const j=await post('/api/trade',{account:CH.acc,symbol:CH.symbol,
   side:side,lot:lot,n:qty});
  const sent=String(j&&j.detail||'').trim()==='sent';
  chFb((sent?'SENT ':'FILLED ')+side+' '+qty+'x'+lot+' @ '+
   (px>0?chNum(px):'-')+(j&&j.ms?(' · '+j.ms+' ms'):''),'ok');
  toast('order sent: '+side+' '+CH.symbol,true);
  chLoadBook();chLoad(true)
 }catch(e){
  chFb('REJECTED: '+e.message,'err');
  toast('order rejected: '+e.message,false)}
 finally{CH.busy=false;chPaintTrade()}}
function chAccPositions(){
 const a=((CH.book&&CH.book.accounts)||{})[String(CH.acc)]||{};
 return a.positions||[]}
/* Close every position on the account selected in this ticket.  Same route
   the panel's red bar uses, so the server-side verify/retry applies here
   too; the confirm names the account and the count because it is the one
   button in the chart that can wipe a whole book. */
async function chCloseAll(){
 if(CH_CLOSING)return;
 const ps=chAccPositions();
 if(!ps.length){chFb('nothing open on A'+CH.acc,'err');return}
 CH_CLOSING=true;
 chFb('closing '+ps.length+' position(s) on A'+CH.acc+'...','');
 try{
  const j=await post('/api/close',{account:CH.acc,symbol:'ALL'});
  chFb('closing '+ps.length,'ok');
  toast('closing '+ps.length+' position(s) on A'+CH.acc,true);
  chLoadBook();chLoad(true)
 }catch(e){
  chFb('CLOSE FAILED: '+e.message,'err');
  toast('close failed: '+e.message,false)
 }finally{CH_CLOSING=false;chPaintTrade()}}
async function chLoadBook(){
 if(CH_BOOK_LOADING||document.hidden)return;
 CH_BOOK_LOADING=true;
 try{const j=await api('/api/panel',{poll:1});CH.book=j;
  /* the position overlay only changes when the book does; redrawing the
     whole canvas every 1.5 s for an unchanged book was wasted work */
  const sig=JSON.stringify((j&&j.accounts)||{});
  const changed=sig!==CH_BOOK_SIG;CH_BOOK_SIG=sig;
  chPaintTrade();if(changed)drawChart()}
 catch(e){}
 finally{CH_BOOK_LOADING=false}}
function chCursor(){return CH.tool==='cross'?'crosshair':'crosshair'}
function chPaintTools(){
 for(const b of document.querySelectorAll('#chTools [data-ind]'))
  b.classList.toggle('on',!!CH.ind[b.getAttribute('data-ind')]);
 for(const b of document.querySelectorAll('#chTools [data-tool]'))
  b.classList.toggle('on',b.getAttribute('data-tool')===CH.tool);
 const hint=$id('chHint');
 if(hint){
  const map={cross:'drag to pan · scroll to zoom',
   hline:'click to place a horizontal line',
   trend:'drag from start to end',rect:'drag a box',
   fib:'drag from swing low to high',measure:'drag to measure the move'};
  hint.textContent=map[CH.tool]||''}
 const wrap=$id('chWrap');if(wrap)wrap.style.cursor=chCursor()}
function chSetTool(t){
 CH.tool=t;CH.pending=null;CH.preview=null;CH.measure=null;
 chSaveSoon();chPaintTools();drawChart()}
function chToggleInd(k){
 if(k==='rsi'){CH.ind.rsi=!CH.ind.rsi;if(CH.ind.rsi)CH.ind.macd=false}
 else if(k==='macd'){CH.ind.macd=!CH.ind.macd;if(CH.ind.macd)CH.ind.rsi=false}
 else CH.ind[k]=!CH.ind[k];
 chSaveSoon();chPaintTools();drawChart()}
function chInitTools(){
 for(const b of document.querySelectorAll('#chTools [data-ind]'))
  b.onclick=function(){chToggleInd(this.getAttribute('data-ind'))};
 for(const b of document.querySelectorAll('#chTools [data-tool]'))
  b.onclick=function(){chSetTool(this.getAttribute('data-tool'))};
 const clr=$id('chClearDraw');
 if(clr)clr.onclick=function(){
  CH.drawings[chDrawKey()]=[];chSaveDrawings();drawChart();
  toast('drawings cleared',true)};
 const full=$id('chFull');
 if(full)full.onclick=function(){
  const panel=$id('chPanel');
  if(document.fullscreenElement){document.exitFullscreen().catch(function(){})}
  else if(panel&&panel.requestFullscreen){
   panel.requestFullscreen().catch(function(){})}
  setTimeout(drawChart,120)};
 chPaintTools()}
function chInitTrade(){
 const lotChips=$id('ctLotChips');
 if(lotChips)lotChips.innerHTML=[0.01,0.05,0.1,0.5,1].map(function(v){
  return '<button data-lot="'+v+'">'+v+'</button>'}).join('');
 const qtyChips=$id('ctQtyChips');
 if(qtyChips)qtyChips.innerHTML=[1,2,3,5].map(function(v){
  return '<button data-qty="'+v+'">'+v+'x</button>'}).join('');
 for(const b of document.querySelectorAll('.ct-step[data-lot]'))
  b.onclick=function(){
   const inp=$id('ctLot');
   chSetLot(parseFloat((inp&&inp.value)||0)+parseFloat(this.getAttribute('data-lot')))};
 for(const b of document.querySelectorAll('#ctLotChips [data-lot]'))
  b.onclick=function(){chSetLot(parseFloat(this.getAttribute('data-lot')))};
 for(const b of document.querySelectorAll('.ct-step[data-qty]'))
  b.onclick=function(){
   const inp=$id('ctQty');
   chSetQty(parseInt((inp&&inp.value)||0,10)+parseInt(this.getAttribute('data-qty'),10))};
 for(const b of document.querySelectorAll('#ctQtyChips [data-qty]'))
  b.onclick=function(){chSetQty(parseInt(this.getAttribute('data-qty'),10))};
 for(const b of document.querySelectorAll('#ctAccs button'))
  b.onclick=function(){chSetAcc(this.getAttribute('data-acc'))};
 const lot=$id('ctLot');
 if(lot){lot.onchange=function(){chSetLot(this.value)};
  lot.onkeydown=function(e){if(e.key==='Enter'){e.preventDefault();chSetLot(this.value)}}}
 const qty=$id('ctQty');
 if(qty){qty.onchange=function(){chSetQty(this.value)};
  qty.onkeydown=function(e){if(e.key==='Enter'){e.preventDefault();chSetQty(this.value)}}}
 const sell=$id('ctSell'),buy=$id('ctBuy');
 if(sell)sell.onclick=function(){chTrade('SELL')};
 if(buy)buy.onclick=function(){chTrade('BUY')};
 const closeAll=$id('ctClose');
 if(closeAll)closeAll.onclick=function(){chCloseAll()};
 const min=$id('ctMin');
 if(min)min.onclick=function(){
  const tw=$id('chTrade');if(!tw)return;
  tw.classList.toggle('min');
  this.textContent=tw.classList.contains('min')?'+':'−'};
 const tw=$id('chTrade');
 if(tw){
  for(const ev of ['pointerdown','pointerup','pointermove','wheel','dblclick'])
   tw.addEventListener(ev,function(e){e.stopPropagation()},{passive:false})}
 chPaintTrade()}
/* One repaint per animation frame at most.  Pointermove fires faster than
   the screen refreshes, and every event used to run a full redraw, so a
   drag queued far more canvas work than the display could ever show. */
function chDrawSoon(){
 if(CH_RAF)return;
 CH_RAF=requestAnimationFrame(function(){CH_RAF=0;drawChart()})}
function chInit(){
 const cv=$id('chCv'),wrap=$id('chWrap');
 if(!cv||!wrap)return;
 /* price axis: drag up/down to stretch the scale, wheel over it to zoom
   the scale, drag while holding shift is not needed - the axis itself is
   the handle. double-click resets to auto fit */
 const axisX=function(e){const r=wrap.getBoundingClientRect();return e.clientX-r.left};
 const onAxis=function(x){const L=CH.layout;return !!L&&x>=L.plotW};
 wrap.addEventListener('wheel',function(e){
  if(onAxis(axisX(e))){
   e.preventDefault();
   CH.pmul=chClamp(CH.pmul*(e.deltaY>0?1.12:0.89),0.2,20);
   chSaveSoon();chDrawSoon();return}
  e.preventDefault();
  CH.zoom=Math.max(3,Math.min(42,CH.zoom*(e.deltaY>0?0.86:1.16)));
  CH.follow=CH.offset===0;
  chSaveSoon();chDrawSoon()},{passive:false});
 wrap.addEventListener('pointerdown',function(e){
  const pt=chPoint(e);
  CH.hover={x:pt.x,y:pt.y};
  try{wrap.setPointerCapture(e.pointerId)}catch(err){}
  if(onAxis(pt.x)){
   CH_DRAG={mode:'axis',y:e.clientY,mul:CH.pmul,shift:CH.pshift};
   wrap.style.cursor='ns-resize';return}
  if(CH.tool==='cross'){
   CH_DRAG={mode:'pan',x:e.clientX,off:CH.offset};
   wrap.style.cursor='grabbing';drawChart();return}
  if(CH.tool==='hline'){
   chDrawList().push({type:'hline',p:pt.p});
   chSaveDrawings();drawChart();return}
  if(CH.tool==='measure'){
   CH_DRAG={mode:'measure',t1:pt.t,p1:pt.p};
   CH.measure={t1:pt.t,p1:pt.p,t2:pt.t,p2:pt.p};
   wrap.style.cursor='crosshair';drawChart();return}
  CH_DRAG={mode:'draw',tool:CH.tool,t1:pt.t,p1:pt.p};
  CH.pending={tool:CH.tool,t1:pt.t,p1:pt.p};
  CH.preview={t:pt.t,p:pt.p};
  wrap.style.cursor='crosshair';drawChart()});
 wrap.addEventListener('pointermove',function(e){
  const pt=chPoint(e);
  CH.hover={x:pt.x,y:pt.y};
  if(CH_DRAG&&CH_DRAG.mode==='axis'){
   const dy=(e.clientY-CH_DRAG.y)/Math.max(60,CH.layout?CH.layout.priceH:200);
   CH.pmul=chClamp(CH_DRAG.mul*Math.pow(2,dy*2),0.2,20);
   chSaveSoon();chDrawSoon();return}
  if(CH_DRAG&&CH_DRAG.mode==='draw'){
   CH.preview={t:pt.t,p:pt.p};chDrawSoon();return}
  if(CH_DRAG&&CH_DRAG.mode==='measure'){
   CH.measure={t1:CH_DRAG.t1,p1:CH_DRAG.p1,t2:pt.t,p2:pt.p};
   chDrawSoon();return}
  if(CH_DRAG&&CH_DRAG.mode==='pan'){
   const shift=Math.round((e.clientX-CH_DRAG.x)/Math.max(2,CH.zoom));
   CH.offset=Math.max(0,CH_DRAG.off+shift);
   CH.follow=CH.offset===0;chDrawSoon();return}
  chDrawSoon()});
 const end=function(){
  if(CH_DRAG&&CH_DRAG.mode==='draw'&&CH.pending&&CH.preview){
   const p=CH.preview;
   const dx=Math.abs(chXForTime(p.t)-chXForTime(CH.pending.t1));
   const dy=Math.abs(chYAt(p.p)-chYAt(CH.pending.p1));
   if(dx>2||dy>2){
    chDrawList().push({type:CH.pending.tool,t1:CH.pending.t1,
     p1:CH.pending.p1,t2:p.t,p2:p.p});
    chSaveDrawings()}}
  if(CH_DRAG&&CH_DRAG.mode==='measure'&&CH.measure){
   const m=CH.measure;
   if(Math.abs(chXForTime(m.t2)-chXForTime(m.t1))<2&&
      Math.abs(chYAt(m.p2)-chYAt(m.p1))<2)CH.measure=null}
  CH.pending=null;CH.preview=null;CH_DRAG=null;
  wrap.style.cursor=chCursor();drawChart()};
 wrap.addEventListener('pointerup',end);
 wrap.addEventListener('pointercancel',function(){
  CH.pending=null;CH.preview=null;CH.measure=null;CH_DRAG=null;
  wrap.style.cursor=chCursor();drawChart()});
 wrap.addEventListener('pointerleave',function(){
  if(CH_DRAG)return;
  CH.hover=null;CH.hoverIdx=-1;
  const b=CH.bars[CH.bars.length-1];
  if(b)$id('chLegend').innerHTML=chLegendHTML(b,CH.bars.length-1);
  drawChart()});
 wrap.addEventListener('dblclick',function(){
  const L=CH.layout;
  const x=CH.hover?CH.hover.x:-1;
  if(L&&x>=L.plotW){CH.pmul=1;CH.pshift=0;chSaveSoon();drawChart();return}
  CH.zoom=9;CH.offset=0;CH.follow=true;CH.measure=null;chSaveSoon();drawChart()});
 window.addEventListener('resize',function(){chDrawSoon()});
 document.addEventListener('fullscreenchange',function(){setTimeout(drawChart,80)})}
function chInitSym(){
 const inp=$id('chSym');if(!inp)return;
 if(CH.symbol)inp.value=CH.symbol;
 const pick=function(){
  const raw=String(inp.value||'').trim();
  if(!raw)return;
  const hit=(CH.syms||[]).find(function(s){
   return String(s).toUpperCase()===raw.toUpperCase()});
  const sym=hit||raw;
  inp.value=sym;
  if(sym===CH.symbol)return;
  CH.symbol=sym;CH.bars=[];CH.hoverIdx=-1;CH.offset=0;CH.follow=true;
  CH.pmul=1;CH.pshift=0;chSaveSoon();
  CH.pending=null;CH.preview=null;CH.measure=null;
  chLoad(true)};
 inp.addEventListener('change',pick);
 inp.addEventListener('keydown',function(e){
  if(e.key==='Enter'){e.preventDefault();pick()}})}
chLoadDrawings();chLoadSettings();
chInitSym();chInitTools();chInitTrade();chInit();chLoadSymbols();
/* nothing is watching a hidden tab: stop the 250 ms candle poll and the
   1.5 s position poll, then refresh both the moment it is shown again */
pollLoop(chLoad,250);
pollLoop(chLoadBook,1500);
document.addEventListener('visibilitychange',function(){
 if(document.hidden)return;chLoad(true);chLoadBook()});
"""


def render_charts() -> str:
    return _render_page(CHARTS_TMPL, css=CSS, js=CHARTS_JS)
