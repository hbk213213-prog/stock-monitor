"""K-line chart markup + renderer injected into the dashboard page.

Kept out of dashboard.py's big template because the chart logic (candles,
crosshair, zoom, pan, beginner/expert modes) is the part most likely to be
iterated on, and a 400-line JS blob inside a Python string is unmaintainable.
"""
from __future__ import annotations

CHART_HTML = r"""
<div class="section-title" id="focus-title">K线 · 选择上方标的</div>

<div class="kline-bar">
  <div class="tf-group" id="tf-group">
    <button data-tf="intraday" class="tf active">分时</button>
    <button data-tf="5m" class="tf">5分</button>
    <button data-tf="15m" class="tf">15分</button>
    <button data-tf="30m" class="tf">30分</button>
    <button data-tf="60m" class="tf">60分</button>
    <button data-tf="day" class="tf">日K</button>
    <button data-tf="week" class="tf">周K</button>
    <button data-tf="month" class="tf">月K</button>
  </div>
  <div class="kline-tools">
    <button id="mode-toggle" class="tool" title="切换专业模式，显示MA与成交量">专业</button>
    <button id="zoom-in" class="tool" title="放大">＋</button>
    <button id="zoom-out" class="tool" title="缩小">－</button>
    <button id="zoom-reset" class="tool" title="重置视图">⟲</button>
  </div>
</div>

<div class="kline-wrap" id="kline-wrap">
  <svg id="chart" preserveAspectRatio="none"></svg>
  <div class="kline-tip" id="kline-tip"></div>
</div>

<div class="kline-readout" id="kline-readout"></div>
<div class="kline-help" id="kline-help">
  <b>怎么读：</b>红色涨、绿色跌。每根柱子是一个时段的<b>开</b>盘价、<b>收</b>盘价、<b>高</b>低点。
  鼠标移上去看明细，滚轮缩放，拖动平移。
</div>
"""

CHART_JS = r"""
/* ── K-line chart ─────────────────────────────────────────────────────
   Beginner mode: candles + a one-line plain-language readout.
   Expert mode (专业): + MA5/10/20/60 + volume subchart + crosshair detail.
   All data comes from /api/kline (real OHLC), never from local sampling. */
const KL = {
  sym: null, tf: 'intraday', data: null, expert: false,
  offset: 0,                 // bars scrolled back from the newest
  visible: 60,               // bars on screen
  loading: false, err: null, crossIdx: null,
  userPicked: false,         // once the user picks a symbol, live updates must not steal it
};

function klInit(){
  const group = document.getElementById('tf-group');
  if(!group) return;
  group.querySelectorAll('button.tf').forEach(b=>{
    b.onclick = () => {
      if(!KL.sym) return;
      group.querySelectorAll('button.tf').forEach(x=>x.classList.remove('active'));
      b.classList.add('active');
      KL.tf = b.dataset.tf; KL.offset = 0;
      loadKline();
    };
  });
  document.getElementById('mode-toggle').onclick = () => {
    KL.expert = !KL.expert;
    document.getElementById('mode-toggle').classList.toggle('on', KL.expert);
    document.getElementById('mode-toggle').textContent = KL.expert ? '简洁' : '专业';
    drawKline();
  };
  document.getElementById('zoom-in').onclick  = () => { KL.visible = Math.max(20, Math.round(KL.visible*0.7)); drawKline(); };
  document.getElementById('zoom-out').onclick = () => { KL.visible = Math.min(300, Math.round(KL.visible*1.4)); drawKline(); };
  document.getElementById('zoom-reset').onclick = () => { KL.offset = 0; KL.visible = 60; drawKline(); };

  const wrap = document.getElementById('kline-wrap');
  wrap.addEventListener('wheel', ev => {
    if(!KL.data) return;
    ev.preventDefault();
    KL.visible = ev.deltaY < 0
      ? Math.max(20, Math.round(KL.visible*0.85))
      : Math.min(300, Math.round(KL.visible*1.18));
    drawKline();
  }, {passive:false});

  let dragX = null, dragOff = 0;
  wrap.addEventListener('mousedown', ev => { dragX = ev.clientX; dragOff = KL.offset; });
  window.addEventListener('mouseup', () => { dragX = null; });
  wrap.addEventListener('mousemove', ev => {
    if(dragX !== null && KL.data){
      const step = Math.max(4, wrap.clientWidth / KL.visible);
      const moved = Math.round((ev.clientX - dragX) / step);
      KL.offset = Math.max(0, dragOff + moved);
      drawKline();
      return;
    }
    klCrosshair(ev);
  });
  wrap.addEventListener('mouseleave', () => {
    document.getElementById('kline-tip').style.display = 'none';
    const line = document.getElementById('xhair');
    if(line) line.remove();
  });
}

function loadKline(){
  if(!KL.sym) return;
  // Static snapshot (file://) has no server: show the sample the page shipped with,
  // or a clear hint — never an indefinite "loading" that looks like a hang.
  if(!DATA.live && location.protocol === 'file:'){
    const key = KL.sym + '|' + KL.tf;
    const pre = (DATA.kline && DATA.kline[key]) || null;
    if(pre){ KL.data = pre; KL.err = pre.error || null; KL.loading = false; drawKline(); return; }
    // the snapshot may embed only some timeframes — name that, don't render blank
    const have = Object.keys(DATA.kline || {}).filter(k => k.startsWith(KL.sym + '|'))
      .map(k => k.split('|')[1]);
    const hint = have.length
      ? `静态快照只含 ${have.join(' / ')}，其他周期请用 serve 查看`
      : '静态快照不含该标的K线，用 serve 查看图表';
    KL.data = {symbol: KL.sym, bars: [], error: hint};
    KL.err = hint; KL.loading = false; drawKline();
    return;
  }
  KL.loading = true;
  document.getElementById('focus-title').textContent =
    'K线 · ' + KL.sym + ' · 加载中…';
  fetch('/api/kline?symbol=' + encodeURIComponent(KL.sym) + '&tf=' + encodeURIComponent(KL.tf))
    .then(r => r.json())
    .then(d => {
      // a slower earlier request must not overwrite a newer selection
      if(d.symbol && d.symbol !== KL.sym) return;
      KL.data = d; KL.err = d.error || null; KL.loading = false;
      // Some markets have no intraday feed (US tickers). Fall back to a timeframe that
      // does have data instead of leaving the user staring at a blank panel.
      if((d.error||'').indexOf('分时') >= 0 && (KL.tf === 'intraday' || /^\d+m$/.test(KL.tf||''))){
        KL.fallbackNote = d.error;
        KL.tf = 'day';
        document.querySelectorAll('button.tf').forEach(b=>
          b.classList.toggle('active', b.dataset.tf === 'day'));
        loadKline();
        return;
      }
      drawKline();
    })
    .catch(e => { KL.err = String(e); KL.loading = false; drawKline(); });
}

function klSelect(sym, fromUser){
  if(!sym) return;
  if(fromUser) KL.userPicked = true;
  const changed = sym !== KL.sym;
  KL.sym = sym;
  if(changed){
    KL.offset = 0;
    KL.crossIdx = null;   // a stale index would point at a bar this symbol does not have
    document.getElementById('kline-tip').style.display = 'none';
    // mark which row the chart belongs to (render() re-applies this on live updates)
    document.querySelectorAll('tr.row').forEach(tr=>
      tr.classList.toggle('active', tr.dataset.sym === sym));
  }
  loadKline();
}

const fmtP = v => (v===null||v===undefined||isNaN(v)) ? '—'
  : (Math.abs(v) >= 1000 ? Number(v).toFixed(0) : Number(v).toFixed(Math.abs(v)<10?3:2));

function drawKline(){
  const svg = document.getElementById('chart');
  const wrap = document.getElementById('kline-wrap');
  if(!svg || !wrap) return;
  const W = Math.max(320, wrap.clientWidth || 800);
  // Height must scale with width, otherwise a wide window squashes the candles into
  // a thin strip. Beginner view stays shorter (a line needs less room than candles).
  const H = KL.expert ? Math.max(340, Math.min(520, W * 0.34))
                      : Math.max(260, Math.min(400, W * 0.26));
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.setAttribute('width', W);
  svg.setAttribute('height', H);

  const d = KL.data;
  const title = document.getElementById('focus-title');
  if(!d){ svg.innerHTML = ''; return; }
  if(KL.err || !(d.bars||[]).length){
    title.textContent = 'K线 · ' + KL.sym;
    const msg = KL.err || '无数据';
    // a market with no intraday feed should point at a timeframe that works;
    // both lines live in ONE <text> because tspan must be a child of it
    const extra = /分时/.test(msg)
      ? `<tspan x="${W/2}" dy="18">点上方「5分」或「日K」即可</tspan>` : '';
    svg.innerHTML = `<text x="${W/2}" y="${H/2 - (extra?8:0)}" text-anchor="middle"
        fill="var(--muted)">${msg}${extra}</text>`;
    document.getElementById('kline-readout').textContent = '';
    return;
  }

  const bars = d.bars;
  const end = Math.max(0, bars.length - KL.offset);
  const start = Math.max(0, end - KL.visible);
  const view = bars.slice(start, end);
  if(!view.length) return;

  const isIntraday = d.period && /^\d+m$/.test(d.period);
  const padL = 8, padR = KL.expert ? 58 : 8, padT = 10;
  const volH = KL.expert ? 60 : 0;
  const padB = 22 + volH + (KL.expert ? 6 : 0);
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  let lo = Math.min(...view.map(b=>b.low));
  let hi = Math.max(...view.map(b=>b.high));
  if(d.prev_close) { lo = Math.min(lo, d.prev_close); hi = Math.max(hi, d.prev_close); }
  const span = (hi - lo) || (hi * 0.01) || 1;
  lo -= span * 0.08; hi += span * 0.08;
  const X = i => padL + (i + 0.5) * (plotW / view.length);
  const Y = v => padT + (1 - (v - lo) / (hi - lo)) * plotH;
  const bw = Math.max(1, Math.min(14, plotW / view.length * 0.68));

  let out = '';

  // horizontal grid + price labels
  for(let g=0; g<=4; g++){
    const v = lo + (hi - lo) * g / 4, y = Y(v);
    out += `<line x1="${padL}" x2="${W-padR}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}"
             stroke="var(--border)" stroke-width=".6"/>`;
    out += `<text x="${W-padR+6}" y="${(y+3).toFixed(1)}" fill="var(--muted)">${fmtP(v)}</text>`;
  }

  // previous close reference (intraday) — the line beginners need to judge up/down
  if(d.prev_close){
    const y = Y(d.prev_close);
    out += `<line x1="${padL}" x2="${W-padR}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}"
             stroke="var(--muted)" stroke-dasharray="4 3" stroke-width=".8"/>`;
  }

  if(isIntraday && !KL.expert){
    // 分时 line for beginners: a candle per minute is noise, a line is readable
    const pts = view.map((b,i)=>`${X(i).toFixed(1)},${Y(b.close).toFixed(1)}`).join(' ');
    const col = d.prev_close ? (view[view.length-1].close >= d.prev_close ? 'var(--up)' : 'var(--down)')
                             : 'var(--accent)';
    out += `<polygon fill="${col}" fill-opacity=".10"
             points="${padL},${(padT+plotH).toFixed(1)} ${pts} ${(padL+plotW).toFixed(1)},${(padT+plotH).toFixed(1)}"/>`;
    out += `<polyline fill="none" stroke="${col}" stroke-width="1.8" points="${pts}"/>`;
  } else {
    // candles: red = up, green = down (CN convention, matches the tables)
    view.forEach((b,i) => {
      const up = b.close >= b.open;
      const c = up ? 'var(--up)' : 'var(--down)';
      const x = X(i);
      const yo = Y(b.open), yc = Y(b.close);
      const top = Math.min(yo, yc), hgt = Math.max(1, Math.abs(yc - yo));
      out += `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}"
               y1="${Y(b.high).toFixed(1)}" y2="${Y(b.low).toFixed(1)}" stroke="${c}" stroke-width="1"/>`;
      out += `<rect x="${(x-bw/2).toFixed(1)}" y="${top.toFixed(1)}" width="${bw.toFixed(1)}"
               height="${hgt.toFixed(1)}" fill="${c}"/>`;
    });
  }

  // moving averages (expert)
  if(KL.expert && d.ma){
    const colors = {ma5:'#f6c445', ma10:'#3fb6e0', ma20:'#c06bd6', ma60:'#8a8f98'};
    Object.keys(colors).forEach(k => {
      const series = d.ma[k]; if(!series) return;
      const pts = [];
      for(let i=start;i<end;i++){
        const v = series[i];
        if(v!==null && v!==undefined && v>=lo && v<=hi){
          pts.push(`${X(i-start).toFixed(1)},${Y(v).toFixed(1)}`);
        }
      }
      if(pts.length>1)
        out += `<polyline fill="none" stroke="${colors[k]}" stroke-width="1.2"
                 stroke-opacity=".9" points="${pts.join(' ')}"/>`;
    });
  }

  // volume subchart (expert) — a move without volume is a different story
  if(KL.expert && volH){
    const vTop = padT + plotH + 10, vmax = Math.max(...view.map(b=>b.volume||0)) || 1;
    out += `<line x1="${padL}" x2="${W-padR}" y1="${vTop}" y2="${vTop}"
             stroke="var(--border)" stroke-width=".6"/>`;
    view.forEach((b,i) => {
      const up = b.close >= b.open;
      const h = (b.volume||0) / vmax * (volH-6);
      out += `<rect x="${(X(i)-bw/2).toFixed(1)}" y="${(vTop+volH-6-h).toFixed(1)}"
               width="${bw.toFixed(1)}" height="${Math.max(0.5,h).toFixed(1)}"
               fill="${up?'var(--up)':'var(--down)'}" fill-opacity=".55"/>`;
    });
    out += `<text x="${W-padR+6}" y="${vTop+10}" fill="var(--muted)">量</text>`;
  }

  // time axis: a few readable labels, never every bar. The slice must match the
  // timeframe — "06-04" on an intraday chart or "11:30" on a monthly one is useless.
  const ticks = Math.min(6, view.length);
  const labelOf = t => {
    const s = String(t);
    if(KL.tf === 'intraday' || /^\d+m$/.test(KL.tf || '')) return s.slice(11, 16);   // 09:30
    if(KL.tf === 'month') return s.slice(0, 7);                                      // 2026-11
    return s.slice(5, 10);                                                           // 06-04
  };
  for(let t=0;t<ticks;t++){
    const i = Math.round(t * (view.length-1) / Math.max(1,ticks-1));
    const label = labelOf(view[i].t);
    const anchor = t===0 ? 'start' : (t===ticks-1 ? 'end' : 'middle');
    out += `<text x="${X(i).toFixed(1)}" y="${H-6}" text-anchor="${anchor}" fill="var(--muted)">${label}</text>`;
  }

  out += `<line id="xhair" x1="0" x2="0" y1="${padT}" y2="${padT+plotH+volH}"
           stroke="var(--muted)" stroke-dasharray="3 3" stroke-width=".7" opacity="0"/>`;
  svg.innerHTML = out;

  // keep the crosshair where the pointer left it instead of snapping to 0 on redraw
  if(KL.crossIdx !== null && KL.crossIdx !== undefined && KL.crossIdx < view.length){
    const line = document.getElementById('xhair');
    if(line){
      const cx = padL + (KL.crossIdx + 0.5) * (plotW / view.length);
      line.setAttribute('x1', cx); line.setAttribute('x2', cx);
      line.setAttribute('opacity', '.9');
    }
  }

  const s = d.summary || {};
  title.textContent = 'K线 · ' + KL.sym + ' · ' + ({
    intraday:'分时', '5m':'5分钟', '15m':'15分钟', '30m':'30分钟', '60m':'60分钟',
    day:'日K', week:'周K', month:'月K'}[KL.tf] || KL.tf);
  const note = KL.fallbackNote
    ? `<div class="flat" style="margin-top:4px">${KL.fallbackNote}</div>` : '';
  KL.fallbackNote = null;
  document.getElementById('kline-readout').innerHTML = klReadout(d, s, view) + note;
}

function klReadout(d, s, view){
  const last = view[view.length-1];
  const intraday = !d.period || /^\d+m$/.test(d.period);
  // Intraday compares against yesterday's close; daily+ compares the last candle's
  // own open. Using prev_close for daily bars labelled a +10% window as "下跌".
  const base = intraday ? d.prev_close : last.open;
  const pct = intraday ? s.change_pct
    : (last.open ? (last.close - last.open) / last.open * 100 : null);
  const up = base ? last.close >= base : last.close >= last.open;
  const cls = up ? 'up' : 'down';
  const arrow = up ? '↑' : '↓';
  const scope = intraday ? '较昨收' : '本' + ({day:'日', week:'周', month:'月'}[d.period] || '根');
  let html = `<span class="${cls}">${arrow} ${scope}${pct!==null&&pct!==undefined?' '+(pct>0?'+':'')+Number(pct).toFixed(2)+'%':''}</span>`;
  html += ` <span class="flat">现价 ${fmtP(last.close)}</span>`;
  if(d.note) html += ` <span class="flat" style="color:var(--accent)">· ${d.note}</span>`;
  if(!KL.expert){
    // Name the window: on a 10-year monthly chart "区间最低 6.93" next to a 1455 price
    // is the 2016 forward-adjusted value, not anything comparable. Say which range.
    const span = (d.bars && d.bars.length) ? `${d.bars[0].t.slice(0,7)}起` : '区间';
    html += ` <span class="flat">· ${span}最高 ${fmtP(s.high)}，最低 ${fmtP(s.low)}</span>`;
  } else {
    html += ` <span class="flat">· 开 ${fmtP(last.open)} 高 ${fmtP(last.high)} 低 ${fmtP(last.low)} 收 ${fmtP(last.close)}</span>`;
    const ma = d.ma || {};
    const mas = Object.keys(ma).filter(k=>ma[k] && ma[k][ma[k].length-1]!==null)
      .map(k=>`<span class="ma-badge ma-${k}">${k.toUpperCase()} ${fmtP(ma[k][ma[k].length-1])}</span>`).join('');
    if(mas) html += ` <span class="flat">· ${mas}</span>`;
  }
  return html;
}

function klCrosshair(ev){
  const wrap = document.getElementById('kline-wrap');
  const svg = document.getElementById('chart');
  const d = KL.data;
  if(!d || !(d.bars||[]).length) return;
  const rect = svg.getBoundingClientRect();
  const W = rect.width;
  const padL = 8, padR = KL.expert ? 58 : 8;
  const plotW = W - padL - padR;
  const end = Math.max(0, d.bars.length - KL.offset);
  const start = Math.max(0, end - KL.visible);
  const view = d.bars.slice(start, end);
  const x = ev.clientX - rect.left;
  const idx = Math.floor((x - padL) / (plotW / view.length));
  if(idx < 0 || idx >= view.length) return;
  const b = view[idx];
  const line = document.getElementById('xhair');
  if(line){
    const cx = padL + (idx + 0.5) * (plotW / view.length);
    line.setAttribute('x1', cx); line.setAttribute('x2', cx);
    line.setAttribute('opacity', '.9');
    KL.crossIdx = idx;
  }
  const tip = document.getElementById('kline-tip');
  const chg = b.close - b.open;
  const chgP = b.open ? (chg / b.open * 100) : 0;
  const cls = chg >= 0 ? 'up' : 'down';
  tip.innerHTML = `<div class="tip-t">${b.t}</div>
    <div class="tip-g"><span>开</span><b>${fmtP(b.open)}</b><span>高</span><b class="up">${fmtP(b.high)}</b></div>
    <div class="tip-g"><span>低</span><b class="down">${fmtP(b.low)}</b><span>收</span><b class="${cls}">${fmtP(b.close)}</b></div>
    <div class="tip-g"><span>涨跌</span><b class="${cls}">${chgP>0?'+':''}${chgP.toFixed(2)}%</b></div>
    ${KL.expert && b.volume ? `<div class="tip-g"><span>成交量</span><b>${fmtVol(b.volume)}</b></div>` : ''}`;
  tip.style.display = 'block';
  const tw = tip.offsetWidth || 150;
  tip.style.left = Math.min(Math.max(x - tw/2, 4), W - tw - 4) + 'px';
  tip.style.top = (ev.clientY - rect.top + 12) + 'px';
}

function fmtVol(v){
  if(v >= 1e8) return (v/1e8).toFixed(2) + '亿';
  if(v >= 1e4) return (v/1e4).toFixed(2) + '万';
  return Number(v).toFixed(0);
}
"""

CHART_CSS = r"""
.kline-bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0}
.tf-group{display:flex;gap:2px;flex-wrap:wrap}
.tf,.tool{background:var(--card);border:1px solid var(--line);color:var(--muted);
  border-radius:6px;padding:3px 9px;font-size:12px;cursor:pointer;line-height:1.4}
.tf:hover,.tool:hover{color:var(--fg);border-color:var(--accent)}
.tf.active{background:var(--accent);border-color:var(--accent);color:#fff}
.tool.on{background:var(--accent);border-color:var(--accent);color:#fff}
.kline-tools{margin-left:auto;display:flex;gap:4px}
.kline-wrap{position:relative;background:var(--card);border:1px solid var(--line);
  border-radius:10px;overflow:hidden;cursor:crosshair}
#chart{display:block;width:100%}
.kline-tip{display:none;position:absolute;background:var(--bg);border:1px solid var(--line);
  border-radius:8px;padding:7px 9px;font-size:11.5px;pointer-events:none;z-index:5;
  box-shadow:0 6px 20px rgba(0,0,0,.35);min-width:130px}
.tip-t{color:var(--muted);margin-bottom:4px;font-size:11px}
.tip-g{display:flex;justify-content:space-between;gap:10px;line-height:1.6}
.tip-g span{color:var(--muted)}
.kline-readout{margin-top:8px;font-size:13px;font-variant-numeric:tabular-nums}
.kline-readout .ma-badge{display:inline-block;padding:0 5px;border-radius:4px;
  font-size:11px;margin-right:4px;border:1px solid var(--line)}
.ma-ma5{color:#f6c445}.ma-ma10{color:#3fb6e0}.ma-ma20{color:#c06bd6}.ma-ma60{color:#8a8f98}
.kline-help{color:var(--muted);font-size:11.5px;margin-top:8px;line-height:1.7}
.search-panel{margin:6px 0 4px;display:flex;flex-direction:column;gap:2px}
.search-row{display:flex;align-items:center;gap:10px;padding:6px 10px;border:1px solid var(--line);
  border-radius:8px;background:var(--card);font-size:13px}
.search-row:hover{border-color:var(--accent)}
.search-row .sym{font-weight:600;min-width:110px}
.search-row .nm{flex:1;color:var(--fg)}
.search-row .tp{color:var(--muted);font-size:11px}
.search-row button{background:transparent;border:1px solid var(--line);color:var(--muted);
  border-radius:6px;padding:2px 8px;font-size:11.5px;cursor:pointer}
.search-row button:hover{color:var(--fg);border-color:var(--accent)}
.search-row button.primary{color:var(--accent);border-color:var(--accent)}
.search-hint{color:var(--muted);font-size:12px;padding:6px 4px}
"""
