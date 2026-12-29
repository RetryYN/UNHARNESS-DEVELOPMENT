// 切替えの中断、宛先違い、査読の重複を、メモリ内のファイルだけで再現する。
//   node --experimental-vm-modules experiments/independent/ut_followup.mjs [フォルダ SHA-256]
// 省略時は fixtures/candidate の合成実装を使う。別の候補は followup.ts で同じ関数を公開する。
import assert from 'node:assert/strict'
import {resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {loadIsolated, memoryFiles, readSources} from './isolated_modules.mjs'
import {SAMPLE} from './ut_candidates.mjs'

const NAMES = ['followup.ts']
const interrupt = at => step => { if (step===at) throw new Error('interrupted') }

const CASES = {
  '26 中断した切替えを戻してから次へ進む': ({activate, current}, {files}) => {
    assert.equal(activate('/s','old').epoch,1)
    assert.throws(()=>activate('/s','later',interrupt('previous_moved')),/interrupted/)
    assert.equal(JSON.parse(files.get('/s/journal/2')).state,'planned')
    assert.equal(activate('/s','retry').epoch,3)
    assert.equal(JSON.parse(files.get('/s/journal/2')).state,'rolled_back')
    assert.deepEqual({...current('/s')},{session:'retry',epoch:3})
    assert(![...files.keys()].some(path=>path.includes('previous')))
  },
  '26 読取り後に別の登録が完了したら上書きしない': ({activate, current}) => {
    activate('/s','old')
    const result = activate('/s','later',step=>{ if (step==='read') assert.equal(activate('/s','intervening').epoch,2) })
    assert.equal(result.ok,false)
    assert.equal(current('/s').session,'intervening')
    assert.equal(activate('/s','later').epoch,3)
  },
  '27 他者宛てを越えて受け取り、控えの欠落だけを保留する': ({receive}, {files}) => {
    const send = (i,to) => {
      const id = String(i).padStart(3,'0')
      files.set('/bus/mail/'+id,JSON.stringify({id,to,body:'fixture'}))
      files.set('/bus/binding/'+id,JSON.stringify({to}))
    }
    for (let i=0; i<50; i++) send(i,'other')
    send(50,'mine')
    const first = receive('/bus','mine')
    assert.deepEqual([first.mail?.id,first.foreign,first.held.length],['050',50,0])
    send(51,'mine')
    files.delete('/bus/binding/000')
    const second = receive('/bus','mine')
    assert.deepEqual([second.mail?.id,second.foreign,[...second.held]],['051',49,['000']])
    assert.equal(receive('/bus','mine').mail,null)
    assert.equal([...files.keys()].filter(path=>path.startsWith('/bus/mail/')).length,50)
  },
  '30 別の作業先にある同じ版の依頼を見つける': ({splitRequest}, {files}) => {
    const first = {id:'first',pr:7,head:'b'}, second = {...first,id:'second'}
    const check = (request,done=false) => splitRequest(['/tree','/sibling'],request,()=>done)
    files.set('/sibling/requests/1',JSON.stringify(first))
    assert.equal(check(first).ok,true)
    assert.equal(check({...second,head:'c'}).ok,true)
    assert.equal(check(second).reason,'other_request_pending')
    assert.equal(check(second,true).ok,true)
    files.set('/sibling/requests/1','{')
    assert.equal(check(second,true).reason,'unreadable')
  },
}

export async function evaluate(root, sha256) {
  let identity
  const cases = []
  for (const [name,check] of Object.entries(CASES)) {
    const memory = memoryFiles()
    const loaded = await loadIsolated({root,names:NAMES,sha256,adapters:()=>({'node:fs':memory.adapter})})
    identity = loaded.sha256
    try { check(loaded.get(NAMES[0]),memory); cases.push({name,ok:true}) }
    catch (error) { cases.push({name,ok:false,reason:error.message.split('\n')[0]}) }
  }
  return {sha256:identity,cases}
}

if (process.argv[1] && import.meta.url===pathToFileURL(resolve(process.argv[1])).href) {
  const [folder, sha256] = process.argv.slice(2)
  if (folder && !sha256) {
    console.error('内容を確認し、次の SHA-256 を指定してください: '+readSources(resolve(folder),NAMES).sha256)
    process.exit(2)
  }
  const result = await evaluate(resolve(folder ?? SAMPLE),sha256)
  console.log(JSON.stringify({synthetic:!folder,...result},null,2))
  process.exitCode = Number(result.cases.some(c=>!c.ok))
}
