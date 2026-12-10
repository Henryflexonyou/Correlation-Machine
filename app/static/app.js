const $ = id => document.getElementById(id);
let datasets = [], latestRun = null, stagedUpload = null;
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = (n, digits=3) => n == null || !Number.isFinite(Number(n)) ? "—" : Number(n).toFixed(digits);
async function api(url, options={}) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `${response.status} ${response.statusText}`);
  return body;
}
function setStatus(text, error=false) { $("runStatus").textContent=text; $("runStatus").style.color=error?"#a03926":"#766b7b"; }
function optionsFor(id, selected) {
  $(id).innerHTML = datasets.map(d => `<option value="${escapeHtml(d.id)}" ${d.id===selected?"selected":""}>${escapeHtml(d.name)} — ${escapeHtml(d.frequency||"frequency unknown")}</option>`).join("");
}
function renderCoverage() {
  $("coverage").innerHTML = datasets.map(d => `<article class="coverage"><b>${escapeHtml(d.name)}</b> <span class="muted">(${escapeHtml(d.id)})</span><br>
    ${escapeHtml(d.earliest_observation||"—")} → ${escapeHtml(d.latest_observation||"—")} · ${d.row_count} rows · ${escapeHtml(d.units||"units unspecified")} · ${escapeHtml(d.geography||d.market_name||"geography unspecified")}<br>
    First known release: ${escapeHtml(d.first_usable_release||"unknown")} · ${d.missing_release_timestamps} missing release timestamps · gaps: ${d.gaps?.count??"—"}<br>
    <span class="muted">Source: ${escapeHtml(d.source||"unspecified")} · retrieved ${escapeHtml(d.retrieved_at||"unknown")} · SHA-256 ${escapeHtml((d.data_sha256||"").slice(0,16))}…</span></article>`).join("");
}
async function refreshDatasets(keep=true) {
  const oldSignal=$("signal").value, oldTarget=$("target").value;
  datasets=await api("/api/datasets");
  optionsFor("signal", keep?oldSignal:"synthetic_audience"); optionsFor("target", keep?oldTarget:"fixture_us_prices");
  if (!$("signal").value) $("signal").value="synthetic_audience";
  if (!$("target").value) $("target").value="fixture_us_prices";
  renderCoverage();
}
function renderMapping(columns, sample) {
  const guess = (tests, fallback=null) => columns.find(c => tests.some(t => String(c).toLowerCase().includes(t))) || fallback;
  const select = (name,title,options,chosen,optional=false) => `<label>${title}<select id="map-${name}">${optional?'<option value="">Not provided</option>':""}${options.map(c=>`<option value="${escapeHtml(c)}" ${c===chosen?"selected":""}>${escapeHtml(c)}</option>`).join("")}</select></label>`;
  const dateGuess=guess(["date","time","period"],columns[0]), valueGuess=guess(["value","audience","count","close","price"],columns[1]||columns[0]);
  const symbolColumn=guess(["symbol","ticker","asset"],"");
  const symbolValues=stagedUpload.distinct_values[symbolColumn]||[];
  $("mapping").innerHTML=`<div class="mapping-form"><b>Column mapping preview · ${stagedUpload.rows} rows</b><div class="table-wrap"><table><thead><tr>${columns.map(c=>`<th>${escapeHtml(c)}</th>`).join("")}</tr></thead><tbody>${sample.slice(0,5).map(row=>`<tr>${columns.map(c=>`<td>${escapeHtml(row[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
    <div class="grid two">${select("date","Observation date",columns,dateGuess)}${select("value","Numeric value",columns,valueGuess)}${select("release","Publication / release timestamp",columns,guess(["release","published","available"],""),true)}${select("symbol","Symbol column",columns,symbolColumn,true)}<label>Symbol to import<input id="map-symbol-value" value="${escapeHtml(symbolValues.length===1?symbolValues[0]:"")}" placeholder="${symbolValues.length>1?"Required when the file contains several symbols":"Optional"}"></label><label>Frequency<select id="map-frequency">${["daily","weekly","monthly","quarterly","annual","irregular"].map(v=>`<option value="${v}" ${v==="monthly"?"selected":""}>${v}</option>`).join("")}</select></label></div>
    <div class="grid two"><label>Series name<input id="map-name" value="${escapeHtml(stagedUpload.filename.replace(/\.[^.]+$/,""))}"></label><label>Units<input id="map-units" value="unspecified"></label>
    <label>Geography<input id="map-geography" value=""></label><label>Market timezone<input id="map-timezone" value="UTC"></label></div>
    <label>Description / meaning<input id="map-description" value=""></label><button id="commitUpload" class="primary">Save mapped series locally</button></div>`;
  $("commitUpload").onclick=commitUpload;
}
async function previewUpload() {
  try {
    const file=$("uploadFile").files[0]; if(!file) throw new Error("Choose a CSV or Parquet file first.");
    const form=new FormData(); form.append("file",file);
    stagedUpload=await api("/api/import/preview",{method:"POST",body:form});
    stagedUpload.filename=file.name;
    renderMapping(stagedUpload.columns,stagedUpload.sample);
  } catch(e) { setStatus(e.message,true); }
}
async function commitUpload() {
  try {
    const mapping={date_column:$("map-date").value,value_column:$("map-value").value,release_column:$("map-release").value||null,symbol_column:$("map-symbol").value||null,symbol_filter:$("map-symbol-value").value,
      frequency:$("map-frequency").value,name:$("map-name").value,units:$("map-units").value,geography:$("map-geography").value,
      market_timezone:$("map-timezone").value,description:$("map-description").value,source:`Local upload: ${stagedUpload.filename}`};
    const saved=await api("/api/import/commit",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({staging_id:stagedUpload.staging_id,mapping})});
    await refreshDatasets(); $("mapping").innerHTML=""; setStatus(`Imported ${saved.name} (${saved.row_count} usable rows).`);
  } catch(e) { setStatus(e.message,true); }
}
async function fetchMarket() {
  try {
    setStatus("Fetching public FRED history…");
    const saved=await api("/api/fetch/fred",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({market:$("market").value,series_id:$("symbol").value})});
    await refreshDatasets(); $("target").value=saved.id; setStatus(`Fetched ${saved.row_count} rows, ${saved.earliest_observation} to ${saved.latest_observation}.`);
  } catch(e) { setStatus(e.message,true); }
}
function settings() {
  return {signal_id:$("signal").value,target_id:$("target").value,strategy:$("strategy").value,
    signal_transform:$("signalTransform").value,target_transform:$("targetTransform").value,
    lag:Number($("lag").value),horizon:Number($("horizon").value),rolling_window:Number($("rollingWindow").value),
    threshold:Number($("threshold").value),threshold_mode:$("thresholdMode").value,moving_average_window:Number($("maWindow").value),
    fixed_quantity:Number($("quantity").value),initial_cash:Number($("cash").value),
    fee_bps:Number($("fees").value),slippage_bps:Number($("slippage").value),
    risk_free_rate:Number($("riskFree").value)/100,allow_short:$("shorting").checked,
    start_date:$("startDate").value||null,end_date:$("endDate").value||null,
    in_sample_end:$("inSampleEnd").value||null,out_sample_start:$("outSampleStart").value||null,walk_forward:$("walkForward").checked};
}
async function runExperiment() {
  try {
    $("run").disabled=true; $("export").disabled=true; setStatus("Analyzing released observations and simulating next-open fills…");
    const record=await api("/api/experiments/run",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({settings:settings()})});
    latestRun=record; renderResult(record); $("export").disabled=false;
    await refreshSavedExperiments(record.experiment_id);
    setStatus(`Saved reproducible experiment ${record.experiment_id}.`);
  } catch(e) { setStatus(e.message,true); }
  finally {$("run").disabled=false;}
}
function renderMetrics(metrics, benchmark) {
  const items=[["Ending equity",fmt(metrics.ending_equity,2)],["Annualized return",`${fmt(metrics.annualized_return*100,2)}%`],
    ["Annualized volatility",`${fmt(metrics.annualized_volatility*100,2)}%`],["Sharpe (252 sessions)",fmt(metrics.sharpe_ratio,3)],
    ["Maximum drawdown",`${fmt(metrics.maximum_drawdown*100,2)}%`],["Turnover / initial equity",fmt(metrics.turnover,3)],
    ["Trading costs",fmt(metrics.total_costs,4)],["Fill count",metrics.trade_count],["Benchmark ending equity",fmt(benchmark.ending_equity,2)]];
  $("summary").innerHTML=items.map(([a,b])=>`<div class="metric"><small>${a}</small><strong>${b}</strong></div>`).join("");
}
function draw(id, series, opts={}) {
  const canvas=$(id), ctx=canvas.getContext("2d"), w=canvas.width, h=canvas.height;
  ctx.clearRect(0,0,w,h); ctx.font="11px Segoe UI, sans-serif"; ctx.fillStyle="#766b7b"; ctx.strokeStyle="#e8dfd1";
  const pad={l:46,r:12,t:12,b:28}, x0=pad.l,x1=w-pad.r,y0=pad.t,y1=h-pad.b;
  for(let i=0;i<4;i++){const y=y0+(y1-y0)*i/3;ctx.beginPath();ctx.moveTo(x0,y);ctx.lineTo(x1,y);ctx.stroke();}
  const points=series.flatMap(s=>s.values||[]).filter(p=>Number.isFinite(Number(p.y)));
  if(!points.length){ctx.fillText("Not enough usable observations",x0+8,y0+22);return;}
  let xs=points.map(p=>Number(p.x)), ys=points.map(p=>Number(p.y)); let xmin=Math.min(...xs),xmax=Math.max(...xs),ymin=Math.min(...ys),ymax=Math.max(...ys);
  if(xmin===xmax)xmax=xmin+1;if(ymin===ymax){ymin-=1;ymax+=1;} const extra=(ymax-ymin)*.08;ymin-=extra;ymax+=extra;
  const X=x=>x0+(Number(x)-xmin)/(xmax-xmin)*(x1-x0),Y=y=>y1-(Number(y)-ymin)/(ymax-ymin)*(y1-y0);
  ctx.fillStyle="#766b7b";ctx.fillText(fmt(ymax,2),4,y0+4);ctx.fillText(fmt(ymin,2),4,y1);
  const firstLabel=opts.dates?new Date(xmin).toLocaleDateString():fmt(xmin,0),lastLabel=opts.dates?new Date(xmax).toLocaleDateString():fmt(xmax,0);
  ctx.fillText(firstLabel,x0,y1+14);ctx.fillText(lastLabel,Math.max(x0,x1-72),y1+14);ctx.fillText(opts.xLabel||"",x0,y1+27);
  series.forEach(s=>{ctx.strokeStyle=s.color||"#167454";ctx.fillStyle=s.color||"#167454";ctx.lineWidth=2;ctx.beginPath();let started=false;
    s.values.forEach(p=>{if(!Number.isFinite(Number(p.y)))return;const x=X(p.x),y=Y(p.y);if(s.scatter){ctx.beginPath();ctx.arc(x,y,3,0,Math.PI*2);ctx.fill();}else{if(!started){ctx.moveTo(x,y);started=true;}else ctx.lineTo(x,y);}});
    if(!s.scatter){ctx.stroke();}if(s.label){ctx.fillText(s.label,x1-120,y0+14*(series.indexOf(s)+1));}
  });
  if(opts.zero){ctx.strokeStyle="#9eaaa2";ctx.setLineDash([4,4]);ctx.beginPath();ctx.moveTo(x0,Y(0));ctx.lineTo(x1,Y(0));ctx.stroke();ctx.setLineDash([]);}
}
function drawNative(record) {
  const signal=record.series.signal,target=record.series.target;
  const val=(arr,key)=>arr.map(r=>({x:Date.parse(r.date),y:Number(r[key])})).filter(p=>Number.isFinite(p.x));
  const norm=a=>{const base=a[0]?.y||1;return a.map(p=>({x:p.x,y:p.y/base*100}));};
  const targetKey=target.length&&target[0].close!=null?"close":"value";
  draw("timeline",[{values:norm(val(signal,"value")),label:"Signal index",color:"#7355ee"},{values:norm(val(target,targetKey)),label:"Target index",color:"#ff7448"}],{dates:true,xLabel:"Observation date"});
}
function renderTables(record) {
  const pairs=record.relationship.pairs;
  $("pairCount").textContent=`· ${record.relationship.effective_n} unique releases`;
  $("pairs").innerHTML=`<thead><tr><th>Observation</th><th>Released at</th><th>Assumed?</th><th>Signal</th><th>Target</th><th>Market window</th></tr></thead><tbody>${pairs.map(p=>`<tr><td>${escapeHtml(p.observation_date)}</td><td>${escapeHtml(p.released_at)}</td><td>${p.availability_assumed?"YES":"No"}</td><td>${fmt(p.signal,4)}</td><td>${fmt(p.target,5)}</td><td>${escapeHtml(p.target_start)}–${escapeHtml(p.target_end)}</td></tr>`).join("")}</tbody>`;
  const trades=record.backtest.trades;
  $("trades").innerHTML=`<thead><tr><th>ID</th><th>Side</th><th>Fill</th><th>Qty</th><th>Price</th><th>Trigger observation / release</th></tr></thead><tbody>${trades.map((t,i)=>`<tr data-trade="${i}"><td>${escapeHtml(t.trade_id)}</td><td>${escapeHtml(t.side)}</td><td>${escapeHtml(t.fill_date)}</td><td>${fmt(t.quantity,3)}</td><td>${fmt(t.fill_price,4)}</td><td>${escapeHtml(t.signal_observation_date||"—")} / ${escapeHtml(t.signal_release_timestamp||"—")}</td></tr>`).join("")}</tbody>`;
  $("trades").querySelectorAll("tbody tr").forEach(row=>row.onclick=()=>{$("tradeDetail").textContent=JSON.stringify(trades[Number(row.dataset.trade)],null,2);});
  draw("scatter",[{values:pairs.map((p,i)=>({x:p.signal,y:p.target,index:i})),scatter:true,color:"#7355ee"}],{xLabel:"Transformed released signal"});
  draw("rolling",[{values:record.relationship.rolling.map(p=>({x:Date.parse(p.observation_date),y:p.correlation})),color:"#368c73"}],{zero:true,dates:true,xLabel:"Signal observation date"});
  draw("lagChart",[{values:record.relationship.lag_view.map(p=>({x:p.lag,y:p.pearson})),color:"#ff7448"}],{zero:true,xLabel:"Lag: market sessions relative to first eligible open"});
  const eq=record.backtest.equity_curve;
  draw("equity",[{values:eq.map(p=>({x:Date.parse(p.date),y:p.equity})),label:"Strategy",color:"#7355ee"},{values:eq.map(p=>({x:Date.parse(p.date),y:p.benchmark_equity})),label:"Benchmark",color:"#ff7448"}],{dates:true,xLabel:"Market session"});
}
function renderResult(record) {
  const result=record.result, rel=result.relationship, bt=result.backtest;
  $("results").classList.remove("hidden"); renderMetrics(bt.metrics,bt.benchmark_metrics); renderTables(result); drawNative(result);
  const c=rel.correlation,flags=rel.flags;
  const notices=[
    `Lag interpretation: ${rel.lag_description}`,
    `Effective sample: ${rel.effective_n} unique releases. Pearson ${fmt(c.pearson,4)}; Spearman ${fmt(c.spearman,4)}; approximate Newey–West/HAC SE ${fmt(c.hac_se,4)} (not a p-value).`,
    `Research cautions: small sample=${flags.small_sample}; overlapping forward returns=${flags.overlapping_forward_returns}; signal lag-1 persistence=${fmt(flags.signal_persistence_lag1,3)}; searching multiple lags is exploratory. Negative lags in the lead/lag view can use information before publication and are not executable evidence.`,
    `Coverage limits: signal ${result.signal.earliest_observation}–${result.signal.latest_observation}; target ${result.target.earliest_observation}–${result.target.latest_observation}. Usable overlap: ${rel.pairs[0]?.target_start||"—"} to ${rel.pairs[rel.pairs.length-1]?.target_end||"—"} across ${rel.effective_n} unique releases. Backtest starts ${bt.backtest_start_date} because of ${bt.backtest_start_reason}.`,
    `Availability: ${bt.trades.some(t=>t.availability_assumed)?"At least one trade uses assumed signal availability.":"Trades use supplied release timestamps."} Target data: ${escapeHtml(result.target.instrument_label||result.target.name)}.`
  ];
  notices.push(`Target-source availability: ${result.target.availability||"No separate provider release timestamp supplied."}`);
  $("warnings").innerHTML=notices.map(x=>`<div>• ${escapeHtml(x)}</div>`).join("");
  const periods=bt.period_metrics||{};
  $("periodSummary").innerHTML=Object.entries(periods).filter(([,v])=>v).map(([name,value])=>`<div class="metric"><small>${escapeHtml(name.replaceAll("_"," "))} ending equity / return</small><strong>${fmt(value.ending_equity,2)} · ${fmt(value.annualized_return*100,2)}%</strong></div>`).join("");
  if(bt.fitted_threshold!=null)$("periodSummary").innerHTML+=`<div class="metric"><small>Fitted threshold · ${escapeHtml(bt.threshold_mode)}</small><strong>${fmt(bt.fitted_threshold,4)}</strong></div>`;
  $("runInfo").textContent=`${record.experiment_id} · ${bt.strategy} · ${record.manifest.created_at}`;
  $("manifest").textContent=JSON.stringify({manifest:record.manifest,assumptions:bt.assumptions},null,2);
}
function downloadManifest() {
  if(!latestRun)return;
  const file=new Blob([JSON.stringify({manifest:latestRun.manifest,settings:latestRun.settings,result:latestRun.result},null,2)],{type:"application/json"});
  const a=document.createElement("a");a.href=URL.createObjectURL(file);a.download=`${latestRun.experiment_id}-reproducibility.json`;a.click();URL.revokeObjectURL(a.href);
}
async function refreshSavedExperiments(selected="") {
  const runs=await api("/api/experiments");
  $("savedExperiment").innerHTML=runs.length?runs.map(r=>`<option value="${escapeHtml(r.experiment_id)}" ${r.experiment_id===selected?"selected":""}>${escapeHtml(r.experiment_id)} · ${escapeHtml(r.strategy||"strategy")}</option>`).join(""):'<option value="">No saved runs yet</option>';
}
async function loadSavedExperiment() {
  try {
    const id=$("savedExperiment").value;if(!id)throw new Error("Choose a saved run to load.");
    const record=await api(`/api/experiments/${encodeURIComponent(id)}`),s=record.settings;
    $("signal").value=s.signal_id;$("target").value=s.target_id;$("strategy").value=s.strategy;
    $("signalTransform").value=s.signal_transform;$("targetTransform").value=s.target_transform;
    $("lag").value=s.lag;$("horizon").value=s.horizon;$("rollingWindow").value=s.rolling_window;
    $("threshold").value=s.threshold;$("thresholdMode").value=s.threshold_mode||"manual";
    $("maWindow").value=s.moving_average_window;$("quantity").value=s.fixed_quantity;$("cash").value=s.initial_cash;
    $("fees").value=s.fee_bps;$("slippage").value=s.slippage_bps;$("riskFree").value=Number(s.risk_free_rate||0)*100;
    $("shorting").checked=Boolean(s.allow_short);$("startDate").value=s.start_date||"";
    $("endDate").value=s.end_date||"";$("inSampleEnd").value=s.in_sample_end||"";
    $("outSampleStart").value=s.out_sample_start||"";$("walkForward").checked=Boolean(s.walk_forward);
    latestRun=record;renderResult(record);$("export").disabled=false;setStatus(`Loaded saved experiment ${id}.`);
  } catch(e) {setStatus(e.message,true);}
}
async function init() {
  try {
    $("health").innerHTML=`<span class="status-dot"></span> ${escapeHtml((await api("/api/health")).status.toUpperCase())} · LOCAL`;
    const markets=await api("/api/markets");
    $("market").innerHTML=Object.entries(markets).map(([k,v])=>`<option value="${k}">${escapeHtml(v.name)} (${k})</option>`).join("");
    await refreshDatasets(false);
    await refreshSavedExperiments();
    $("signal").onchange=renderCoverage; $("target").onchange=renderCoverage;
  } catch(e) { $("health").innerHTML='<span class="status-dot status-off"></span> API OFFLINE'; setStatus(e.message,true); }
}
$("previewUpload").onclick=previewUpload; $("fetchMarket").onclick=fetchMarket; $("run").onclick=runExperiment; $("export").onclick=downloadManifest; $("loadSaved").onclick=loadSavedExperiment;
init();
