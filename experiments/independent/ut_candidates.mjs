// 部品の候補を同じ反例で比べる。省略時は fixtures/candidate の合成実装を使う。
//   node --experimental-vm-modules experiments/independent/ut_candidates.mjs [フォルダ SHA-256]
// 別の候補は review.ts と work.ts で同じ関数を公開する。表示された SHA-256 を確認してから指定する。
import assert from 'node:assert/strict'
import {resolve} from 'node:path'
import {fileURLToPath, pathToFileURL} from 'node:url'
import {loadIsolated, readSources} from './isolated_modules.mjs'

export const SAMPLE = fileURLToPath(new URL('fixtures/candidate/',import.meta.url))
const NAMES = ['review.ts','work.ts']
const at = '2030-01-01T12:00:00.000Z', later = '2030-01-01T12:00:00.999Z'

const CASES = {
  '14 共同作成者を含めて独立した系列を選ぶ': ({reviewers}) => {
    assert.deepEqual(['x','y','z'].map(author=>[...reviewers({author})].sort()),[['y','z'],['x','z'],['x','y']])
    assert.deepEqual([...reviewers({author:'x',coauthors:['y']})],['z'])
  },
  '14 画面の名前から系列を推測しない': ({observedFamily}) => {
    assert.equal(observedFamily({editor:'z-editor',model:'x-large'}),'x')
    assert.equal(observedFamily({editor:'z-editor'}),undefined)
  },
  '15 同じ送り手の別作業の進捗と依頼を残す': ({collapse}) => {
    const status = (id,operation) => ({id,operation,producer:'p',kind:'status'})
    const rows = [status('a1','a'),status('b1','b'),status('a2','a'),{...status('r','a'),kind:'action'}]
    assert.deepEqual([...collapse(rows)],['b1','a2','r'])
  },
  '16 同じ秒の別の引継ぎを区別する': ({handoverId}) => {
    assert.notEqual(handoverId('x','y',at,'first'),handoverId('x','y',later,'second'))
    assert.notEqual(handoverId('x','y',at,'first'),handoverId('x','y',at,'second'))
    assert.equal(handoverId('x','y',at,'first'),handoverId('x','y',at,'first'))
  },
  '17 他の作業の成功で失敗の連続を消さない': ({streak}) => {
    const rows = [['A',false],['B',true],['A',false],['A',false]].map(([subject,ok])=>({subject,ok}))
    assert.equal(streak(rows,'A'),3)
    assert.equal(streak([...rows,{subject:'A',ok:true}],'A'),0)
  },
  '18 終了の証拠で未保存の理由まで消さない': ({reduce}) => {
    const held = reduce({revision:1,attempt:1,reasons:[]},{revision:2,attempt:1,reasons:['terminal_missing','dirty']})
    assert.throws(()=>reduce(held,{revision:2,attempt:1,terminal:true}),{message:'stale_revision'})
    assert.throws(()=>reduce(held,{revision:3,attempt:2,terminal:true}),{message:'attempt_mismatch'})
    assert.deepEqual([...reduce(held,{revision:3,attempt:1,terminal:true}).reasons],['dirty'])
  },
  '19 依頼のない受領と判定のない合流を分ける': ({diagnose}) => {
    const q = {id:'m',head:'a'}, r = {...q,kind:'acknowledged'}
    assert.deepEqual([...diagnose([],[r],'OPEN')],['orphan_receipt'])
    assert.deepEqual([...diagnose([q],[r],'MERGED')],['merged_without_verdict'])
    assert.deepEqual([...diagnose([q],[r],'OPEN')],['acknowledged'])
    assert.deepEqual([...diagnose([q],[{...r,head:'b',kind:'verdict'}],'OPEN')],['orphan_receipt','unanswered'])
  },
  '28 期限ちょうどの空きと待ち行列を分ける': ({lockStep}) => {
    const free = {waited:20,limit:20,holder:null,ahead:[]}
    assert.equal(lockStep(free),'attempt')
    assert.equal(lockStep({...free,ahead:['A']}),'give_up')
    assert.equal(lockStep({...free,holder:'A',waited:19}),'wait')
  },
  '29 開始記録の失敗を欠落として返す': ({onStart, dangling}) => {
    let writes = 0
    const result = onStart('line',()=>{ writes++; throw new Error('simulated write error') })
    assert.deepEqual([writes,result.code,result.recorded],[1,0,false])
    assert.equal(onStart('line',()=>{}).recorded,true)
    assert.equal(dangling([{type:'tool_use'}]),true)
    assert.equal(dangling([{type:'tool_use'},{type:'session_end'}]),false)
  },
}

/** 反例ごとの結果を返す。不一致でも残りの反例を続ける。 */
export async function evaluate(root, sha256) {
  const loaded = await loadIsolated({root,names:NAMES,sha256,adapters:denied=>({'node:fs':{appendFileSync:denied}})})
  const rules = Object.assign({},...NAMES.map(loaded.get))
  const cases = Object.entries(CASES).map(([name,check])=>{
    try { check(rules); return {name,ok:true} } catch (error) { return {name,ok:false,reason:error.message.split('\n')[0]} }
  })
  // 模擬した書込みを使う限り、本物の入出力は一度も試みない
  cases.push({name:'差し替えていない入出力を呼ばない',ok:loaded.attempts()===0})
  return {sha256:loaded.sha256,cases}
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
