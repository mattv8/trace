const { test } = require('node:test');
const assert = require('node:assert/strict');
const { mkdtempSync, writeFileSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { spawnSync } = require('node:child_process');

function run(target, firmware, ...args) {
  const directory = mkdtempSync(join(tmpdir(), 'trace-mcu-'));
  try {
    const path = join(directory, 'firmware.bin');
    writeFileSync(path, firmware);
    return spawnSync(process.execPath, ['cli.js', target, path, ...args], { cwd: __dirname, encoding: 'utf8' });
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test('AVR instructions drive PB0 high then low', () => {
  const result = run('avr', Buffer.from([0x20, 0x9a, 0x28, 0x9a, 0x28, 0x98, 0xff, 0xcf]), '--steps', '8');
  assert.equal(result.status, 0, result.stderr);
  const output = JSON.parse(result.stdout);
  assert.equal(output.target, 'avr');
  assert.deepEqual(output.events.map(({ pin, level }) => [pin, level]), [['PB0', 1], ['PB0', 0]]);
  assert.ok(output.events[1].time_ms > output.events[0].time_ms);
});

test('RP2040 instructions drive GPIO0 high then low', () => {
  const words = [0x4805, 0x2105, 0x6001, 0x4805, 0x2101, 0x6101, 0x6001, 0x2100, 0x6001, 0xe7fe, 0xbf00, 0xbf00];
  const firmware = Buffer.alloc(32);
  words.forEach((word, index) => firmware.writeUInt16LE(word, index * 2));
  firmware.writeUInt32LE(0x40014004, 24);
  firmware.writeUInt32LE(0xd0000010, 28);
  const result = run('rp2040', firmware, '--steps', '15');
  assert.equal(result.status, 0, result.stderr);
  const output = JSON.parse(result.stdout);
  assert.equal(output.target, 'rp2040');
  assert.deepEqual(output.events.map(({ pin, level }) => [pin, level]), [['GPIO0', 0], ['GPIO0', 1], ['GPIO0', 0]]);
  assert.ok(output.events[2].time_ms > output.events[1].time_ms);
});

test('requires an explicit firmware file and rejects invalid bounds', () => {
  const missing = spawnSync(process.execPath, ['cli.js', 'avr'], { cwd: __dirname, encoding: 'utf8' });
  assert.notEqual(missing.status, 0);
  assert.match(missing.stderr, /Usage: node cli\.js/);
  for (const [flag, value, error] of [
    ['--steps', '0', /Invalid option: --steps/],
    ['--time-ms', 'NaN', /Invalid option: --time-ms/],
    ['--steps', '1000001', /Invalid step limit/],
    ['--time-ms', '1001', /Invalid time limit/],
  ]) {
    const result = run('avr', Buffer.alloc(2), flag, value);
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, error);
  }
});

test('step and simulated-time bounds stop execution before later transitions', () => {
  const firmware = Buffer.from([0x20, 0x9a, 0x28, 0x9a, 0x28, 0x98, 0xff, 0xcf]);
  for (const args of [['--steps', '1'], ['--time-ms', '0.00001']]) {
    const result = run('avr', firmware, ...args);
    assert.equal(result.status, 0, result.stderr);
    assert.deepEqual(JSON.parse(result.stdout).events, []);
  }
});
