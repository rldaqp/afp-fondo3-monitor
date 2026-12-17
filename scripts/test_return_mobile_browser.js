const {chromium}=require('playwright');
const assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({headless:true});
 try{
  const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,deviceScaleFactor:2});
  const url=process.env.TEST_URL||'http://127.0.0.1:8765/';
  await page.goto(url,{waitUntil:'domcontentloaded',timeout:60000});
  await page.waitForFunction(()=>document.querySelector('#chartRet')?._fullLayout&&document.querySelector('#retPointPanel')?.textContent.includes('Fecha:'),{timeout:60000});
  for(const n of [7,15,30,90]){
   await page.locator('.controls[data-chart="ret"] button').filter({hasText:new RegExp('^'+n+' ruedas$')}).tap();
   await page.waitForFunction(n=>document.querySelector('#chartRet')?.data?.[0]?.x?.length===n,n);
   const info=await page.evaluate(()=>{
    const g=document.querySelector('#chartRet'),a=g._fullLayout.xaxis,b=g._fullLayout.yaxis;
    const i=Math.floor(g.data[0].x.length/2);
    return {i,date:g.data[0].x[i],x:a._offset+a.l2p(i),y:b._offset+b._length/2,values:g.data.slice(0,5).map(t=>t.y[i]),range:a.range.slice(),count:g.data[0].x.length};
   });
   await page.locator('#retTouchLayer').tap({position:{x:info.x,y:info.y}});
   const label=info.date.split('-').reverse().join('/');
   const text=await page.locator('#retPointPanel').innerText();
   assert(text.includes(label),text+' expected '+label);
   assert.equal(info.values.length,5);
   assert(text.includes('Niveles 20%')&&text.includes('Retornos 20%'));
   for(const v of info.values)if(v!==null)assert(text.includes((v>=0?'+':'')+v.toFixed(3)+'%'),text);
   assert.equal(await page.locator('#retTapValues').isVisible(),true);
   const after=await page.evaluate(()=>document.querySelector('#chartRet')._fullLayout.xaxis.range.slice());
   assert.deepEqual(after,info.range);
   console.log('MOBILE TAP PASS',n,label,text.replace(/\n/g,' | '));
  }
  const selector=page.locator('#retDateSelect');
  await selector.selectOption(await selector.locator('option').last().getAttribute('value'));
  const latest=await page.evaluate(()=>document.querySelector('#chartRet').data.slice(3,5).map(t=>t.y.at(-1)));
  assert(latest.every(Number.isFinite),'Última rueda sin modelos 20%');
  const first=await selector.locator('option').first().getAttribute('value');
  await selector.selectOption(first);
  assert((await page.locator('#retPointPanel').innerText()).includes(first.split('-').reverse().join('/')));
  await page.locator('#retPointPanel').screenshot({path:'return-mobile-panel.png'});
  console.log('MOBILE RETURN GRAPH PASS');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
