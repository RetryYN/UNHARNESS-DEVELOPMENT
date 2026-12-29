// Node 24 test events. Never treat a file wrapper or a skipped test as a case pass.
import {relative} from 'node:path'

export default async function* report(events) {
  for await (const {type, data} of events) {
    if (!['test:pass','test:fail'].includes(type)) continue
    const verdict = data.skip || data.todo ? 'skip' : type === 'test:pass' ? 'pass' : 'fail'
    yield JSON.stringify([relative(process.cwd(), data.file), data.name, verdict]) + '\n'
  }
}
