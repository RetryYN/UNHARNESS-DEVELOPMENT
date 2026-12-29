// Preload before the pinned Node entry point. No actual home path is needed.
const path = require('node:path');
const assert = require('node:assert/strict');
const root = process.cwd();
assert.equal(process.env.CLAUDE_CONFIG_DIR, path.join(root, 'synthetic'));
assert.equal(process.permission.has('fs.read', path.dirname(root)), false);
assert.equal(process.permission.has('fs.read', path.join(path.dirname(root), 'outside', 'projects')), false);
assert.equal(require('node:os').homedir(), root);
assert.equal(process.env.HOME, root);
assert.equal(process.env.USERPROFILE, root);
for (const scope of ['child', 'worker', 'fs.write'])
  assert.equal(process.permission.has(scope), false);
let attempts = 0;
function denied() {
  attempts++;
  throw new Error('network disabled');
}
globalThis.fetch = globalThis.WebSocket = denied;
require('node:net').Socket.prototype.connect = denied;
require('node:dgram').createSocket = denied;
for (const module of ['http', 'https']) {
  const api = require('node:' + module);
  api.request = api.get = denied;
}
require('node:module').syncBuiltinESMExports();
process.on('exit', () => {
  if (attempts) process.exitCode = 90;
  process.stderr.write('guard attempts=' + attempts + '\n');
});
