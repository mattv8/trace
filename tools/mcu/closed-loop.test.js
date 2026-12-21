const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync, mkdtempSync, writeFileSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { spawnSync } = require('node:child_process');

const fixture = JSON.parse(readFileSync(join(__dirname, 'fixtures/design.json')));
// sbi DDRB,0; sbi PORTB,0; sbis PINB,1; rjmp -2; cbi PORTB,0; rjmp -1
const firmware = Buffer.from([0x20, 0x9a, 0x28, 0x9a, 0x19, 0x9b, 0xfe, 0xcf, 0x28, 0x98, 0xff, 0xcf]);

function run(design, args = [], program = firmware) {
  const dir = mkdtempSync(join(tmpdir(), 'trace-rc-'));
  try {
    const designPath = join(dir, 'design.json');
    const binaryPath = join(dir, 'firmware.bin');
    writeFileSync(designPath, JSON.stringify(design));
    writeFileSync(binaryPath, program);
    return spawnSync(process.execPath, ['closed-loop.js', designPath, binaryPath, ...args], { cwd: __dirname, encoding: 'utf8' });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test('actual AVR input polling waits for RC threshold before switching PB0', () => {
  const slow = structuredClone(fixture);
  slow.components[0].value = '2000';
  const results = [fixture, slow].map(design => {
    const result = run(design, ['--steps', '20000', '--time-ms', '1']);
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout);
  });
  const crossingTimes = results.map(output => {
    const rise = output.transitions.find(event => event.pin === 'PB0' && event.level === 1);
    const crossing = output.transitions.find(event => event.pin === 'PB1' && event.level === 1);
    const fall = output.transitions.find(event => event.pin === 'PB0' && event.level === 0 && event.time_ms > rise.time_ms);
    const inputFall = output.transitions.find(event => event.pin === 'PB1' && event.level === 0);
    assert.ok(rise && crossing && fall);
    assert.ok(rise.time_ms < crossing.time_ms && crossing.time_ms < fall.time_ms);
    assert.ok(crossing.voltage_v >= 3 && crossing.voltage_v < 3.02);
    assert.ok(inputFall && inputFall.time_ms > fall.time_ms && inputFall.voltage_v <= 1.5);
    assert.ok(output.samples.some(sample => sample.voltage_v > 0));
    return crossing.time_ms - rise.time_ms;
  });
  assert.ok(Math.abs(crossingTimes[0] - 0.1 * Math.log(2.5)) < 0.001);
  assert.ok(Math.abs(crossingTimes[1] / crossingTimes[0] - 2) < 0.03);
});

test('rejects wrong wiring, extra loads, invalid values and invalid limits', () => {
  const wrong = structuredClone(fixture);
  wrong.components[1].pins['2'] = 'PB0';
  const extra = structuredClone(fixture);
  extra.components.push({ ref: 'R2', value: '1000', pins: { 1: 'PB1', 2: 'GND' } });
  const invalid = structuredClone(fixture);
  invalid.components[0].value = '0';
  for (const design of [wrong, extra, invalid]) assert.notEqual(run(design).status, 0);
  assert.notEqual(run(fixture, ['--steps', '0']).status, 0);
  assert.notEqual(run(fixture, ['--time-ms', '1001']).status, 0);
  assert.notEqual(run(fixture, [], Buffer.from([0x21, 0x9a, 0xff, 0xcf])).status, 0);
});

test('bounds instruction count and returns deterministic voltage samples', () => {
  const args = ['--steps', '50'];
  const first = run(fixture, args);
  assert.equal(first.status, 0, first.stderr);
  assert.equal(first.stdout, run(fixture, args).stdout);
  const output = JSON.parse(first.stdout);
  assert.equal(output.steps, 50);
  assert.ok(output.samples.length <= 1001);
  assert.ok(output.samples.at(-1).time_ms > 0);
});
