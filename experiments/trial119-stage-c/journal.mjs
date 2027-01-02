// What stands in Orca's own record of each child. Runs on the Node that Orca itself uses, after inside.mjs has seen the end of every process that wrote it. Read only. Arguments: data folder, [{child, chat}], the child's plan. Prints {child: what received.mjs says}; a child whose chat is not identified is not in it.
// Only the database of Orca's chats (journal-host-database.ts), only the rows that Orca shows of this one chat (session-scanner-orca-journal-sqlite-read.ts), only the words and the names of tools in them.
import { readdirSync } from 'node:fs'
import { DatabaseSync } from 'node:sqlite'
import { received } from './received.mjs'

const [folder, list, plan] = process.argv.slice(2), found = {}
const files = readdirSync(folder, { recursive: true, withFileTypes: true }).filter((one) => one.isFile() && one.name === 'agent-session-domain.db')
if (files.length === 1) {
  const db = new DatabaseSync(`${files[0].parentPath}\\${files[0].name}`, { readOnly: true }), all = (text, ...values) => db.prepare(text).all(...values)
  const tails = all("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'journal_text_tail'").length > 0
  for (const { child, chat } of JSON.parse(list)) {
    const states = all('SELECT c.epoch FROM agent_session_records AS r JOIN journal_chat_state AS c ON c.session_id = r.session_id WHERE r.session_id = ? AND c.epoch IS NOT NULL', chat)
    if (states.length !== 1) continue
    const [{ epoch }] = states, entries = []
    for (const { item_id: id, payload_json: text } of all("SELECT item_id, payload_json FROM journal_items WHERE session_id = ? AND epoch = ? AND hidden = 0 AND root = 1 AND kind IN ('message', 'tool-call') ORDER BY sequence, sequence_index, ordinal", chat, epoch)) {
      const { body, revision } = JSON.parse(text)
      if (body.kind === 'tool-call') { entries.push(['tool', body.name]); continue }
      let words = body.blocks.filter(({ type }) => type === 'text').map((one) => one.text).join('\n')
      if (tails && body.role === 'assistant') words += all('SELECT text FROM journal_text_tail WHERE session_id = ? AND epoch = ? AND item_id = ? AND seq > ? ORDER BY seq', chat, epoch, id, revision).map((one) => one.text).join('') // Words saved after the row itself (journal-text-tail.ts).
      if (body.role === 'assistant') entries.push(['text', words]); else if (body.role === 'user') entries.push(['asked', words])
    }
    found[child] = received({ entries, limited: true }, child, JSON.parse(plan)) // limited: what is missing in a record that was not closed in order proves no loss.
  }
  db.close()
}
console.log(JSON.stringify(found))
