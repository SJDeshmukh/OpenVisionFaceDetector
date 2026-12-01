const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { MessageRetryStore, RetryCounterCache } = require('./message_retry_store');

const codec = {
  encodeMessage: (message) => Buffer.from(JSON.stringify(message)).toString('base64'),
  decodeMessage: (payload) => JSON.parse(Buffer.from(payload, 'base64').toString('utf8'))
};

function createStore(testContext, options = {}) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'tapinx-retry-store-'));
  testContext.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const filePath = path.join(directory, 'messages.json');
  return {
    filePath,
    store: new MessageRetryStore({ filePath, ...codec, ...options })
  };
}

test('persists and reloads an outgoing message for Baileys retry', async (t) => {
  const { filePath, store } = createStore(t);
  const key = { id: 'message-1', remoteJid: '919000000002@s.whatsapp.net' };
  const message = { conversation: 'Leave request raised' };

  assert.equal(await store.remember(key, message), true);
  const reloaded = new MessageRetryStore({ filePath, ...codec });

  assert.deepEqual(await reloaded.getMessage(key), message);
  assert.equal(fs.statSync(filePath).mode & 0o777, 0o600);
});

test('does not return a message to a different recipient JID', async (t) => {
  const { store } = createStore(t);
  await store.remember(
    { id: 'message-2', remoteJid: '919000000002@s.whatsapp.net' },
    { conversation: 'Private message' }
  );

  const result = await store.getMessage({
    id: 'message-2',
    remoteJid: '919999999999@s.whatsapp.net'
  });
  assert.equal(result, undefined);
});

test('keeps only the configured number of newest messages', async (t) => {
  let now = 1_000_000;
  const { store } = createStore(t, { maxMessages: 2, now: () => now });
  for (let index = 1; index <= 3; index += 1) {
    now += 1;
    await store.remember(
      { id: `message-${index}`, remoteJid: '919000000002@s.whatsapp.net' },
      { conversation: `Message ${index}` }
    );
  }

  assert.equal(await store.getMessage({ id: 'message-1', remoteJid: '919000000002@s.whatsapp.net' }), undefined);
  assert.deepEqual(
    await store.getMessage({ id: 'message-3', remoteJid: '919000000002@s.whatsapp.net' }),
    { conversation: 'Message 3' }
  );
});

test('expires old messages', async (t) => {
  let now = 1_000_000;
  const { store } = createStore(t, { ttlMs: 60_000, now: () => now });
  const key = { id: 'message-old', remoteJid: '919000000002@s.whatsapp.net' };
  await store.remember(key, { conversation: 'Old message' });

  now += 60_001;
  assert.equal(await store.getMessage(key), undefined);
  await store.writeQueue;
});

test('retry counter cache survives socket recreation and expires stale counters', () => {
  let now = 1_000_000;
  const cache = new RetryCounterCache({ ttlMs: 60_000, now: () => now });
  cache.set('message-1:parent-device', 1);

  assert.equal(cache.get('message-1:parent-device'), 1);
  now += 60_001;
  assert.equal(cache.get('message-1:parent-device'), undefined);
});

test('retry counter cache supports deletion and complete reset', () => {
  const cache = new RetryCounterCache();
  cache.set('first', 1);
  cache.set('second', 2);
  cache.del('first');

  assert.equal(cache.get('first'), undefined);
  assert.equal(cache.get('second'), 2);
  cache.flushAll();
  assert.equal(cache.get('second'), undefined);
});
