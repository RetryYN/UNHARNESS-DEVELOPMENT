// 確認済みの TypeScript を、差し替えた入出力だけで評価する読み込み器。
// node --experimental-vm-modules で起動する。node:vm は安全な隔離環境ではないため、未確認のコードには使わない。
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {lstatSync, readFileSync} from 'node:fs'
import {stripTypeScriptTypes} from 'node:module'
import {join, posix} from 'node:path'
import vm from 'node:vm'

/** 読む全ファイルの名前と内容から同一性を求める。リンクと範囲外の名前は拒否する。 */
export function readSources(root, names) {
  assert(names.length && new Set(names).size===names.length,'missing or duplicate module')
  assert(lstatSync(root).isDirectory())
  const digest = createHash('sha256'), sources = new Map()
  for (const name of names) {
    assert(name.split('/').every(part=>part && !['.','..'].includes(part) && !/[\\:]/.test(part)),name)
    let path = root
    for (const part of name.split('/')) {
      path = join(path,part)
      assert(!lstatSync(path).isSymbolicLink(),name)
    }
    assert(lstatSync(path).isFile(),name)
    const bytes = readFileSync(path)
    digest.update(name).update('\0').update(bytes).update('\0')
    sources.set(name,bytes.toString('utf8'))
  }
  return {sha256:digest.digest('hex'),sources}
}

/** adapters にない import は失敗する。denied() は呼ばれた回数を数えてから例外を出す。 */
export async function loadIsolated({root, names, sha256, adapters=()=>({}), globals={}}) {
  assert(vm.SourceTextModule,'use node --experimental-vm-modules')
  const found = readSources(root,names)
  if (sha256!==undefined) assert.equal(found.sha256,sha256,'different source version')
  let attempts = 0
  const denied = () => { attempts++; throw new Error('I/O in isolated comparison') }
  const context = vm.createContext(globals,{codeGeneration:{strings:false,wasm:false}})
  const modules = new Map()
  for (const [identifier,values] of Object.entries(adapters(denied)))
    modules.set(identifier,new vm.SyntheticModule(Object.keys(values),function () {
      for (const [name,value] of Object.entries(values)) this.setExport(name,value)
    },{context,identifier}))
  for (const [identifier,source] of found.sources) {
    assert(!modules.has(identifier),identifier)
    modules.set(identifier,new vm.SourceTextModule(stripTypeScriptTypes(source),{context,identifier}))
  }
  const resolve = (spec,from) => {
    const key = spec.startsWith('.') ? posix.join(posix.dirname(from.identifier),spec) : spec
    assert(modules.has(key),'unlisted import '+key)
    return modules.get(key)
  }
  for (const mod of modules.values()) if (mod.status==='unlinked') await mod.link(resolve)
  for (const mod of modules.values()) if (mod.status==='linked') await mod.evaluate({timeout:1000})
  return {sha256:found.sha256,get:name=>modules.get(name).namespace,attempts:()=>attempts}
}

/** ファイル操作の代わりに使う単一プロセスの写像。afterRead で読取り直後の割込みを再現する。 */
export function memoryFiles() {
  const files = new Map(), hooks = {afterRead:undefined}
  const read = path => {
    if (!files.has(path)) throw new Error('missing '+path)
    const text = files.get(path)
    hooks.afterRead?.(path)
    return text
  }
  return {files,hooks,adapter:{
    existsSync:path=>files.has(path),
    readFileSync:read,
    readdirSync:dir=>[...files.keys()].filter(p=>posix.dirname(p)===dir).map(p=>posix.basename(p)).sort(),
    writeFileSync:(path,text)=>{ files.set(path,text) },
    unlinkSync:path=>{ if (!files.delete(path)) throw new Error('missing '+path) },
    renameSync:(from,to)=>{
      if (!files.has(from)) throw new Error('missing '+from)
      const text = files.get(from)
      files.delete(from)
      files.set(to,text)
    },
  }}
}
