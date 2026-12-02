const assert = require('node:assert/strict');
const test = require('node:test');

const { installSensitiveLogGuard, REDACTED_SIGNAL_EVENT } = require('./sensitive_log_guard');

test('redacts libsignal session entries without suppressing ordinary logs', () => {
  const entries = [];
  const fakeConsole = { info: (...args) => entries.push(args) };
  const uninstall = installSensitiveLogGuard(fakeConsole);

  fakeConsole.info('normal event', { ok: true });
  fakeConsole.info('Closing session:', {
    currentRatchet: { ephemeralKeyPair: { privKey: Buffer.from('secret') } },
  });

  assert.deepEqual(entries[0], ['normal event', { ok: true }]);
  assert.deepEqual(entries[1], [REDACTED_SIGNAL_EVENT]);
  assert.equal(JSON.stringify(entries).includes('secret'), false);

  uninstall();
});
