const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function element() {
  return {textContent: '', innerHTML: '', style: {}, className: '', classList: {toggle() {}}, appendChild() {}, setAttribute() {}, handlers: {}, native: {}, addEventListener(n,f) {this.native[n]=f}, on(n,f) {this.handlers[n]=f}, removeListener(n) {delete this.handlers[n]}, dataset: {}};
}
const nodes = new Map();
const node = id => {if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id);};
const plots = new Map();
const timers = [];
let base = JSON.parse(fs.readFileSync('public/data/fixed_models_2026.json', 'utf8'));
let live = JSON.parse(fs.readFileSync('public/data/fixed_models_intraday.json', 'utf8'));
const compare=JSON.parse(fs.readFileSync('public/data/experimento_defensivo_octubre_2026.json','utf8'));
base.data_revision = 'initial';
live.base_revision = 'initial';
const script = [...fs.readFileSync('public/index.html', 'utf8').matchAll(/<script>([\s\S]*?)<\/script>/g)]
  .map(m => m[1]).find(s => s.includes('const BASE_URL='));
vm.runInNewContext(script, {
  document: {getElementById: node, querySelector: node, querySelectorAll: () => [], createElement: element},
  Plotly: {react: (id, traces) => plots.set(id, traces)},
  setInterval: fn => timers.push(fn),
  fetch: async url => ({ok: true, json: async () => structuredClone(String(url).startsWith('data/fixed_models_intraday.json') ? live : String(url).startsWith('data/experimento_defensivo_octubre_2026.json') ? compare : base)}),
  console,
});

(async () => {
  for(let i=0; i<5; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(node('loadError').style.display, 'none');
  const chart=node('chartRet'), traces=plots.get('chartRet');
  assert.equal(traces.length,5);
  const i=traces[0].x.findIndex((date,i)=>traces.every(t=>t.y[i]!==null));
  assert(i>=0);
  const date=traces[0].x[i], dateLabel=date.split('-').reverse().join('/');
  const exp=compare.observaciones.find(o=>o.fecha===date);
  if(exp.anclaje_niveles){assert(Math.abs(traces[3].y[i]-(exp.vc_niveles_defensivo/exp.anclaje_niveles-1)*100)<1e-8);assert(Math.abs(traces[4].y[i]-(exp.vc_retornos_defensivo/exp.anclaje_retornos-1)*100)<1e-8);}
  chart.handlers.plotly_click({points:[{x:date,curveNumber:0}]});
  assert.equal(node('retTapValues').style.display,'block');
  assert.match(node('retTapValues').innerHTML,new RegExp(dateLabel));
  for(const trace of traces) assert(node('retTapValues').innerHTML.includes((trace.y[i]>=0?'+':'')+trace.y[i].toFixed(3)+'%'));
  chart._fullLayout={xaxis:{_offset:52,_length:300,p2l:()=>i+1},yaxis:{_offset:15,_length:300}};
  chart.getBoundingClientRect=()=>({left:10,top:20});
  chart.native.pointerdown({clientX:120,clientY:150});
  chart.native.pointerup({clientX:120,clientY:150});
  const nextDate=traces[0].x[i+1].split('-').reverse().join('/');
  node('retTouchLayer').native.click({clientX:120,clientY:150});
  assert(node('retPointPanel').innerHTML.includes(nextDate));
  node('retDateSelect').value=date;
  node('retDateSelect').onchange();
  assert(node('retPointPanel').innerHTML.includes(dateLabel));
  node('retTouchLayer').native.click({clientX:120,clientY:150});
  assert(node('retPointPanel').innerHTML.includes(nextDate));
  chart.native.pointerdown({clientX:120,clientY:150});
  chart.native.pointerup({clientX:120,clientY:210});
  assert(node('retPointPanel').innerHTML.includes(nextDate));
  chart.handlers.plotly_click({points:[{x:traces[0].x.at(-1),curveNumber:1}]});
  if(traces[2].y.at(-1)===null)assert(node('retTapValues').innerHTML.includes('Pendiente'));
  console.log('OK: retorno diario responde a clic/tap y muestra cinco series, sin convertir SBS pendiente en cero');
  const old = node('returnsVc').textContent;
  base.latest.latest_sbs_date = '2026-09-02';
  base.latest.latest_sbs_vc = 71.2; // Synthetic publication used only by this test.
  base.data_revision = 'new-sbs';
  await timers[0]();
  assert.equal(node('returnsVc').textContent, old);
  assert.match(node('loadError').textContent, /Publicación en transición/);
  live.base_revision = 'new-sbs';
  live.models.retornos.vc_intraday = 71.8;
  await timers[0]();
  assert.equal(node('loadError').style.display, 'none');
  assert.equal(node('sbsVc').textContent, '71.2000');
  assert.equal(node('sbsDate').textContent, 'SBS · 02/09/2026');
  assert.equal(node('returnsVc').textContent, '71.8000');
  assert.equal(plots.get('chartVC')[2].y.at(-1), 71.8);
  for(const trace of plots.get('chartVC')) assert.equal(new Set(trace.x).size, trace.x.length);
  console.log('OK: SBS, tarjetas y gráficos se renuevan juntos sin recargar ni mezclar versiones');
})().catch(error => {console.error(error); process.exitCode=1;});
