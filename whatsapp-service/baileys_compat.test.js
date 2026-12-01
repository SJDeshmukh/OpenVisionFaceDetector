const assert = require('node:assert/strict');
const test = require('node:test');

const { applyLegacyMacOSPlatform } = require('./baileys_compat');

test('maps the legacy WEB registration platform to MACOS', () => {
  const baileys = {
    proto: {
      ClientPayload: {
        UserAgent: {
          Platform: { WEB: 14, MACOS: 24 }
        }
      }
    }
  };

  assert.equal(applyLegacyMacOSPlatform(baileys), true);
  assert.equal(baileys.proto.ClientPayload.UserAgent.Platform.WEB, 24);
  assert.equal(applyLegacyMacOSPlatform(baileys), false);
});

test('fails closed when the installed Baileys platform definition is incompatible', () => {
  assert.throws(
    () => applyLegacyMacOSPlatform({ proto: {} }),
    /Unsupported Baileys user-agent platform definition/
  );
});
