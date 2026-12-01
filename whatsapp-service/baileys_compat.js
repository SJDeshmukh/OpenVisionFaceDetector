'use strict';

/**
 * Baileys 6.7.24 advertises the retired WhatsApp WEB user-agent platform.
 * WhatsApp rejects that registration handshake with HTTP 405 before emitting
 * a QR code. The upstream fix uses MACOS instead; keep this small runtime shim
 * until TapInX moves to a Baileys release that contains that fix.
 */
function applyLegacyMacOSPlatform(baileys) {
  const platform = baileys?.proto?.ClientPayload?.UserAgent?.Platform;
  if (!platform || !Number.isInteger(platform.WEB) || !Number.isInteger(platform.MACOS)) {
    throw new TypeError('Unsupported Baileys user-agent platform definition');
  }
  if (platform.WEB === platform.MACOS) return false;

  platform.WEB = platform.MACOS;
  if (platform.WEB !== platform.MACOS) {
    throw new TypeError('Unable to apply the Baileys MACOS compatibility fix');
  }
  return true;
}

module.exports = { applyLegacyMacOSPlatform };
