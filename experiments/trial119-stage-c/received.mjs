// What a product received of one child, against what the child sent. Every piece of text and every tool carries its own number and the number of its child.
export const FILLER = 'the same words again and again so that every product has the same work to do ' // After the number, in every piece of text.
export const label = (child, kind, number) => `[c${child}-${kind}${String(number).padStart(4, '0')}]`
const labels = (text) => [...text.matchAll(/\[c(\d+)-(x|t)(\d{4})\]/g)].map(([, who, kind, number]) => ({ who: Number(who), kind, number: Number(number) }))
const twice = (list) => new Set(list).size < list.length, falls = (list) => list.some((one, i) => i > 0 && one < list[i - 1])

/**
 * entries: all that the product gave back of one chat, in its order: [kind, string], kind 'asked' for what the chat was told, 'text' for its words, 'tool' for one tool. limited: the product itself says that it left something out.
 * Only each expected number exactly once, in order, all of this child, after this child's own task, is a match. why: every reason against it.
 */
export function received({ entries, limited }, child, sent) {
  const of = (kind) => entries.filter(([one]) => one === kind).map(([, text]) => `${text}`), words = of('text').join('\n'), inTexts = labels(words)
  const inTools = of('tool').map((one) => [...new Map(labels(one).map((each) => [`${each.who}${each.kind}${each.number}`, each])).values()]) // One tool may name itself in its title and in its output.
  const mine = (list, kind) => list.filter((one) => one.who === child && one.kind === kind).map(({ number }) => number), own = mine(inTexts, 'x'), named = mine(inTools.flat(), 't'), gotTexts = new Set(own).size, gotTools = new Set(named).size
  const roles = of('asked').join('\n').match(/STAGE-C-(?:PARENT|CHILD)-\d+/g) ?? [], task = entries.findIndex(([kind, text]) => kind === 'asked' && /STAGE-C-CHILD-\d/.test(text)), work = entries.findIndex(([kind, text]) => kind !== 'asked' && labels(`${text}`).length > 0)
  const why = Object.entries({
    unasked: !roles.length || roles.some((one) => one !== `STAGE-C-CHILD-${child}`) || (work >= 0 && task > work),
    foreign: [...inTexts, ...inTools.flat()].some(({ who }) => who !== child),
    twice: twice(own) || twice(named),
    mixed: inTools.some((one) => one.length > 1),
    impossible: own.some((one) => one < 1 || one > sent.texts) || named.some((one) => one < 1 || one > sent.tools) || inTexts.some(({ kind }) => kind === 't') || inTools.flat().some(({ kind }) => kind === 'x'),
    order: falls(own) || falls(named),
    unlabelled: inTools.some((one) => !one.length) || words.split(FILLER.slice(0, 20)).length - 1 > inTexts.length,
    missing: gotTexts < sent.texts || gotTools < sent.tools
  }).filter(([, is]) => is).map(([name]) => name)
  const has = (...names) => names.some((name) => why.includes(name))
  const word = has('unasked') || (!gotTexts && !gotTools && !has('foreign')) ? 'unread' // Not shown to be this child's chat: nothing in it proves or disproves anything.
    : has('foreign', 'twice', 'mixed', 'impossible', 'order') ? 'differs'
      : has('unlabelled') ? 'unread' // Something without a number: whose it is cannot be told.
        : !has('missing') ? 'match' : limited ? 'partly' : 'differs'
  return { gotTexts, gotTools, word, why: why.join('+') || '-' }
}
