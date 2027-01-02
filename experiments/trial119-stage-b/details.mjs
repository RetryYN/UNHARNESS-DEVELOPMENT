// What is told when something stops: for each thing that these scripts themselves expected, how it differed. Never a value, and never a name that these scripts did not choose.
const FIELDS = new Set(('network user isolation ports mounts '
  + 'health answer-ok answer-result reachable error-code token ticket runtime-file named-pipe reply-ok settings '
  + 'instances instance driver enabled source command-path command-args custom-models chat-defaults chat-providers chat-aug command-overrides command-aug '
  + 'project-added thread-id outcome-kind cli-started chat-opened first-input-mark first-input '
  + 'tools-server tool-result tool-error orca-command reply-result mode task-id dispatch-id run-id retry-key child-thread-id order-ids message-id lifecycle '
  + 'resume-setting cancel-status server-pid server-image server-time server-same server-id server-process server-answer same-pid same-path same-time same-id record-answer record-first record-open record-ended record-cancelled record-saved record-given').split(' '))
const WORD = /^(?:match|present|absent|empty|false|other-type|differs|count-\d{1,3})$/

/** Is it there at all? */
export const there = (value) => value === undefined || value === null || value === false ? 'absent' : value === '' ? 'empty' : 'present'
/** A table of names: is it there, and how many does it hold? */
export const table = (value) => value === undefined || value === null ? 'absent' : typeof value !== 'object' || Array.isArray(value) ? 'other-type' : count(Object.keys(value))
/** Is it what was expected, and if not, in which way? */
export function compare(value, wanted) {
  if (value === undefined || value === null) return 'absent'
  if (typeof value !== typeof wanted || Array.isArray(value) !== Array.isArray(wanted)) return 'other-type'
  if (JSON.stringify(value) === JSON.stringify(wanted)) return 'match'
  return value === false ? 'false' : value === '' ? 'empty' : Array.isArray(value) && value.length !== wanted.length ? count(value) : 'differs'
}
const count = ({ length }) => length ? `count-${Math.min(length, 999)}` : 'empty'
/** The one form of a line that may leave the container: "detail <step> <field> <word>", each part from a fixed list. */
export const isDetail = (line, steps) => { const [first, step, field, word, more] = line.split(' '); return first === 'detail' && steps.includes(step) && FIELDS.has(field) && WORD.test(word) && more === undefined }
