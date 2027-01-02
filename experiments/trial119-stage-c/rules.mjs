// The rules of the plan, as numbers. They belong to one version of the plan: with any other text of it, nothing is measured and nothing is judged.
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'

export function bound(plan, text) {
  const rules = JSON.parse(text)
  if (createHash('sha256').update(plan).digest('hex') !== rules.planSha256) throw new Error('plan-mismatch')
  const freeze = (one) => { if (one && typeof one === 'object') { Object.values(one).forEach(freeze); Object.freeze(one) } return one }
  return freeze(rules)
}
export const RULES = bound(readFileSync(new URL('plan.md', import.meta.url)), readFileSync(new URL('rules.json', import.meta.url), 'utf8'))
