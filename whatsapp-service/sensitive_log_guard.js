const REDACTED_SIGNAL_EVENT = '[Signal] Rotating encrypted session (cryptographic details redacted)';

function installSensitiveLogGuard(targetConsole = console) {
  if (!targetConsole || typeof targetConsole.info !== 'function') {
    throw new TypeError('A console-compatible logger is required');
  }
  if (targetConsole.__tapinxSignalLogGuardInstalled) return () => {};

  const originalInfo = targetConsole.info.bind(targetConsole);
  const replacement = (...args) => {
    // libsignal logs the entire SessionEntry object here, including ephemeral
    // private keys and ratchet state. Keep the operational event but never the
    // cryptographic material.
    if (args[0] === 'Closing session:') {
      originalInfo(REDACTED_SIGNAL_EVENT);
      return;
    }
    originalInfo(...args);
  };

  targetConsole.info = replacement;
  Object.defineProperty(targetConsole, '__tapinxSignalLogGuardInstalled', {
    value: true,
    configurable: true,
  });

  return () => {
    if (targetConsole.info === replacement) targetConsole.info = originalInfo;
    delete targetConsole.__tapinxSignalLogGuardInstalled;
  };
}

module.exports = { installSensitiveLogGuard, REDACTED_SIGNAL_EVENT };
