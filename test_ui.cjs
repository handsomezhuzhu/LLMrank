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
  app.showStale.value=false
  assert.equal(app.filtered.value.length,rows.length-app.staleCount.value)
  console.log(rows.length,'ranked;',app.candidates.value.length,'candidates')
})
