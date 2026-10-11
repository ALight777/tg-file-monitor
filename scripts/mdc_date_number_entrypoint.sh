#!/bin/sh
set -eu
node <<'JS'
const fs = require('fs');
const crypto = require('crypto');
const path = '/usr/local/bin/mdc_ng_app';
const data = fs.readFileSync(path);
const hash = crypto.createHash('sha256').update(data).digest('hex');
const original = '0b6f06ef667a668e3b7e3daa25fd78d7c7dcbc86074c74fbcd3c1939a5ef0448';
const patched = '08b8571c14379e7ce95da4da983c06c3e6249b6396eaa164443846f60a83bf92';
const before = Buffer.from(String.raw`(?i)91[a-z]{0,}-?\d{3,}`);
const after = Buffer.from(String.raw`(?i)\b91[a-z]*?-?\d{3,}`);
if (hash === original) {
  const pos = data.indexOf(before);
  if (pos < 0 || data.indexOf(before, pos + 1) >= 0 || before.length !== after.length) throw new Error('Unexpected MDC parser layout');
  after.copy(data, pos);
  if (crypto.createHash('sha256').update(data).digest('hex') !== patched) throw new Error('MDC patch verification failed');
  fs.writeFileSync(path, data);
  console.log('[date-number-fix] Applied verified v1.36.0 91-prefix boundary correction');
} else if (hash === patched) {
  console.log('[date-number-fix] Already applied');
} else {
  console.warn('[date-number-fix] Different MDC build: skipped binary patch; recheck date-number parsing after upgrade');
}
JS
exec /usr/local/bin/entrypoint.sh "$@"
