let activeDialog = null;
let dialogListener = null;
const dialogQueue = [];

const textFor = (value) => String(value ?? '').trim();

const inferTone = (message, requestedTone) => {
  if (requestedTone) return requestedTone;
  const text = textFor(message).toLowerCase();
  if (/delete|remove|wipe|permanent|disconnect|disable|logout|clear all/.test(text)) return 'danger';
  if (/success|saved|updated|connected|completed|registered|sent|approved|created/.test(text)) return 'success';
  if (/error|failed|unable|invalid|cannot|could not|not found/.test(text)) return 'error';
  return 'info';
};

const titleFor = (kind, tone, requestedTitle) => {
  if (requestedTitle) return requestedTitle;
  if (kind === 'confirm') return tone === 'danger' ? 'Please confirm' : 'Confirm action';
  if (kind === 'prompt') return 'Information required';
  if (tone === 'success') return 'Done';
  if (tone === 'error') return 'Something went wrong';
  if (tone === 'danger') return 'Important';
  return 'Please note';
};

const normalizeMessage = (message) => {
  const raw = textFor(message);
  if (/^network error$/i.test(raw)) {
    return 'We could not connect to the server. Check your connection and try again.';
  }
  if (/request failed with status code 5\d\d/i.test(raw) || /^internal server error$/i.test(raw)) {
    return 'The server could not complete this request. Please try again in a moment.';
  }
  if (/timeout|timed out/i.test(raw) && raw.length < 120) {
    return 'This request took too long. Please try again.';
  }
  const normalized = raw
    .replace(/^error\s*:\s*/i, '')
    .split('\n')
    .map((line) => line.replace(/[ \t]+/g, ' ').trim())
    .join('\n')
    .replace(/\n{3,}/g, '\n\n');
  return normalized || 'Please review this message and try again.';
};

const pumpQueue = () => {
  if (!dialogListener || activeDialog || dialogQueue.length === 0) return;
  activeDialog = dialogQueue.shift();
  dialogListener(activeDialog);
};

const enqueueDialog = (kind, message, options = {}) => new Promise((resolve) => {
  const isObj = message && typeof message === 'object' && !Array.isArray(message);
  const resolvedMessage = isObj ? (message.message ?? message.text ?? '') : message;
  const resolvedOptions = isObj ? { ...message, ...(options || {}) } : (options || {});
  const tone = inferTone(resolvedMessage, resolvedOptions.tone);
  dialogQueue.push({
    id: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
    kind,
    tone,
    title: titleFor(kind, tone, resolvedOptions.title),
    message: normalizeMessage(resolvedMessage),
    confirmLabel: resolvedOptions.confirmLabel || (kind === 'confirm' ? 'Continue' : 'OK'),
    cancelLabel: resolvedOptions.cancelLabel || 'Cancel',
    placeholder: resolvedOptions.placeholder || '',
    defaultValue: resolvedOptions.defaultValue || '',
    required: Boolean(resolvedOptions.required),
    resolve,
  });
  pumpQueue();
});

export const showAlert = (message, options) => enqueueDialog('alert', message, options);
export const confirmDialog = (message, options) => enqueueDialog('confirm', message, options);
export const promptDialog = (message, options) => enqueueDialog('prompt', message, options);

export const settleDialog = (value) => {
  if (!activeDialog) return;
  const completed = activeDialog;
  activeDialog = null;
  dialogListener?.(null);
  completed.resolve(value);
  queueMicrotask(pumpQueue);
};

export const subscribeToDialogs = (listener) => {
  dialogListener = listener;
  if (activeDialog) listener(activeDialog);
  pumpQueue();
  return () => {
    if (dialogListener === listener) dialogListener = null;
  };
};

