// 試験の登録名を、対象のコードを実行せずに構文木から読み取る。
//   node cms_registry.mjs <ESTree 互換の parser.js> <確認済みの SHA-256> < 入力.json
// parser は parse(text, options) を公開するもの（例: 別途用意した acorn）。このリポジトリには含めない。
// 入力: {"root":"対象のルート","files":["a.test.ts"],"prefixes":{"helper":"<root>/demo/"}}
// prefixes は「接頭辞 + 引数」を返す補助関数の名前。静的に決まらない登録名は推測せずに停止する。
import {readFileSync} from 'node:fs'
import {stripTypeScriptTypes} from 'node:module'
import {createHash} from 'node:crypto'
import {dirname, join, resolve} from 'node:path'
import {pathToFileURL} from 'node:url'

const unknown = Symbol('not static')
const entry = (o, k) => o !== null && o !== undefined && o !== unknown && Object.hasOwn(Object(o),k) ? o[k] : unknown

// 表と登録名に使う読み取り専用の式だけを扱う。それ以外は unknown とする。
function value(n, vars, prefixes) {
  if (!n) return unknown
  const get = node => value(node,vars,prefixes)
  switch (n.type) {
    case 'Literal': return n.value
    case 'Identifier': return n.name==='undefined' ? undefined : vars.has(n.name) ? vars.get(n.name) : unknown
    case 'ObjectExpression': {
      if (n.properties.some(p=>p.type!=='Property' || p.computed)) return unknown
      return Object.fromEntries(n.properties.map(p=>[p.key.name ?? p.key.value,get(p.value)]))
    }
    case 'ArrayExpression': {
      const rows = []
      for (const e of n.elements) {
        if (e?.type!=='SpreadElement') { rows.push(get(e)); continue }
        const more = get(e.argument)
        if (!Array.isArray(more)) return unknown
        rows.push(...more)
      }
      return rows
    }
    case 'TemplateLiteral': {
      const parts = n.expressions.map(get)
      if (parts.some(p=>p===unknown || (typeof p==='object' && p!==null))) return unknown
      return n.quasis.map((q,i)=>q.value.cooked+(i<parts.length ? parts[i] : '')).join('')
    }
    case 'BinaryExpression': {
      const pair = [get(n.left),get(n.right)]
      return n.operator==='+' && pair.every(v=>['string','number'].includes(typeof v)) ? pair[0]+pair[1] : unknown
    }
    case 'LogicalExpression': {
      const left = get(n.left)
      return n.operator!=='??' || left===unknown ? unknown : left ?? get(n.right)
    }
    case 'ConditionalExpression': {
      const test = get(n.test)
      return test===unknown ? unknown : get(test ? n.consequent : n.alternate)
    }
    case 'MemberExpression': return entry(get(n.object), n.computed ? get(n.property) : n.property.name)
    case 'CallExpression': {
      const c = n.callee, first = get(n.arguments[0])
      if (Object.hasOwn(prefixes,c.name ?? '')) return typeof first==='string' ? prefixes[c.name]+first : unknown
      if (c.type!=='MemberExpression' || c.computed) return unknown
      if (c.object.name==='Object' && c.property.name==='entries')
        return first && typeof first==='object' ? Object.entries(first) : unknown
      const rows = get(c.object)
      if (!Array.isArray(rows)) return unknown
      if (c.property.name==='entries') return [...rows.entries()]
      if (c.property.name==='join' && !rows.includes(unknown)) return rows.join(first===unknown ? ',' : first)
    }
  }
  return unknown
}

function bind(node, data, scope) {
  if (node.type==='Identifier') scope.set(node.name,data)
  else if (node.type==='ArrayPattern') node.elements.forEach((n,i)=>n && bind(n,entry(data,i),scope))
  else if (node.type==='ObjectPattern')
    node.properties.forEach(p=>p.type==='Property' && bind(p.value,entry(data,p.key.name ?? p.key.value),scope))
}

const registers = c => ['test','it','describe'].includes(c.name) || (c.object?.name==='t' && c.property?.name==='test')
const children = n => Object.values(n).filter(c=>c && typeof c==='object')
const containsTest = n => (n.type==='CallExpression' && registers(n.callee)) || children(n).some(containsTest)

// 宣言後に中身を変える名前は、初期値だけで判断しない
const changes = ['push','unshift','splice','pop','shift','sort','reverse','fill','assign']
function mutated(n, found=new Set()) {
  if (n.type==='AssignmentExpression' && n.left.type==='MemberExpression' && n.left.object.name) found.add(n.left.object.name)
  if (n.type==='CallExpression' && n.callee.type==='MemberExpression' && changes.includes(n.callee.property.name))
    for (const target of [n.callee.object,n.arguments[0]]) if (target?.name) found.add(target.name)
  for (const child of children(n)) mutated(child,found)
  return found
}
function declare(node, vars, prefixes, unstable) {
  for (const d of node.declarations) {
    bind(d.id,node.kind==='const' ? value(d.init,vars,prefixes) : unknown,vars)
    for (const name of unstable) if (vars.has(name)) vars.set(name,unknown)
  }
}

export function reader(parse, {root, prefixes={}}) {
  const ast = file => parse(stripTypeScriptTypes(readFileSync(file,'utf8')),
                            {ecmaVersion:'latest',sourceType:'module',locations:true})

  // 相対 import した定数の表を読む。関数や実行結果は対象にしない。
  function constants(file, seen=new Set()) {
    const vars = new Map()
    if (seen.has(file)) return vars
    seen.add(file)
    const program = ast(file), unstable = mutated(program)
    for (const node of program.body) {
      const declared = node.type==='ExportNamedDeclaration' ? node.declaration : node
      if (node.type==='ImportDeclaration') imported(node,file,vars,seen)
      else if (declared?.type==='VariableDeclaration') declare(declared,vars,prefixes,unstable)
    }
    return vars
  }
  function imported(node, file, vars, seen) {
    if (!/^\..*\.(?:ts|mjs|js)$/.test(node.source.value)) return
    const found = constants(join(dirname(file),node.source.value),seen)
    for (const s of node.specifiers)
      if (s.type==='ImportSpecifier' && found.has(s.imported.name)) vars.set(s.local.name,found.get(s.imported.name))
  }

  return path => {
    const file = join(root,path), result = []
    function visit(n, scope, parents) {
      if (n.type==='VariableDeclaration') declare(n,scope,prefixes,unstable)
      if (n.type==='ForOfStatement') {
        if (!containsTest(n.body)) return
        const data = value(n.right,scope,prefixes)
        if (!Array.isArray(data) || !data.length) throw Error(path+': unresolved cases at '+n.loc.start.line)
        for (const item of data) {
          const local = new Map(scope)
          bind(n.left.declarations[0].id,item,local)
          visit(n.body,local,parents)
        }
        return
      }
      if (['ForStatement','ForInStatement','WhileStatement','IfStatement'].includes(n.type) && containsTest(n))
        throw Error(path+': unsupported registration at '+n.loc.start.line)
      if (n.type==='CallExpression') {
        const c = n.callee
        // test.each や cases.forEach の件数は、この読取り方では確定できない
        if (['test','it','describe'].includes(c.object?.name) ||
            (c.type==='MemberExpression' && !registers(c) && n.arguments.some(containsTest)))
          throw Error(path+': unsupported registration at '+n.loc.start.line)
        if (registers(c)) {
          const title = value(n.arguments[0],scope,prefixes)
          if (typeof title!=='string' || !title) throw Error(path+': unresolved test name at '+n.loc.start.line)
          parents = [...parents,title]
          result.push({path,line:n.loc.start.line,names:parents,suite:c.name==='describe'})
        }
      }
      const inner = n.params || n.type==='BlockStatement' ? new Map(scope) : scope
      for (const p of n.params ?? []) bind(p.type==='AssignmentPattern' ? p.left : p,unknown,inner)
      for (const child of children(n)) visit(child,inner,parents)
    }
    const program = ast(file), unstable = mutated(program), vars = new Map()
    for (const node of program.body) if (node.type==='ImportDeclaration') imported(node,file,vars,new Set([file]))
    visit(program,vars,[])
    if (!result.length) throw Error('no registrations in '+path)
    return result
  }
}

if (process.argv[1] && import.meta.url===pathToFileURL(resolve(process.argv[1])).href) {
  const [parser, digest] = process.argv.slice(2)
  if (!parser || createHash('sha256').update(readFileSync(parser)).digest('hex')!==digest?.toLowerCase())
    throw Error('unreviewed parser')
  const loaded = await import(pathToFileURL(resolve(parser)))
  const input = JSON.parse(readFileSync(0,'utf8'))
  console.log(JSON.stringify(input.files.flatMap(reader(loaded.parse ?? loaded.default.parse,input))))
}
