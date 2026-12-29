// 選択の比較に使う合成の実行器。cwd の *.test.ts を群へ分け、該当する分だけを node:test で実行する。
import {spawnSync} from 'node:child_process'
import {existsSync, readdirSync} from 'node:fs'

const installed = ['packages/example-addon/test/probe_panel.test.ts', 'packages/example-addon/test/type_names.test.ts']
const [group] = process.argv.slice(2)
const files = readdirSync('.', {recursive:true}).map(p=>p.replaceAll('\\','/'))
  .filter(p=>p.endsWith('.test.ts') && !p.startsWith('node_modules/')).sort()
const kind = p => p.startsWith('pipeline/') ? 'pipeline' : installed.includes(p) ? 'installed' : 'plugin'
const selected = files.filter(p=>kind(p) === group)
if (!selected.length || (group !== 'pipeline' && !installed.every(p=>existsSync(p)))) {
  console.error('missing test input')
  process.exit(2)
}
process.exit(spawnSync(process.execPath, ['--test', '--test-isolation=none', ...selected], {stdio:'inherit'}).status ?? 1)
