// Node 24 also emits a global summary even if a worker terminated early.
// A suite wrapper (including an empty describe) is not an executed test.
import {relative, sep} from "node:path";

export default async function* completion(events) {
  for await (const {type, data} of events) {
    if (type !== "test:summary" || !data.file || !data.success) continue;
    const {tests, passed, skipped, todo, cancelled, failed} = data.counts;
    if (tests > 0 && tests === passed && !skipped && !todo && !cancelled && !failed)
      yield JSON.stringify(relative(process.cwd(), data.file).split(sep).join("/")) + "\n";
  }
}
