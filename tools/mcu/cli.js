#!/usr/bin/env node
const { readFileSync, statSync } = require('node:fs');
const { CPU, AVRIOPort, avrInstruction, portBConfig, portCConfig, portDConfig } = require('avr8js');
const { Simulator, GPIOPinState } = require('rp2040js');

const MAX_STEPS = 1000000;
const MAX_EVENTS = 10000;
const MAX_TIME_MS = 1000;

function options(args) {
  const [target, path, ...flags] = args;
  if (!['avr', 'rp2040'].includes(target) || !path || flags.length % 2) {
    throw new Error('Usage: node cli.js <avr|rp2040> <firmware.bin> [--steps N] [--time-ms N]');
  }
  const result = { target, path, steps: 100000, timeMs: 10 };
  const seen = new Set();
  for (let i = 0; i < flags.length; i += 2) {
    const [flag, raw] = flags.slice(i, i + 2);
    const value = Number(raw);
    if (seen.has(flag) || !['--steps', '--time-ms'].includes(flag) || !Number.isFinite(value) || value <= 0) {
      throw new Error(`Invalid option: ${flag}`);
    }
    seen.add(flag);
    if (flag === '--steps') {
      if (!Number.isInteger(value) || value > MAX_STEPS) throw new Error('Invalid step limit');
      result.steps = value;
    } else {
      if (value > MAX_TIME_MS) throw new Error('Invalid time limit');
      result.timeMs = value;
    }
  }
  return result;
}

function loadFirmware(path, maxBytes) {
  const stat = statSync(path);
  if (!stat.isFile() || stat.size === 0 || stat.size > maxBytes || stat.size % 2) {
    throw new Error(`Firmware must be a nonempty, even-length regular binary file, at most ${maxBytes} bytes`);
  }
  return readFileSync(path);
}

function avr(settings) {
  const bytes = loadFirmware(settings.path, 32768);
  const program = new Uint16Array(16384);
  for (let i = 0; i < bytes.length; i += 2) program[i / 2] = bytes.readUInt16LE(i);
  const cpu = new CPU(program);
  const events = [];
  const clockHz = 16000000;
  for (const [name, config] of [['B', portBConfig], ['C', portCConfig], ['D', portDConfig]]) {
    const port = new AVRIOPort(cpu, config);
    port.addListener((value, previous) => {
      for (let bit = 0; bit < 8; bit++) {
        if (events.length < MAX_EVENTS && ((value ^ previous) & (1 << bit)) && (cpu.data[config.DDR] & (1 << bit))) {
          events.push({ time_ms: cpu.cycles * 1000 / clockHz, pin: `P${name}${bit}`, level: (value >> bit) & 1 });
        }
      }
    });
  }
  for (let step = 0; step < settings.steps && cpu.cycles * 1000 / clockHz < settings.timeMs && events.length < MAX_EVENTS; step++) {
    avrInstruction(cpu);
    cpu.tick();
  }
  return { target: 'avr', events, limitations: [
    'ATmega328P instruction core at fixed 16 MHz; raw little-endian flash image starts at address 0.',
    'Only GPIO ports B, C and D are modeled; no timers, UART, external circuits or electrical behavior.',
    'Events report changed output latch levels, not initial output configuration. Execution stops at the first step, simulated-time, or event limit; individual instructions can cross the time limit.'
  ] };
}

function rp2040(settings) {
  const simulator = new Simulator();
  const { rp2040: chip, clock } = simulator;
  const bytes = loadFirmware(settings.path, chip.flash.length);
  chip.flash.set(bytes);
  chip.core.PC = 0x10000000;
  const events = [];
  for (const pin of chip.gpio) {
    pin.addListener(state => {
      if ((state === GPIOPinState.Low || state === GPIOPinState.High) && events.length < MAX_EVENTS) {
        events.push({ time_ms: clock.nanos / 1000000, pin: `GPIO${pin.index}`, level: state });
      }
    });
  }
  for (let step = 0; step < settings.steps && clock.nanos / 1000000 < settings.timeMs && events.length < MAX_EVENTS; step++) {
    if (chip.core.waiting) break;
    const cycles = chip.core.executeInstruction();
    clock.tick(cycles * 1e9 / chip.clkSys);
  }
  return { target: 'rp2040', events, limitations: [
    'Raw little-endian code is loaded at 0x10000000 and executed directly; boot ROM, UF2 and reset vectors are not loaded.',
    'GPIO output states are emulator observations, not an electrical simulation; peripheral support is limited by rp2040js.',
    'Execution stops on core wait or the first step, simulated-time, or event limit; individual instructions can cross the time limit.'
  ] };
}

try {
  const settings = options(process.argv.slice(2));
  console.log(JSON.stringify(settings.target === 'avr' ? avr(settings) : rp2040(settings)));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
