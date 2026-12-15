const fs = require('node:fs'), assert = require('node:assert/strict')
const data = JSON.parse(fs.readFileSync('data/models.json'))
const script = fs.readFileSync('index.html','utf8').split('<script>').pop().split('</script>')[0]
const hooks = []
let app
const Vue = {
  ref: value => ({value}), computed: f => ({get value(){ return f() }}),
  onMounted: f => hooks.push(f),
  createApp: component => ({mount(){ app = component.setup() }})
}
const fetch = async () => ({ok:true,json:async()=>data})
const document = {documentElement:{getAttribute:()=>null}}
new Function('Vue','fetch','document',script)(Vue,fetch,document)
Promise.all(hooks.map(f=>f())).then(()=>{
  assert.ok(app.ready.value)
  const rows = app.filtered.value
  assert.equal(rows.length + app.candidates.value.length,data.models.length)
  assert.ok(rows.length)
  for(const [i,m] of rows.entries()){
    assert.equal(app.metrics(m).length,6)
    assert.equal(m.total,data.scores[m.id].total)
    assert.ok(!i || rows[i-1].total >= m.total)
  }
  app.codingOnly.value=true
  const coding = rows.filter(m=>m.sCoding != null)
  assert.equal(app.codingCount.value,coding.length)
  assert.deepEqual(app.filtered.value,coding)
  for (const m of coding) {
    const cell = app.metrics(m).find(c=>c.name==='Coding')
    assert.equal(cell.score,m.sCoding)
    assert.equal(new URL(cell.href).searchParams.get('agents'),m.coding.config)
    assert.equal(m.coding_index,m.coding.score)
  }
  app.codingOnly.value=false
  app.hidePrior.value=true
  assert.equal(app.filtered.value.length,rows.length-app.priorCount.value)
  app.hidePrior.value=false
  app.currentPrice.value=true
  assert.deepEqual(app.filtered.value, rows.filter(m=>m.price_status==='current'))
  app.currentPrice.value=false
  for (const m of rows) {
    const [agent,ai,coding,price] = app.metrics(m)
    assert.ok(agent.note.endsWith(m.sCoding == null ? '35%' : '30%'))
    assert.ok(ai.note.endsWith(m.sCoding == null ? '35%' : '30%'))
    assert.equal(price.note.includes("Historical price"), m.price_status==='historical')
    assert.equal(app.statusLabel(m.status)==='Prior AA',m.board_missing.includes('aa'))
    for(const c of [agent,ai,coding]) if(c.parts) assert.ok(Object.keys(c.parts).length>1)
  }
  app.q.value='Step 5'
  const step=[...app.filtered.value,...app.matchingCandidates.value]
  for (const m of step) assert.ok(app.aaLink(m).endsWith('/'+m.id))
  console.log(rows.length,'ranked;',app.candidates.value.length,'candidates')
})
