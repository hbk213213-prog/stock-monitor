"""Interactive HTML dashboard — self-contained, no external assets.

Colors follow the app's theme vars when embedded in Hermes (::preview) and fall
back to sensible dark values when opened as a standalone file.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>行情监控 · Stock Monitor</title>
<style>
:root{
  --bg:var(--background,#0d1117); --fg:var(--foreground,#e6edf3);
  --muted:var(--muted-foreground,#8b949e); --line:var(--border,#21262d);
  --card:var(--card,#11161d); --accent:var(--accent,#3b82f6);
  --up:#e5484d; --down:#2f9e44; --warn:#f59f00; /* CN convention: red = up */
}
*{box-sizing:border-box}
body{margin:0;padding:0 0 24px;background:var(--bg);color:var(--fg);
  font:14px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
header{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;padding:14px 0 10px}
h1{font-size:17px;margin:0;font-weight:600;letter-spacing:.2px}
.meta{color:var(--muted);font-size:12px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;margin:6px 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card .k{color:var(--muted);font-size:12px;margin-bottom:6px}
.card .v{font-size:20px;font-weight:600;font-variant-numeric:tabular-nums}
.card .s{font-size:12px;color:var(--muted);margin-top:2px}
.up{color:var(--up)} .down{color:var(--down)} .flat{color:var(--muted)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
  border-radius:10px;overflow:hidden}
th,td{padding:8px 10px;text-align:left;border-bottom:1px solid var(--line);font-size:13px;
  font-variant-numeric:tabular-nums;white-space:nowrap}
th{color:var(--muted);font-weight:500;font-size:12px;cursor:pointer;user-select:none}
th.num,td.num{text-align:right}
tr:last-child td{border-bottom:none}
tr.row:hover td{background:rgba(127,127,127,.07);cursor:pointer}
tr.row.active td{background:rgba(59,130,246,.10)}
tr.row.active td:first-child{box-shadow:inset 2px 0 0 var(--accent)}
input[type=search]{background:var(--card);border:1px solid var(--line);color:var(--fg);
  border-radius:8px;padding:6px 10px;font-size:13px;min-width:200px;outline:none}
input[type=search]:focus{border-color:var(--accent)}
.toolbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:14px 0 8px}
.section-title{margin:18px 0 8px;font-size:13px;color:var(--muted);letter-spacing:.6px}
.pill{display:inline-block;padding:1px 7px;border-radius:99px;font-size:11px;border:1px solid var(--line);color:var(--muted)}
.pill.live{border-color:var(--up);color:var(--up)}
.sessions{display:flex;gap:6px;flex-wrap:wrap;margin:-6px 0 10px}
svg text{font-size:9px;fill:var(--muted)}
.spark{width:110px;height:26px;vertical-align:middle}
.empty{padding:26px;text-align:center;color:var(--muted);font-size:13px}
#chart{width:100%;height:200px;background:var(--card);border:1px solid var(--line);border-radius:10px}
.hint{color:var(--muted);font-size:11.5px;margin-top:6px}
@media (max-width:640px){.hide-sm{display:none}}
__CHART_CSS__
</style>
</head>
<body>
<header>
  <h1>📈 行情监控</h1>
  <span class="meta" id="stamp"></span>
  <span class="meta" id="providers"></span>
</header>
<div class="sessions" id="sessions"></div>

<div class="cards" id="cards"></div>

<div class="toolbar">
  <input type="search" id="q" placeholder="筛选持仓/自选，或搜新标的（名称/代码）">
  <span class="pill" id="counts"></span>
</div>

<div id="search-panel" class="search-panel" style="display:none"></div>

<div class="section-title">持仓 PORTFOLIO</div>
<table id="pf"><thead></thead><tbody></tbody></table>

<div class="section-title">自选 WATCHLIST</div>
<table id="wl"><thead></thead><tbody></tbody></table>

__KLINE__

<div class="section-title">提醒 ALERTS</div>
<table id="al"><thead></thead><tbody></tbody></table>

<script>
const DATA = __DATA__;
const fmt = (v, d=2) => (v===null||v===undefined||isNaN(v)) ? '—' : Number(v).toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d});
/* Shares need real precision: rounding to 0 decimals showed "0" for 0.05 BTC and
   implied an empty position. Integers stay clean; fractions keep up to 6 decimals. */
const fmtShares = v => {
  if(v===null||v===undefined||isNaN(v)) return '—';
  const n = Number(v);
  if(Number.isInteger(n)) return n.toLocaleString('zh-CN');
  return n.toLocaleString('zh-CN',{maximumFractionDigits:6});
};
const pct = v => (v===null||v===undefined||isNaN(v)) ? '—' : (v>0?'+':'')+Number(v).toFixed(2)+'%';
const cls = v => v===null||v===undefined||isNaN(v) ? 'flat' : (v>0?'up':(v<0?'down':'flat'));
const color = v => v>0?'var(--up)':(v<0?'var(--down)':'var(--muted)');
const cur = c => c==='USD'||c==='USDT'?'$':(c==='HKD'?'HK$':'');

function cards(){
  const t = DATA.totals || {};
  const items = [
    ['总市值', cur(t.currency)+fmt(t.market_value), ''],
    ['总盈亏', cur(t.currency)+fmt(t.pnl), pct(t.pnl_pct), cls(t.pnl)],
    ['今日盈亏', cur(t.currency)+fmt(t.day_pnl), '', cls(t.day_pnl)],
    ['持仓 / 自选', (DATA.portfolio||[]).length+' / '+(DATA.watchlist||[]).length, '', ''],
    ['待触发提醒', (DATA.alerts||[]).filter(a=>a.state!=='fired').length+' 条', '', ''],
  ];
  document.getElementById('cards').innerHTML = items.map(([k,v,s,c])=>
    `<div class="card"><div class="k">${k}</div><div class="v ${c||''}">${v}</div><div class="s">${s||''}</div></div>`).join('');
}

function spark(sym){
  const h = (DATA.history||{})[sym] || [];
  if (h.length < 2) return '<span class="flat">—</span>';
  const ys = h.map(p=>p.p), mn=Math.min(...ys), mx=Math.max(...ys), sp=(mx-mn)||1;
  const pts = ys.map((y,i)=>`${(i/(ys.length-1)*108).toFixed(1)},${(24-(y-mn)/sp*22).toFixed(1)}`).join(' ');
  return `<svg class="spark" viewBox="0 0 110 26"><polyline fill="none" stroke="${color(ys[ys.length-1]-ys[0])}" stroke-width="1.6" points="${pts}"/></svg>`;
}

const PF_COLS = [
  ['symbol','标的'],['name','名称'],['price','现价','num'],['change_pct','今日','num'],
  ['shares','持仓','num'],['cost','成本','num'],['market_value','市值','num'],
  ['pnl','盈亏','num'],['pnl_pct','盈亏%','num'],['day_pnl','今日盈亏','num'],['spark','']
];
const WL_COLS = [
  ['symbol','标的'],['name','名称'],['price','现价','num'],['change_pct','今日','num'],
  ['high','最高','num'],['low','最低','num'],['extra','其它'],['spark','']
];

function setHead(table, cols){
  table.querySelector('thead').innerHTML = '<tr>'+cols.map(c=>
    `<th class="${c[2]==='num'?'num':''}" data-k="${c[0]}">${c[1]}</th>`).join('')+'</tr>';
}

function rowHtml(r, cols){
  const q = r.quote || {};
  return '<tr class="row" data-sym="'+r.symbol+'">'+cols.map(c=>{
    const k=c[0];
    if(k==='spark') return '<td>'+spark(r.symbol)+'</td>';
    if(k==='symbol') return `<td><b>${r.symbol}</b></td>`;
    if(k==='name') return `<td>${r.name || q.name || '—'}</td>`;
    if(k==='price') return `<td class="num ${cls(q.change_pct)}">${fmt(q.price, q.price<10?3:2)}</td>`;
    if(k==='change_pct') return `<td class="num ${cls(q.change_pct)}">${pct(q.change_pct)}</td>`;
    if(k==='shares') return `<td class="num">${fmtShares(r.shares)}</td>`;
    if(k==='cost') return `<td class="num">${fmt(r.cost,4)}</td>`;
    if(k==='market_value') return `<td class="num" title="${r.currency||''}">${cur(r.currency)}${fmt(r.market_value)}</td>`;
    if(k==='pnl') return `<td class="num ${cls(r.pnl)}">${fmt(r.pnl)}</td>`;
    if(k==='pnl_pct') return `<td class="num ${cls(r.pnl_pct)}">${pct(r.pnl_pct)}</td>`;
    if(k==='day_pnl') return `<td class="num ${cls(r.day_pnl)}">${fmt(r.day_pnl)}</td>`;
    if(k==='high') return `<td class="num">${fmt((q.extra||{}).high)}</td>`;
    if(k==='low') return `<td class="num">${fmt((q.extra||{}).low)}</td>`;
    if(k==='extra'){
      const e=q.extra||{};
      const bits=[];
      if(q.market==='fund'){ if(e.nav) bits.push('净值 '+e.nav+(e.nav_date?' @'+e.nav_date:'')); if(e.fund_type) bits.push(e.fund_type); }
      if(q.market==='crypto'){ if(e.high_24h) bits.push('24h高 '+fmt(e.high_24h)); }
      if(q.market==='a' && e.pe) bits.push('PE '+e.pe);
      if(e.turnover_pct) bits.push('换手 '+e.turnover_pct+'%');
      if(q.as_of) bits.push(String(q.as_of).replace(/^\d{4}-?/, ''));
      if(q.error) bits.push('⚠ '+q.error.slice(0,40));
      return `<td class="hide-sm flat">${bits.join(' · ')||'—'}</td>`;
    }
    return '<td class="num">'+(r[k]??'—')+'</td>';
  }).join('')+'</tr>';
}

function render(){
  const q = (document.getElementById('q').value||'').trim().toLowerCase();
  const keep = r => !q || (r.symbol+' '+(r.name||'')+' '+((r.quote||{}).name||'')).toLowerCase().includes(q);

  const pf = document.getElementById('pf');
  setHead(pf, PF_COLS);
  const prows = (DATA.portfolio||[]).filter(keep);
  pf.querySelector('tbody').innerHTML = prows.length
    ? prows.map(r=>rowHtml(r,PF_COLS)).join('')
    : '<tr><td class="empty" colspan="'+PF_COLS.length+'">暂无持仓 <span class="pill">stock_portfolio add</span></td></tr>';

  const wl = document.getElementById('wl');
  setHead(wl, WL_COLS);
  const wrows = (DATA.watchlist||[]).filter(keep);
  wl.querySelector('tbody').innerHTML = wrows.length
    ? wrows.map(r=>rowHtml(r,WL_COLS)).join('')
    : '<tr><td class="empty" colspan="'+WL_COLS.length+'">暂无自选 <span class="pill">stock_watchlist add</span></td></tr>';

  const al = document.getElementById('al');
  setHead(al, [['symbol','标的'],['desc','条件'],['state','状态'],['note','备注'],['id','ID']]);
  const rules = DATA.alerts||[];
  al.querySelector('tbody').innerHTML = rules.length ? rules.map(r=>{
    const fired = r.state==='fired';
    return `<tr><td><b>${r.symbol}</b></td><td>${r.desc||''}</td>
      <td>${fired?'<span class="up">🔔 已触发</span>':'<span class="flat">💤 待触发</span>'}</td>
      <td class="flat">${r.note||''}</td><td class="flat">${r.id}</td></tr>`;
  }).join('') : '<tr><td class="empty" colspan="5">暂无提醒规则</td></tr>';

  document.querySelectorAll('tr.row').forEach(tr=>
    tr.onclick=()=>drawChart(tr.dataset.sym, true));
  // Highlight the row backing the chart. Guarded because render() runs once before
  // the chart module's top-level `const KL` exists (TDZ), and an unguarded read here
  // would abort the whole script block.
  try {
    if(typeof KL === 'object' && KL.sym){
      document.querySelectorAll('tr.row').forEach(tr=>{
        if(tr.dataset.sym === KL.sym) tr.classList.add('active');
      });
    }
  } catch(e) { /* chart not initialised yet — first render */ }
  const first = (DATA.portfolio||[])[0]?.symbol || (DATA.watchlist||[])[0]?.symbol;
  if(first) drawChart(first);      // drawChart itself ignores this once userPicked
}

function drawChart(sym, fromUser){
  // The real OHLC chart replaced the local-sample sparkline. `render()` can fire
  // before the chart module below has initialised its state (a top-level `const`),
  // and touching that binding early throws a TDZ ReferenceError which aborts the
  // whole script block. Probe inside try/catch and defer until it is ready.
  let ready = false;
  try { ready = typeof klSelect === 'function' && typeof KL === 'object'; } catch(e) { ready = false; }
  if(!ready){
    if(fromUser) requestAnimationFrame(() => drawChart(sym, fromUser));
    return;   // auto-selection is retried by the caller; never spin
  }
  // A live snapshot re-renders the tables and calls back in with the *first* row.
  // Once the user has picked a symbol, that must not hijack their choice.
  if(!fromUser && KL.userPicked){ return; }
  klSelect(sym, fromUser);
}

document.getElementById('q').addEventListener('input', onSearchInput);
document.getElementById('stamp').textContent = '更新于 ' + (DATA.generated_at||'');
document.getElementById('providers').textContent = '数据源 ' + ((DATA.providers||[]).join(' → '));

/* ── search ────────────────────────────────────────────────────────
   Typing filters the two tables; anything that is not already in them also
   queries the symbol resolver so the user can look up a new stock by name.
   Returns nothing when offline (static snapshot) — filtering still works. */
let searchTimer = null, searchSeq = 0;
function onSearchInput(){
  render();                                   // always filter the local tables first
  const q = (document.getElementById('q').value || '').trim();
  clearTimeout(searchTimer);
  if(q.length < 1){ hideSearch(); return; }
  searchTimer = setTimeout(() => runSearch(q), 300);   // debounce upstream calls
}

function hideSearch(){
  const p = document.getElementById('search-panel');
  p.style.display = 'none';
  p.innerHTML = '';
}

function runSearch(q){
  const panel = document.getElementById('search-panel');
  // static snapshot / no server: filtering is all we can do
  if(!DATA.live && location.protocol === 'file:'){
    panel.style.display = 'block';
    panel.innerHTML = '<div class="search-hint">静态快照无法查询新标的，用 serve 后即可在线搜索</div>';
    return;
  }
  const seq = ++searchSeq;
  // Clear immediately. Leaving the previous query's rows on screen while the new
  // request is in flight makes them look like matches for the new text.
  panel.style.display = 'block';
  panel.innerHTML = '<div class="search-hint">搜索中…</div>';
  // The upstream suggest API routinely takes 2-3s; abort rather than spin forever.
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 9000);
  fetch('/api/search?q=' + encodeURIComponent(q), {cache: 'no-store', signal: ctl.signal})
    .then(r => {
      if(!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(d => {
      clearTimeout(timer);
      if(seq !== searchSeq) return;          // a newer keystroke already fired
      drawResults(d.results || []);
    })
    .catch(err => {
      clearTimeout(timer);
      if(seq !== searchSeq) return;
      panel.innerHTML = '<div class="search-hint">搜索超时，请重试或换个关键词</div>';
    });
}

function drawResults(rows){
  const panel = document.getElementById('search-panel');
  panel.style.display = 'block';
  if(!rows.length){
    panel.innerHTML = '<div class="search-hint">没有匹配的标的</div>';
    return;
  }
  const known = new Set([...(DATA.portfolio||[]), ...(DATA.watchlist||[])].map(r => r.symbol));
  panel.innerHTML = rows.map(r => `
    <div class="search-row">
      <span class="sym">${r.symbol}</span>
      <span class="nm">${r.name || ''}</span>
      <span class="tp">${r.type || ''}</span>
      <button data-act="chart" data-sym="${r.symbol}">看K线</button>
      <button data-act="watch" data-sym="${r.symbol}" class="${known.has(r.symbol)?'':'primary'}">
        ${known.has(r.symbol) ? '已在自选' : '加自选'}</button>
    </div>`).join('');
  panel.querySelectorAll('button[data-act]').forEach(b => b.onclick = () => searchAction(b));
}

function searchAction(btn){
  const sym = btn.dataset.sym;
  if(btn.dataset.act === 'chart'){
    // show it without touching the saved watchlist
    klSelect(sym, true);
    document.getElementById('kline-wrap').scrollIntoView({block:'center', behavior:'smooth'});
    return;
  }
  btn.disabled = true;
  btn.textContent = '添加中…';
  fetch('/api/watch', {method:'POST', headers:{'Content-Type':'application/json'},
                       body: JSON.stringify({symbols:[sym]})})
    .then(r => r.json())
    .then(() => { btn.textContent = '已加自选'; btn.disabled = true;
                  // pull a fresh snapshot so the new row appears right away
                  return fetch('/api/snapshot').then(r => r.json()).then(applySnapshot); })
    .catch(() => { btn.textContent = '失败'; btn.disabled = false; });
}

/* ── live refresh (served mode) ────────────────────────────────────
   SSE pushes fresh snapshots and the page repaints without reloading. A static
   file has no server, so it shows "未连接" rather than pretending to be live. */
const LIVE = {state:'off', last:0, mode:'file'};
function paintLive(){
  const el = document.getElementById('live');
  if(!el) return;
  const age = LIVE.last ? Math.round((Date.now()-LIVE.last)/1000) : null;
  const txt = {
    connecting:'🔄 连接中…', on:'🔴 实时', off:'⚪ 未连接',
    error:'⚠ 连接中断', stale:'⚠ 数据 '+(age??'?')+'s 未更新'
  }[LIVE.state] || LIVE.state;
  el.className = 'pill ' + (LIVE.state==='on' ? 'live' : '');
  el.textContent = txt;
}
function applySnapshot(s){
  if(!s || s.err){ LIVE.state='stale'; paintLive(); return; }
  if(s.portfolio) DATA.portfolio = s.portfolio;
  if(s.watchlist) DATA.watchlist = s.watchlist;
  if(s.totals) DATA.totals = s.totals;
  if(s.quotes){
    DATA.all = s.quotes;
    (DATA.watchlist||[]).forEach(w => { if(s.quotes[w.symbol]) w.quote = s.quotes[w.symbol]; });
    (DATA.portfolio||[]).forEach(h => { if(s.quotes[h.symbol]) h.quote = s.quotes[h.symbol]; });
  }
  if(s.sessions) DATA.sessions = s.sessions;
  if(s.alerts) DATA.alerts = s.alerts;
  DATA.generated_at = s.generated_at || DATA.generated_at;
  DATA.data_as_of = s.data_as_of || DATA.data_as_of;
  LIVE.last = Date.now();
  LIVE.state = 'on';
  document.getElementById('stamp').textContent = '更新于 ' + (s.generated_at||'');
  const asOf = document.getElementById('asof');
  if(asOf && DATA.data_as_of) asOf.textContent = '数据 ' + fmtAsOf(DATA.data_as_of);
  paintLive(); cards();
  const active = document.querySelector('tr.row.active')?.dataset.sym;
  render();
  if(active) drawChart(active);
}
/* "20261127112421" → "11:24:21" — the vendor's own tick stamp, not our poll time */
function fmtAsOf(v){
  const s = String(v||'');
  if(/^\d{14}$/.test(s)) return s.slice(8,10)+':'+s.slice(10,12)+':'+s.slice(12,14);
  if(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(s)) return s.slice(11,19);
  if(/^\d{4}\/\d{2}\/\d{2} \d{2}:\d{2}/.test(s)) return s.slice(11,19);
  return s;
}
function startLive(){
  if(!window.EventSource){ LIVE.state='off'; paintLive(); return; }
  LIVE.mode='sse'; LIVE.state='connecting'; paintLive();
  let es;
  try { es = new EventSource('/api/live'); } catch(e){ LIVE.state='off'; paintLive(); return; }
  es.onmessage = ev => { try{ applySnapshot(JSON.parse(ev.data)); }catch(e){ LIVE.state='stale'; paintLive(); } };
  es.onerror = () => { LIVE.state='error'; paintLive(); };
}
/* ages out if the stream goes quiet without an explicit error */
setInterval(()=>{ if(LIVE.state==='on' && Date.now()-LIVE.last > 60000){ LIVE.state='stale'; paintLive(); } }, 5000);

document.getElementById('counts').textContent = '持仓 '+(DATA.portfolio||[]).length+' · 自选 '+(DATA.watchlist||[]).length;
(function paintsessions(){
  const box = document.getElementById('sessions');
  const s = DATA.sessions || {};
  const keys = Object.keys(s);
  if(!keys.length){ return; }
  box.innerHTML = keys.map(k=>{
    const v = s[k];
    return `<span class="pill ${v.open?'live':''}" title="${v.note||''}">${v.open?'🟢':'⚪'} ${v.label}</span>`;
  }).join('');
  const lm = DATA.last_monitor;
  if(lm) box.innerHTML += `<span class="pill">上次巡检 ${String(lm.at||'').slice(5,16).replace('T',' ')}</span>`;
  box.innerHTML += '<span class="pill" id="asof"></span><span id="live" class="pill">⚪ 未连接</span>';
})();
/* ── chart module: defined BEFORE render() so drawChart never hits a TDZ ── */
__CHART_JS__
klInit();

cards(); render();
paintLive();
(function autoSelectFirst(){
  // open the chart on the first holding (or watchlist item) so the page is useful
  // immediately, instead of showing an empty frame until the user clicks
  const first = (DATA.portfolio||[])[0]?.symbol || (DATA.watchlist||[])[0]?.symbol;
  if(!first) return;
  // a static snapshot only embeds one timeframe; open on it so the chart has data
  if(!DATA.live && DATA.kline){
    const entry = Object.keys(DATA.kline).find(k => k.startsWith(first + '|'));
    if(entry){
      const tf = entry.split('|')[1];
      KL.tf = tf;
      document.querySelectorAll('button.tf').forEach(b=>
        b.classList.toggle('active', b.dataset.tf === tf));
    }
  }
  klSelect(first);
})();
(function seedAsOf(){
  const el = document.getElementById('asof');
  const stamps = Object.values(DATA.all||{}).map(q=>q&&q.as_of).filter(Boolean).sort();
  if(el && stamps.length) el.textContent = '数据 ' + fmtAsOf(stamps[stamps.length-1]);
})();
if(DATA.live) startLive();
</script>
</body>
</html>
"""


def build_payload(eng) -> dict[str, Any]:
    """Collect everything the page needs from the engine (one quote pass)."""
    from .core import _r, _now_iso
    from . import market_hours

    state = eng.store.load()
    pv = eng.portfolio_view()
    wv = eng.watchlist_view()
    quotes = {}
    for row in [*pv["holdings"], *wv["watchlist"]]:
        q = row.get("quote") or {}
        if q:
            quotes[row["symbol"]] = q
    alerts = eng.alert_list()
    markets = sorted({q.get("market") for q in quotes.values() if q.get("market")})
    return {
        "generated_at": _now_iso(),
        "providers": [p.name for p in eng.providers()],
        "totals": pv.get("totals"),
        "portfolio": [{k: v for k, v in h.items()} for h in pv["holdings"]],
        "watchlist": wv["watchlist"],
        "alerts": alerts,
        "history": state.get("history") or {},
        "triggered": (state.get("triggered") or [])[-20:],
        "all": quotes,
        "watch_events": state.get("watch_events") or {},
        "sessions": {m: market_hours.market_state(m) for m in markets},
        "last_monitor": state.get("last_monitor"),
    }


def render_html(payload: dict[str, Any]) -> str:
    from . import chart

    blob = json.dumps(payload, ensure_ascii=False, default=str)
    # keep the payload safe inside <script>
    blob = blob.replace("</", "<\\/")
    html = TEMPLATE.replace("__DATA__", blob)
    html = html.replace("__KLINE__", chart.CHART_HTML)
    html = html.replace("__CHART_CSS__", chart.CHART_CSS)
    html = html.replace("__CHART_JS__", chart.CHART_JS)
    return html


def write_dashboard(eng, out: str | None = None, *, live: bool = False,
                    kline_symbols: int = 6, kline_tf: str = "day",
                    kline_timeframes: tuple[str, ...] = ("intraday", "5m", "day", "week")) -> str:
    """Write a self-contained snapshot.

    K-line data is embedded so a shared file still shows a real chart — a static page
    has no server to ask for candles later. *Every* timeframe the toolbar offers must
    be embedded, otherwise clicking 5分/周K flashes an empty chart that looks broken.
    """
    from .core import state_home

    payload = build_payload(eng)
    payload["live"] = live
    if not live and kline_symbols:
        from . import klines as klmod
        samples: dict[str, Any] = {}
        state = eng.store.load()
        syms = list(dict.fromkeys([*state["holdings"],
                                   *(w["symbol"] for w in state["watchlist"])]))[:kline_symbols]
        for sym in syms:
            for tf in kline_timeframes:
                try:
                    data = klmod.get(sym, timeframe=tf, limit=160)
                except Exception:  # noqa: BLE001
                    continue
                if data.get("bars"):
                    samples[f"{sym}|{tf}"] = data
        payload["kline"] = samples

    path = Path(out) if out else state_home() / "dashboard.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    html = render_html(payload)
    path.write_text(html, encoding="utf-8")
    return str(path)


def serve(eng, *, host: str = "127.0.0.1", port: int = 8770,
          interval: float = 3.0, open_browser: bool = True,
          quiet_closed: bool = True) -> int:
    """Serve the dashboard with a live SSE feed.

    One background thread re-fetches quotes from the upstream feed every
    ``interval`` seconds (3s, matching the vendor tick rate — the cache is bypassed
    entirely) and pushes each snapshot to every open page over SSE. Bound to
    loopback only: this exposes portfolio data.
    """
    import json as _json
    import threading
    import time as _time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from .live import Ticker

    ticker = Ticker(eng, interval=interval, quiet_closed=quiet_closed)
    latest: dict[str, Any] = {"snapshot": ticker.build(), "version": 0}
    cond = threading.Condition()
    kline_cache: dict[str, tuple[float, dict]] = {}
    KLINE_TTL = 15.0        # matches the intraday refresh granularity
    KL_CACHE_LIMIT = 320    # full window cached; per-request `limit` slices it

    def pump():
        idle = False
        while True:
            started = _time.time()
            # Outside trading hours the quote feed returns the same numbers; polling it
            # every 3s all weekend is pure load on a free endpoint. Build one snapshot
            # when going idle, then only refresh every 5 minutes.
            try:
                snap = ticker.build() if not idle else latest["snapshot"]
            except Exception as exc:  # noqa: BLE001
                snap = {"err": f"{type(exc).__name__}: {exc}", "stale": True}
            with cond:
                changed = snap is not latest["snapshot"]
                if changed:
                    latest["snapshot"] = snap
                    latest["version"] += 1
                    cond.notify_all()
            was_idle = idle
            idle = quiet_closed and not snap.get("market_open", True)
            if idle and not was_idle:
                wait = interval                      # one last graceful snapshot
            elif idle:
                wait = 300.0                         # markets shut: check back in 5 min
            else:
                wait = interval
            _time.sleep(max(0.2, wait - (_time.time() - started)))

    threading.Thread(target=pump, name="stock-monitor-pump", daemon=True).start()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_a):
            return

        def handle(self):
            # An SSE client closing the tab raises ConnectionResetError deep inside
            # socketserver; that is normal churn, not an error worth a traceback.
            try:
                super().handle()
            except (ConnectionResetError, BrokenPipeError):
                pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path in ("/", "/index.html", "/dashboard.html"):
                html = render_html({**build_payload(eng), "live": True})
                self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/snapshot":
                with cond:
                    snap = latest["snapshot"]
                self._send(200, _json.dumps(snap, ensure_ascii=False, default=str).encode(),
                           "application/json; charset=utf-8")
                return
            if path == "/api/live":
                self._sse()
                return
            if path == "/api/kline":
                self._kline()
                return
            if path == "/api/search":
                self._search()
                return
            self._send(404, b"not found", "text/plain")

        def do_POST(self):  # noqa: N802
            if self.path.split("?")[0] == "/api/watch":
                self._add_watch()
                return
            self._send(404, b"not found", "text/plain")

        def _search(self):
            from urllib.parse import parse_qs, urlparse
            from .providers import search_instruments

            qs = parse_qs(urlparse(self.path).query)
            query = (qs.get("q") or [""])[0].strip()
            limit = int((qs.get("limit") or ["8"])[0] or 8)
            if not query:
                self._send(200, b'{"results":[]}', "application/json; charset=utf-8")
                return
            try:
                results = search_instruments(query, limit)
            except Exception as exc:  # noqa: BLE001
                results = []
            body = _json.dumps({"results": results}, ensure_ascii=False, default=str).encode()
            self._send(200, body, "application/json; charset=utf-8")

        def _add_watch(self):
            """Add a symbol from the dashboard. Only the watchlist is mutable here —
            holdings need share counts and average cost, so those stay in the CLI/agent."""
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = _json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._send(400, b'{"ok":false,"error":"bad json"}', "application/json")
                return
            syms = payload.get("symbols") or ([payload["symbol"]] if payload.get("symbol") else [])
            syms = [str(s).strip() for s in syms if str(s).strip()][:20]
            if not syms:
                self._send(400, b'{"ok":false,"error":"no symbols"}', "application/json")
                return
            try:
                added = eng.watchlist_add(syms)
            except Exception as exc:  # noqa: BLE001
                self._send(500, _json.dumps({"ok": False, "error": str(exc)}).encode(),
                           "application/json")
                return
            # publish a new snapshot immediately: the periodic ticker might be up to
            # `interval` seconds away, and the user expects the row to appear at once.
            # Do it off-thread so the POST returns without waiting for a quote fetch.
            def _refresh():
                try:
                    snap = ticker.build()
                    with cond:
                        latest["snapshot"] = snap
                        latest["version"] += 1
                        cond.notify_all()
                except Exception:  # noqa: BLE001
                    pass
            threading.Thread(target=_refresh, daemon=True).start()
            body = _json.dumps({"ok": True, "added": added}, ensure_ascii=False).encode()
            self._send(200, body, "application/json; charset=utf-8")

        def _kline(self):
            from urllib.parse import parse_qs, urlparse
            from . import klines as klmod

            qs = parse_qs(urlparse(self.path).query)
            symbol = (qs.get("symbol") or [""])[0].strip()
            tf = (qs.get("tf") or ["intraday"])[0]
            limit = int((qs.get("limit") or ["200"])[0] or 200)
            if not symbol:
                self._send(400, b'{"error":"symbol required"}', "application/json")
                return
            # The dashboard re-reads the chart on every SSE tick; without this the
            # page would multiply our upstream rate by its refresh rate.
            # The cache holds the FULL response and `limit` is applied per request —
            # caching a sliced body made a later, larger request silently truncated.
            key = f"{symbol}|{tf}"
            now = _time.time()
            hit = kline_cache.get(key)
            if hit and now - hit[0] < KLINE_TTL:
                cached = hit[1]
            else:
                try:
                    cached = klmod.get(symbol, timeframe=tf, limit=KL_CACHE_LIMIT)
                except Exception as exc:  # noqa: BLE001
                    cached = {"symbol": symbol, "bars": [], "error": klmod._err(exc)}
                if cached.get("error"):
                    # never hold an error long — it usually clears on its own
                    kline_cache[key] = (now - KLINE_TTL + 15, cached)
                else:
                    kline_cache[key] = (now, cached)
            payload = dict(cached)
            bars = payload.get("bars") or []
            if limit and 0 < limit < len(bars):
                payload["bars"] = bars[-limit:]
            body = _json.dumps(payload, ensure_ascii=False, default=str).encode()
            self._send(200, body, "application/json; charset=utf-8")

        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            seen = -1
            try:
                while True:
                    with cond:
                        if latest["version"] == seen:
                            cond.wait(timeout=30)
                        if latest["version"] == seen:
                            self.wfile.write(b": keepalive\n\n")   # survives idle proxies
                            self.wfile.flush()
                            continue
                        snap = latest["snapshot"]
                        seen = latest["version"]
                    payload = _json.dumps(snap, ensure_ascii=False, default=str)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    url = f"http://{host}:{port}/"
    print(f"stock-monitor dashboard  {url}  (SSE live, {interval:g}s)", file=sys.stderr)
    print("Ctrl-C to stop", file=sys.stderr)
    if open_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        ThreadingHTTPServer((host, port), Handler).serve_forever()
    except KeyboardInterrupt:
        return 0
    return 0
