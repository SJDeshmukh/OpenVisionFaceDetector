const express = require('express');
const qrcode = require('qrcode');
const pino = require('pino');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { MessageRetryStore, RetryCounterCache } = require('./message_retry_store');
const { installSensitiveLogGuard } = require('./sensitive_log_guard');

installSensitiveLogGuard();

let makeWASocket;
let useMultiFileAuthState;
let DisconnectReason;
let makeCacheableSignalKeyStore;
let proto;
let Browsers;

const app = express();
app.use(express.json({ limit: '32kb' }));
let httpServer = null;
let shuttingDown = false;

const PORT = parseInt(process.env.SERVER_PORT || '8080', 10);
const SERVER_HOST = String(process.env.SERVER_HOST || '127.0.0.1').trim();
const API_KEY = String(process.env.AUTHENTICATION_API_KEY || '').trim();

const configuredSessionsDir = String(process.env.WHATSAPP_SESSIONS_DIR || '').trim();
if (configuredSessionsDir && !path.isAbsolute(configuredSessionsDir)) {
  throw new TypeError('WHATSAPP_SESSIONS_DIR must be an absolute path');
}
const SESSIONS_DIR = configuredSessionsDir || path.join(__dirname, 'sessions');
const INSTANCE_NAME_PATTERN = /^[A-Za-z0-9_-]{1,80}$/;
const RECONNECT_DELAY_MS = boundedInteger(
  process.env.WHATSAPP_RECONNECT_DELAY_MS,
  4000,
  1000,
  60_000
);

function boundedInteger(value, fallback, minimum, maximum) {
  const parsed = Number.parseInt(value, 10);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.max(minimum, Math.min(parsed, maximum));
}

const RETRY_STORE_MAX_MESSAGES = boundedInteger(
  process.env.WHATSAPP_RETRY_STORE_MAX_MESSAGES,
  2000,
  1,
  10_000
);
const RETRY_STORE_TTL_MS = boundedInteger(
  process.env.WHATSAPP_RETRY_STORE_TTL_MS,
  7 * 24 * 60 * 60 * 1000,
  60_000,
  30 * 24 * 60 * 60 * 1000
);
const REQUEST_ID_PATTERN = /^[A-Za-z0-9_.:-]{8,128}$/;

function isValidInstanceName(instanceName) {
  return typeof instanceName === 'string' && INSTANCE_NAME_PATTERN.test(instanceName);
}

function retryStoreFor(sessionPath) {
  return new MessageRetryStore({
    filePath: path.join(sessionPath, 'message-retry-store.json'),
    maxMessages: RETRY_STORE_MAX_MESSAGES,
    ttlMs: RETRY_STORE_TTL_MS,
    encodeMessage: (message) => Buffer.from(proto.Message.encode(message).finish()).toString('base64'),
    decodeMessage: (payload) => proto.Message.decode(Buffer.from(payload, 'base64'))
  });
}

fs.mkdirSync(SESSIONS_DIR, { recursive: true, mode: 0o700 });
try {
  fs.chmodSync(SESSIONS_DIR, 0o700);
} catch (_) {}

function secureSessionPath(instanceName) {
  if (!isValidInstanceName(instanceName)) {
    throw new TypeError('Invalid instance name');
  }

  const sessionsRoot = fs.realpathSync(SESSIONS_DIR);
  const sessionPath = path.resolve(SESSIONS_DIR, instanceName);
  if (path.dirname(sessionPath) !== path.resolve(SESSIONS_DIR)) {
    throw new TypeError('Invalid instance path');
  }

  try {
    fs.mkdirSync(sessionPath, { mode: 0o700 });
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
  }

  const sessionStat = fs.lstatSync(sessionPath);
  if (!sessionStat.isDirectory() || sessionStat.isSymbolicLink()) {
    throw new TypeError('Invalid instance session directory');
  }
  const resolvedSession = fs.realpathSync(sessionPath);
  if (!resolvedSession.startsWith(`${sessionsRoot}${path.sep}`)) {
    throw new TypeError('Invalid instance session path');
  }
  try {
    fs.chmodSync(sessionPath, 0o700);
  } catch (_) {}
  return sessionPath;
}

// Map avoids treating tenant-controlled instance names as object properties.
const instances = new Map();

function isLoopbackAddress(ip) {
  return ip === '127.0.0.1' || ip === '::1' || ip === '::ffff:127.0.0.1';
}

function validApiKey(candidate) {
  if (!API_KEY || typeof candidate !== 'string') return false;
  const provided = Buffer.from(candidate);
  const expected = Buffer.from(API_KEY);
  return provided.length === expected.length && crypto.timingSafeEqual(provided, expected);
}

// Auth middleware
app.use((req, res, next) => {
  if (req.path === '/' || req.path === '/health') return next();
  const key = req.headers['apikey'];
  if (validApiKey(key)) {
    return next();
  }
  // Also allow requests originating from loopback / localhost
  const ip = req.socket.remoteAddress || '';
  if (isLoopbackAddress(ip)) {
    return next();
  }
  return res.status(401).json({ error: 'Unauthorized: invalid apikey' });
});

async function getOrCreateInstance(instanceName) {
  if (!isValidInstanceName(instanceName)) {
    throw new TypeError('Invalid instance name');
  }
  if (instances.has(instanceName)) {
    return instances.get(instanceName);
  }

  const sessionPath = secureSessionPath(instanceName);

  const inst = {
    name: instanceName,
    state: 'close',
    qrBase64: null,
    qrRaw: null,
    ownerJid: null,
    sock: null,
    sessionPath: sessionPath,
    retryStore: retryStoreFor(sessionPath),
    retryCounterCache: new RetryCounterCache(),
    connectPromise: null,
    reconnectTimer: null,
    sendOperations: new Map(),
    generation: 0,
    stopped: false,
    credentialWriteQueue: Promise.resolve()
  };
  instances.set(instanceName, inst);

  await connectSocket(instanceName);
  return inst;
}

async function connectSocket(instanceName) {
  const inst = instances.get(instanceName);
  if (!inst) return;

  if (inst.connectPromise) return inst.connectPromise;
  if (inst.reconnectTimer) {
    clearTimeout(inst.reconnectTimer);
    inst.reconnectTimer = null;
  }
  inst.stopped = false;
  const generation = ++inst.generation;

  const connectOperation = (async () => {
    try {
      const { state, saveCreds } = await useMultiFileAuthState(inst.sessionPath);
      const socketLogger = pino({ level: 'silent' });

      const sock = makeWASocket({
        auth: {
          creds: state.creds,
          keys: makeCacheableSignalKeyStore(state.keys, socketLogger)
        },
        printQRInTerminal: false,
        logger: socketLogger,
        browser: Browsers?.macOS ? Browsers.macOS('Desktop') : ['Mac OS', 'Desktop', '10.15.7'],
        msgRetryCounterCache: inst.retryCounterCache,
        maxMsgRetryCount: 5,
        enableAutoSessionRecreation: true,
        enableRecentMessageCache: true,
        syncFullHistory: false,
        shouldSyncHistoryMessage: () => false,
        markOnlineOnConnect: false,
        getMessage: async (key) => {
          const message = await inst.retryStore.getMessage(key);
          if (!message) {
            console.warn(`[${instanceName}] Retry requested for unavailable message ${key?.id || 'unknown'}`);
          }
          return message;
        }
      });

      if (generation !== inst.generation || inst.stopped) {
        try { sock.end(new Error('Superseded WhatsApp connection')); } catch (_) {}
        return;
      }

      inst.sock = sock;
      inst.state = 'connecting';

      sock.ev.on('creds.update', async () => {
        if (generation !== inst.generation || inst.stopped) return;
        try {
          const persistCredentials = async () => {
            if (generation !== inst.generation || inst.stopped) return;
            await saveCreds();
          };
          inst.credentialWriteQueue = inst.credentialWriteQueue.then(
            persistCredentials,
            persistCredentials
          );
          await inst.credentialWriteQueue;
        } catch (saveError) {
          console.error(`[${instanceName}] Failed to persist WhatsApp credentials:`, saveError);
        }
      });

      sock.ev.on('messages.update', async (updates) => {
        if (generation !== inst.generation || inst.stopped) return;
        for (const { key, update } of updates || []) {
          if (typeof update?.status !== 'number') continue;
          const status = messageStatusLabel(update.status);
          const error = update.status === proto.WebMessageInfo.Status.ERROR
            ? String(update.messageStubParameters?.[0] || 'WhatsApp rejected the message')
            : '';
          try {
            const changed = await inst.retryStore.markStatus(key, update.status, status, error);
            if (changed && update.status === proto.WebMessageInfo.Status.ERROR) {
              console.error(`[${instanceName}] WhatsApp reported failed delivery for message ${key?.id || 'unknown'}: ${error}`);
            }
          } catch (statusError) {
            console.error(`[${instanceName}] Failed to persist delivery status:`, statusError);
          }
        }
      });

      sock.ev.on('connection.update', async (update) => {
        if (generation !== inst.generation || inst.stopped) return;
        const { connection, lastDisconnect, qr } = update;

        if (qr) {
          inst.qrRaw = qr;
          try {
            inst.qrBase64 = await qrcode.toDataURL(qr);
          } catch (e) {
            console.error(`[${instanceName}] QR generation error:`, e);
          }
          inst.state = 'connecting';
          console.log(`[${instanceName}] Fresh pairing QR code generated`);
        }

        if (connection === 'open') {
          inst.state = 'open';
          inst.qrBase64 = null;
          inst.qrRaw = null;
          const jid = sock.user?.id || sock.user?.jid || '';
          inst.ownerJid = jid ? jid.split(':')[0] + '@s.whatsapp.net' : null;
          console.log(`[${instanceName}] Connected successfully! Owner JID: ${inst.ownerJid}`);
        }

        if (connection === 'close') {
          const statusCode = (lastDisconnect?.error)?.output?.statusCode;
          const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
          inst.state = 'close';
          inst.sock = null;
          inst.qrBase64 = null;
          inst.qrRaw = null;
          console.log(`[${instanceName}] Connection closed (statusCode: ${statusCode}). Reconnect: ${shouldReconnect}`);

          if (statusCode === DisconnectReason.loggedOut) {
            inst.stopped = true;
            inst.generation += 1;
            try {
              fs.rmSync(inst.sessionPath, { recursive: true, force: true });
            } catch (_) {}
            inst.retryCounterCache.flushAll();
            inst.ownerJid = null;
            instances.delete(instanceName);
          } else if (shouldReconnect) {
            scheduleReconnect(instanceName, generation);
          }
        }
      });
    } catch (err) {
      console.error(`[${instanceName}] Error initializing Baileys socket:`, err);
      if (generation === inst.generation && !inst.stopped) {
        inst.state = 'close';
        inst.sock = null;
        scheduleReconnect(instanceName, generation);
      }
    }
  })();

  inst.connectPromise = connectOperation;
  try {
    return await connectOperation;
  } finally {
    if (inst.connectPromise === connectOperation) inst.connectPromise = null;
  }
}

function messageStatusLabel(statusCode) {
  const statuses = proto?.WebMessageInfo?.Status;
  if (statusCode === statuses?.ERROR) return 'failed';
  if (statusCode === statuses?.PENDING) return 'accepted';
  if (statusCode === statuses?.SERVER_ACK) return 'server_acknowledged';
  if (statusCode === statuses?.DELIVERY_ACK) return 'delivered';
  if (statusCode === statuses?.READ) return 'read';
  if (statusCode === statuses?.PLAYED) return 'played';
  return 'unknown';
}

function scheduleReconnect(instanceName, generation) {
  const inst = instances.get(instanceName);
  if (!inst || inst.stopped || generation !== inst.generation || inst.reconnectTimer) return;
  inst.reconnectTimer = setTimeout(() => {
    inst.reconnectTimer = null;
    if (instances.get(instanceName) !== inst || inst.stopped || generation !== inst.generation) return;
    connectSocket(instanceName).catch((error) => {
      console.error(`[${instanceName}] Automatic reconnect failed:`, error);
    });
  }, RECONNECT_DELAY_MS);
  if (typeof inst.reconnectTimer.unref === 'function') {
    inst.reconnectTimer.unref();
  }
}

// Routes matching Evolution API v2 contract

app.get('/', (req, res) => {
  res.json({ status: 200, message: 'Welcome to TapInX WhatsApp Gateway' });
});

app.get('/health', (req, res) => {
  const connectionCounts = { connected: 0, connecting: 0, disconnected: 0 };
  for (const inst of instances.values()) {
    if (inst.state === 'open') connectionCounts.connected += 1;
    else if (inst.state === 'connecting') connectionCounts.connecting += 1;
    else connectionCounts.disconnected += 1;
  }
  const degraded = connectionCounts.disconnected > 0;
  res.json({
    status: degraded ? 'degraded' : 'ok',
    gateway: 'ready',
    instancesCount: instances.size,
    connections: connectionCounts
  });
});

// 1. Create or ensure instance exists
app.post('/instance/create', async (req, res) => {
  const instanceName = req.body.instanceName || req.body.name;
  if (!instanceName) {
    return res.status(400).json({ error: 'instanceName is required' });
  }
  if (!isValidInstanceName(instanceName)) {
    return res.status(400).json({ error: 'Invalid instance name' });
  }
  const inst = await getOrCreateInstance(instanceName);
  res.json({
    instance: {
      instanceName: inst.name,
      status: 'created'
    }
  });
});

// 2. Connect / fetch QR code
app.get('/instance/connect/:instanceName', async (req, res) => {
  const { instanceName } = req.params;
  if (!isValidInstanceName(instanceName)) {
    return res.status(400).json({ error: 'Invalid instance name' });
  }
  const inst = await getOrCreateInstance(instanceName);

  // If disconnected or socket dead, restart connection
  if (inst.state === 'close' || !inst.sock) {
    connectSocket(instanceName);
  }

  // If already open, return connected status
  if (inst.state === 'open') {
    return res.json({
      instance: { state: 'open' },
      base64: null,
      message: 'Already connected'
    });
  }

  // If QR is already available, return it immediately
  if (inst.qrBase64) {
    return res.json({
      base64: inst.qrBase64,
      code: inst.qrRaw,
      pairingCode: null
    });
  }

  // Otherwise wait up to 7 seconds for QR event
  let elapsed = 0;
  const interval = setInterval(() => {
    elapsed += 250;
    if (inst.qrBase64 || inst.state === 'open' || elapsed >= 7000) {
      clearInterval(interval);
      if (!res.headersSent) {
        return res.json({
          base64: inst.qrBase64,
          code: inst.qrRaw,
          pairingCode: null
        });
      }
    }
  }, 250);
});

// 3. Connection state
app.get('/instance/connectionState/:instanceName', async (req, res) => {
  const { instanceName } = req.params;
  if (!isValidInstanceName(instanceName)) {
    return res.status(400).json({ error: 'Invalid instance name' });
  }
  const inst = instances.get(instanceName);
  res.json({
    instance: {
      state: inst ? inst.state : 'close'
    }
  });
});

// 4. Fetch instances (used by sync_connection_state to auto-detect owner phone number)
app.get('/instance/fetchInstances', async (req, res) => {
  const target = req.query.instanceName;
  const list = [];

  for (const [name, inst] of instances) {
    if (!target || name === target) {
      list.push({
        name: inst.name,
        connectionStatus: inst.state,
        ownerJid: inst.ownerJid
      });
    }
  }

  res.json(list);
});

// 5. Send Text Message
app.post('/message/sendText/:instanceName', async (req, res) => {
  const { instanceName } = req.params;
  const { number, text, requestId } = req.body;

  if (!isValidInstanceName(instanceName)) {
    return res.status(400).json({ error: 'Invalid instance name' });
  }

  if (!number || typeof text !== 'string' || !text.trim()) {
    return res.status(400).json({ error: 'number and text are required' });
  }
  if (text.length > 4096) {
    return res.status(400).json({ error: 'text exceeds the 4096 character limit' });
  }
  if (requestId && !REQUEST_ID_PATTERN.test(String(requestId))) {
    return res.status(400).json({ error: 'requestId must be 8-128 safe characters' });
  }

  const inst = instances.get(instanceName);
  if (!inst || inst.state !== 'open' || !inst.sock) {
    return res.status(503).json({ success: false, error: 'Instance is not connected' });
  }

  const cleanNum = String(number).replace(/\D/g, '');
  if (cleanNum.length < 7 || cleanNum.length > 15) {
    return res.status(400).json({ error: 'Invalid WhatsApp phone number' });
  }
  const jid = `${cleanNum}@s.whatsapp.net`;
  const normalizedRequestId = String(requestId || '').trim();

  try {
    const existing = normalizedRequestId
      ? inst.retryStore.getByRequestId(normalizedRequestId)
      : null;
    if (existing) {
      return res.json({
        success: true,
        status: 'SUCCESS',
        duplicate: true,
        messageId: existing.messageId,
        requestId: existing.requestId,
        deliveryStatus: existing.status,
        statusCode: existing.statusCode,
        error: existing.error,
        savedAt: existing.savedAt,
        updatedAt: existing.updatedAt
      });
    }

    let operation = normalizedRequestId ? inst.sendOperations.get(normalizedRequestId) : null;
    if (!operation) {
      operation = (async () => {
        const result = await inst.sock.sendMessage(jid, { text });
        if (!result?.key?.id || !result?.message) {
          throw new Error('WhatsApp did not return a message identifier');
        }
        await inst.retryStore.remember(result.key, result.message, {
          requestId: normalizedRequestId
        });
        console.log(`[${instanceName}] WhatsApp accepted text message ${result.key.id}`);
        return {
          success: true,
          status: 'SUCCESS',
          messageId: result.key.id,
          deliveryStatus: 'accepted'
        };
      })();
      if (normalizedRequestId) inst.sendOperations.set(normalizedRequestId, operation);
    }

    try {
      return res.json(await operation);
    } finally {
      if (normalizedRequestId && inst.sendOperations.get(normalizedRequestId) === operation) {
        inst.sendOperations.delete(normalizedRequestId);
      }
    }
  } catch (err) {
    console.error(`[${instanceName}] Failed to send WhatsApp message:`, err);
    res.status(502).json({ success: false, error: 'WhatsApp did not accept the message' });
  }
});

app.get('/message/status/:instanceName/:messageId', (req, res) => {
  const { instanceName, messageId } = req.params;
  if (!isValidInstanceName(instanceName) || !/^[A-Za-z0-9_-]{8,160}$/.test(messageId)) {
    return res.status(400).json({ error: 'Invalid instance or message identifier' });
  }
  const status = instances.get(instanceName)?.retryStore.getStatus(messageId);
  if (!status) return res.status(404).json({ error: 'Message status is unavailable' });
  return res.json({ success: true, ...status });
});

// 6. Logout / Disconnect
app.delete('/instance/logout/:instanceName', async (req, res) => {
  const { instanceName } = req.params;

  if (!isValidInstanceName(instanceName)) {
    return res.status(400).json({ error: 'Invalid instance name' });
  }
  const inst = instances.get(instanceName);

  if (inst) {
    inst.stopped = true;
    inst.generation += 1;
    if (inst.reconnectTimer) {
      clearTimeout(inst.reconnectTimer);
      inst.reconnectTimer = null;
    }
    try {
      if (inst.sock) {
        await inst.sock.logout();
      }
    } catch (e) {}
    try {
      fs.rmSync(inst.sessionPath, { recursive: true, force: true });
    } catch (e) {}
    inst.retryCounterCache.flushAll();
    instances.delete(instanceName);
  }

  res.json({ status: 'SUCCESS' });
});

function restoreExistingSessions() {
  fs.readdir(SESSIONS_DIR, (err, files) => {
    if (!err && files) {
      for (const file of files) {
        if (!isValidInstanceName(file)) {
          console.warn(`[Startup] Skipping invalid session directory name: ${file}`);
          continue;
        }
        const p = path.join(SESSIONS_DIR, file);
        try {
          const sessionStat = fs.lstatSync(p);
          if (sessionStat.isDirectory() && !sessionStat.isSymbolicLink()) {
            console.log(`[Startup] Restoring session for instance: ${file}`);
            getOrCreateInstance(file).catch((restoreError) => {
              console.error(`[Startup] Failed to restore session ${file}:`, restoreError);
            });
          }
        } catch (restoreError) {
          console.error(`[Startup] Failed to inspect session ${file}:`, restoreError);
        }
      }
    }
  });
}

async function startGateway() {
  const baileys = await import('@whiskeysockets/baileys');
  makeWASocket = baileys.default;
  ({
    useMultiFileAuthState,
    DisconnectReason,
    makeCacheableSignalKeyStore,
    proto,
    Browsers
  } = baileys);

  const publiclyBound = !['127.0.0.1', '::1', 'localhost'].includes(SERVER_HOST);
  if (publiclyBound && !API_KEY) {
    throw new Error('AUTHENTICATION_API_KEY is required when SERVER_HOST is not loopback');
  }

  restoreExistingSessions();
  httpServer = app.listen(PORT, SERVER_HOST, () => {
  console.log(`=============================================`);
  console.log(`  TapInX WhatsApp Baileys Gateway Running   `);
  console.log(`  Listen: ${SERVER_HOST}:${PORT}             `);
  console.log(`  Native Node.js gateway                    `);
  console.log(`  Session storage: ${SESSIONS_DIR}          `);
  console.log(`=============================================`);
  });
}

async function shutdownGateway(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  console.log(`[Shutdown] ${signal} received; closing WhatsApp gateway`);

  const pendingCredentialWrites = [];
  for (const inst of instances.values()) {
    inst.stopped = true;
    inst.generation += 1;
    if (inst.reconnectTimer) {
      clearTimeout(inst.reconnectTimer);
      inst.reconnectTimer = null;
    }
    if (inst.credentialWriteQueue) pendingCredentialWrites.push(inst.credentialWriteQueue);
    try {
      if (inst.sock) inst.sock.end(new Error('Gateway shutting down'));
    } catch (_) {}
  }
  await Promise.allSettled(pendingCredentialWrites);

  if (httpServer) {
    await Promise.race([
      new Promise(resolve => httpServer.close(resolve)),
      new Promise(resolve => setTimeout(resolve, 5000))
    ]);
  }
  process.exit(0);
}

process.once('SIGTERM', () => { shutdownGateway('SIGTERM'); });
process.once('SIGINT', () => { shutdownGateway('SIGINT'); });

startGateway().catch((error) => {
  console.error('[Startup] WhatsApp gateway failed:', error);
  process.exitCode = 1;
});
