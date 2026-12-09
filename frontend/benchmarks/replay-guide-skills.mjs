// Isolated replay of actual shopping results. No model, warehouse, or live API calls.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { execFileSync } from 'node:child_process'
import { createServer } from 'vite'
import { chromium } from 'playwright'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repo = path.dirname(root)
const source = path.resolve(process.argv[2])
const out = path.resolve(process.argv[3] ?? path.join(path.dirname(source), 'browser-' + path.basename(source)))
assert(!out.startsWith(source + path.sep) && out !== source)
fs.mkdirSync(out, {recursive:true})
const project = `
import json, sys
from pathlib import Path
from agent.app.search_agent_v2.turn_trace import turn_detail
base = Path(sys.argv[1])
rows = []
for i in range(3):
    d = base / str(i)
    raw = json.loads((d / "result.json").read_bytes())
    trace = turn_detail(d, {}, None, include_model_io=True)
    rows.append(dict(trace=trace, history=raw["state"]["history"][-2:],
                      result={k:raw[k] for k in ("products","decision","seconds","phone_sources","answer_mode") if k in raw}))
print(json.dumps(rows, ensure_ascii=False))
`
const rows = JSON.parse(execFileSync(path.join(repo,'.venv','Scripts','python.exe'), ['-X','utf8','-c',project,source],
  {cwd:repo,encoding:'utf8',maxBuffer:8*1024*1024}))
const entry = `
import React from 'react'
import {createRoot} from 'react-dom/client'
import '/src/index.css'
import '/src/App.css'
import '/src/Shop.css'
import '/src/ChatShell.css'
import '/src/SearchAgentV2.css'
import {AgentInspector} from '/src/AgentInspector.tsx'
import {TurnHistory} from '/src/TurnHistory.tsx'
const h = React.createElement
const {result,history,jobId} = await fetch('/fixture').then(r=>r.json())
const props={taskId:'replay',jobId}
createRoot(document.querySelector('#app')).render(
  h('section',{className:'sa-v2'},h('div',{className:'sa-v2-conversation'},
     h(TurnHistory,{...props,history,result,status:'completed',pending:false,blocked:false}),
     h(AgentInspector,{...props,dock:document.getElementById('dock'),csrf:'replay',running:false,traceRevision:0}))))
`
const plugin = {name:'guide-replay',resolveId(id){if(id==='/replay-entry')return '\0replay-entry'},
  load(id){if(id==='\0replay-entry')return entry},
  configureServer(server){server.middlewares.use('/replay',async(req,res)=>{
    res.setHeader('Content-Type','text/html; charset=utf-8')
    res.end(await server.transformIndexHtml('/replay', '<meta charset="utf-8"><div id="app"></div><aside id="dock"></aside><script type="module" src="/replay-entry"></script>'))
  })}}
const server = await createServer({root, configFile:path.join(root,'vite.config.ts'),cacheDir:path.join(out,'vite-cache'),
  server:{port:15939,strictPort:false,host:'127.0.0.1',hmr:false},plugins:[plugin]})
let browser
const report = {source, mode:'Saved run with turn_detail; React TurnHistory + AgentInspector; no model or service traffic', turns:[]}
try {
  await server.listen()
  const base = server.resolvedUrls.local[0]
  assert(!base.includes(':15175/'))
  report.base = base
  browser = await chromium.launch({channel:'chrome', headless:true})
  for(const [index,{trace,result,history}] of rows.entries()){
    const page = await browser.newPage({viewport:{width:1240,height:1050}})
    page.setDefaultTimeout(12000)
    const errors=[]
    page.on('pageerror',e=>errors.push(e.message))
    page.on('console',m=>{if(m.type()==='error') console.error(m.text())})
    await page.route('**/*',route=>{
      const url=new URL(route.request().url())
      if(url.origin!==new URL(base).origin) return route.abort()
      if(url.pathname==='/fixture')return route.fulfill({json:{result,history,jobId:trace.jobId}})
      if(url.pathname.includes('/diagnostics/agent/'))return route.fulfill({json:url.searchParams.has('model_io')?trace:{turns:[trace],nextOffset:null}})
      if(url.pathname.startsWith('/api/'))return route.abort()
      return route.continue()
    })
    await page.goto(base+'replay')
    const cards=page.locator('.sa-v2-products > article')
    await cards.first().waitFor()
    assert.equal(await cards.count(),result.products.length)
    assert.equal(await cards.count(),[10,10,3][index])
    const sourceLinks=[]
    for(const [n,p] of result.products.entries()){
      const c=cards.nth(n)
      assert.equal((await c.locator('h3').textContent()).trim(),p.title.trim())
      const refs=p.wiki_sources??[]
      const wiki=c.locator('.sa-v2-wiki')
      assert.equal(await wiki.count(),refs.length?1:0)
      if(!refs.length)continue
      await wiki.locator('summary').click()
      for (const [i,ref] of refs.entries()){
        assert.equal(ref.id,p.id)
        const text=await wiki.locator('p').nth(i).innerText()
        for (const key of [ref.value,ref.name,ref.conditions,ref.checked_on].filter(Boolean)) assert(text.includes(key),key)
        const link=wiki.locator('a').nth(i)
        assert.equal(await link.getAttribute('href'),ref.source_url)
        assert.equal(await link.getAttribute('target'),'_blank')
        assert((await link.innerText()).includes('第三方实测'))
        sourceLinks.push({id:p.id,url:ref.source_url,text})
      }
    }
    assert.deepEqual(sourceLinks.map(x=>x.url),(result.phone_sources??[]).map(x=>x.source_url))
    assert.equal(sourceLinks.length,[0,3,0][index])
    if(index===2){
      assert.deepEqual(result.products.map(p=>p.id),rows[1].result.products.slice(0,3).map(p=>p.id))
      assert((await page.locator('.sa-v2-message.assistant').innerText()).includes('无法判断哪款散热最好'))
    }
    await page.evaluate(()=>document.fonts.ready)
    await page.locator('.sa-v2-message.assistant').screenshot({path:path.join(out,index+'-answer.png')})
    await page.getByText('查看 Agent 过程',{exact:true}).click()
    const loop=page.getByRole('list',{name:'按执行顺序排列的节点'})
    await loop.waitFor()
    const stages=await loop.locator('li[data-stage]').evaluateAll(nodes=>nodes.map(n=>n.dataset.stage))
    const planned=trace.steps.map(s=>s.stage)
    console.log(index,stages)
    for(const stage of ['load_skill','get_phone_knowledge','phone_compare','jd_search_phones','jd_get_phone'])
      assert.equal(stages.includes(stage),planned.includes(stage),stage)
    const reasons=await loop.locator('.loop-call-reason').allInnerTexts()
    assert.equal(reasons.length,index?1:0)
    if(index){
      assert(reasons[0].includes('结合选购指南和机型资料判断推荐依据'))
      const comparison=loop.locator('li[data-stage="phone_compare"]')
      await comparison.locator('.agent-loop-node').click()
      assert((await page.locator('#dock').innerText()).includes(reasons[0]))
      await comparison.getByText('Input',{exact:true}).click()
      await comparison.getByText('Output',{exact:true}).click()
      await page.locator('#dock').getByText(/phone-buying-guide/).first().waitFor()
    }
    await page.locator('.agent-inspector').screenshot({path:path.join(out,index+'-loop.png')})
    assert.deepEqual(errors,[])
    report.turns.push({index,question:trace.user,stages,reasons,tools:trace.toolCount,models:trace.steps.filter(s=>s.kind==='model').length,
      text:result.decision.text,sourceLinks,ids:result.products.map(p=>p.id)})
    await page.close()
  }
  report.status='PASS'
  fs.writeFileSync(path.join(out,'acceptance.json'),JSON.stringify(report,null,2))
  console.log(out)
} finally { await browser?.close(); await server.close() }
