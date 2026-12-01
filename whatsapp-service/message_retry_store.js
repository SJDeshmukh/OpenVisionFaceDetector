const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const STORE_VERSION = 1;

class RetryCounterCache {
  constructor({ ttlMs = 60 * 60 * 1000, maxEntries = 5000, now = () => Date.now() } = {}) {
    this.ttlMs = Math.max(60_000, Math.min(Number(ttlMs) || 3_600_000, 24 * 60 * 60 * 1000));
    this.maxEntries = Math.max(100, Math.min(Number(maxEntries) || 5000, 50_000));
    this.now = now;
    this.records = new Map();
  }

  _prune() {
    const cutoff = this.now() - this.ttlMs;
    for (const [key, record] of this.records) {
      if (record.updatedAt < cutoff) this.records.delete(key);
    }
    if (this.records.size <= this.maxEntries) return;
    const oldestFirst = [...this.records.entries()]
      .sort((first, second) => first[1].updatedAt - second[1].updatedAt);
    for (const [key] of oldestFirst.slice(0, this.records.size - this.maxEntries)) {
      this.records.delete(key);
    }
  }

  get(key) {
    const record = this.records.get(String(key));
    if (!record) return undefined;
    if (record.updatedAt < this.now() - this.ttlMs) {
      this.records.delete(String(key));
      return undefined;
    }
    return record.value;
  }

  set(key, value) {
    this.records.set(String(key), { value, updatedAt: this.now() });
    this._prune();
  }

  del(key) {
    this.records.delete(String(key));
  }

  flushAll() {
    this.records.clear();
  }
}

class MessageRetryStore {
  constructor({
    filePath,
    encodeMessage,
    decodeMessage,
    maxMessages = 250,
    ttlMs = 6 * 60 * 60 * 1000,
    now = () => Date.now()
  }) {
    if (!path.isAbsolute(filePath)) {
      throw new TypeError('Retry store path must be absolute');
    }
    if (typeof encodeMessage !== 'function' || typeof decodeMessage !== 'function') {
      throw new TypeError('Retry store message codec is required');
    }

    this.filePath = filePath;
    this.encodeMessage = encodeMessage;
    this.decodeMessage = decodeMessage;
    this.maxMessages = Math.max(1, Math.min(Number(maxMessages) || 250, 2000));
    this.ttlMs = Math.max(60_000, Math.min(Number(ttlMs) || 21_600_000, 604_800_000));
    this.now = now;
    this.records = new Map();
    this.writeQueue = Promise.resolve();

    const storeDirectory = path.dirname(this.filePath);
    fs.mkdirSync(storeDirectory, { recursive: true, mode: 0o700 });
    try {
      fs.chmodSync(storeDirectory, 0o700);
    } catch (_) {
      // Some mounted filesystems do not support chmod. Writes still use 0600.
    }
    this._load();
  }

  _load() {
    let parsed;
    try {
      parsed = JSON.parse(fs.readFileSync(this.filePath, 'utf8'));
    } catch (error) {
      if (error.code !== 'ENOENT') {
        console.warn(`[RetryStore] Ignoring unreadable retry store: ${error.message}`);
      }
      return;
    }

    if (parsed?.version !== STORE_VERSION || !Array.isArray(parsed.records)) {
      console.warn('[RetryStore] Ignoring retry store with an unsupported format');
      return;
    }

    const cutoff = this.now() - this.ttlMs;
    for (const record of parsed.records) {
      if (
        typeof record?.id !== 'string' ||
        typeof record?.remoteJid !== 'string' ||
        typeof record?.payload !== 'string' ||
        !Number.isFinite(record?.savedAt) ||
        record.savedAt < cutoff
      ) {
        continue;
      }
      this.records.set(record.id, {
        id: record.id,
        remoteJid: record.remoteJid,
        participant: typeof record.participant === 'string' ? record.participant : '',
        savedAt: record.savedAt,
        payload: record.payload
      });
    }
    this._prune();
  }

  _prune() {
    const cutoff = this.now() - this.ttlMs;
    for (const [id, record] of this.records) {
      if (record.savedAt < cutoff) {
        this.records.delete(id);
      }
    }

    if (this.records.size <= this.maxMessages) return;
    const oldestFirst = [...this.records.values()].sort((a, b) => a.savedAt - b.savedAt);
    for (const record of oldestFirst.slice(0, this.records.size - this.maxMessages)) {
      this.records.delete(record.id);
    }
  }

  async remember(key, message) {
    const id = String(key?.id || '').trim();
    const remoteJid = String(key?.remoteJid || '').trim();
    if (!id || !remoteJid || !message) return false;

    const payload = this.encodeMessage(message);
    if (typeof payload !== 'string' || !payload) {
      throw new TypeError('Retry store codec returned an invalid payload');
    }

    this.records.set(id, {
      id,
      remoteJid,
      participant: String(key?.participant || ''),
      savedAt: this.now(),
      payload
    });
    this._prune();
    await this._queuePersist();
    return true;
  }

  async getMessage(key) {
    const id = String(key?.id || '').trim();
    const remoteJid = String(key?.remoteJid || '').trim();
    if (!id || !remoteJid) return undefined;

    const record = this.records.get(id);
    if (!record || record.remoteJid !== remoteJid) return undefined;
    if (record.savedAt < this.now() - this.ttlMs) {
      this.records.delete(id);
      this._queuePersist().catch((error) => {
        console.warn(`[RetryStore] Failed to prune expired messages: ${error.message}`);
      });
      return undefined;
    }

    try {
      return this.decodeMessage(record.payload);
    } catch (error) {
      this.records.delete(id);
      console.warn(`[RetryStore] Dropping an undecodable message ${id}: ${error.message}`);
      return undefined;
    }
  }

  _queuePersist() {
    const persist = () => this._persist();
    this.writeQueue = this.writeQueue.then(persist, persist);
    return this.writeQueue;
  }

  async _persist() {
    const document = JSON.stringify({
      version: STORE_VERSION,
      records: [...this.records.values()]
    });
    const temporaryPath = `${this.filePath}.${process.pid}.${crypto.randomUUID()}.tmp`;
    try {
      await fs.promises.writeFile(temporaryPath, document, {
        encoding: 'utf8',
        mode: 0o600,
        flag: 'wx'
      });
      await fs.promises.rename(temporaryPath, this.filePath);
      try {
        await fs.promises.chmod(this.filePath, 0o600);
      } catch (_) {
        // Best effort for filesystems without POSIX permissions.
      }
    } catch (error) {
      try {
        await fs.promises.unlink(temporaryPath);
      } catch (_) {}
      throw error;
    }
  }
}

module.exports = { MessageRetryStore, RetryCounterCache };
