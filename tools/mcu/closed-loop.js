#!/usr/bin/env node
const { readFileSync, statSync } = require('node:fs');
const { CPU, AVRIOPort, avrInstruction, portBConfig, PinState } = require('avr8js');

const CLOCK_HZ = 16000000;
const SUPPLY_V = 5;
const HIGH_V = 3;
const LOW_V = 1.5;
const MAX_STEPS = 1000000;
const MAX_EVENTS = 10000;
const MAX_SAMPLES = 1001;

function readLocal(path, maxSize) {
  const stat = statSync(path);
  if (!stat.isFile() || stat.size < 1 || stat.size > maxSize) {
    throw new Error(`Expected a nonempty regular file of at most ${maxSize} bytes`);
  }
  const content = readFileSync(path);
  if (content.length > maxSize) throw new Error('File exceeds size limit');
  return content;
}

function parseOptions(args) {
  const [designPath, firmwarePath, ...flags] = args;
  if (!designPath || !firmwarePath || flags.length % 2) {
    throw new Error('Usage: node closed-loop.js <design.json> <firmware.bin> [--steps N] [--time-ms N]');
  }
  const settings = { designPath, firmwarePath, steps: 100000, timeMs: 10 };
  const seen = new Set();
  for (let i = 0; i < flags.length; i += 2) {
    const flag = flags[i];
    const value = Number(flags[i + 1]);
    if (seen.has(flag) || !Number.isFinite(value) || value <= 0) throw new Error(`Invalid option: ${flag}`);
    seen.add(flag);
    if (flag === '--steps' && Number.isInteger(value) && value <= MAX_STEPS) settings.steps = value;
    else if (flag === '--time-ms' && value <= 1000) settings.timeMs = value;
    else throw new Error(`Invalid option: ${flag}`);
  }
  return settings;
}

function componentValue(value) {
  if (typeof value !== 'string') throw new Error('Component values must be strings');
  const match = /^(\d+(?:\.\d+)?)([pnumkM]?)$/.exec(value);
  if (!match) throw new Error('Unsupported component value');
  const multiplier = { '': 1, p: 1e-12, n: 1e-9, u: 1e-6, m: 1e-3, k: 1e3, M: 1e6 }[match[2]];
  const number = Number(match[1]) * multiplier;
  if (!Number.isFinite(number) || number <= 0) throw new Error('Component value must be positive and finite');
  return number;
}

function qualifyDesign(path) {
  const design = JSON.parse(readLocal(path, 1024 * 1024).toString('utf8'));
  if (!Array.isArray(design.components) || design.components.length !== 2) {
    throw new Error('Expected exactly R1 and C1 with no other loads');
  }
  const resistor = design.components.find(component => component && component.ref === 'R1');
  const capacitor = design.components.find(component => component && component.ref === 'C1');
  const wired = (component, expected) => component && component.pins &&
    Object.keys(component.pins).length === 2 &&
    Object.entries(expected).every(([pin, net]) => component.pins[pin] === net);
  if (!wired(resistor, { 1: 'PB0', 2: 'PB1' }) || !wired(capacitor, { 1: 'PB1', 2: 'GND' })) {
    throw new Error('Expected R1 PB0-to-PB1 and C1 PB1-to-GND with exact pin numbers');
  }
  const resistance = componentValue(resistor.value);
  const capacitance = componentValue(capacitor.value);
  const tau = resistance * capacitance;
  if (!Number.isFinite(tau) || tau < 1e-12 || tau > 1e6) throw new Error('RC time constant out of range');
  return { resistance_ohm: resistance, capacitance_f: capacitance, tau_s: tau };
}

function simulate(settings) {
  const circuit = qualifyDesign(settings.designPath);
  const binary = readLocal(settings.firmwarePath, 32768);
  if (binary.length % 2) throw new Error('Firmware must contain whole little-endian instruction words');
  const program = new Uint16Array(16384);
  for (let i = 0; i < binary.length; i += 2) program[i / 2] = binary.readUInt16LE(i);
  const cpu = new CPU(program);
  const port = new AVRIOPort(cpu, portBConfig);
  const transitions = [];
  const samples = [{ time_ms: 0, voltage_v: 0 }];
  const sampleEvery = Math.max(1, Math.ceil(settings.steps / (MAX_SAMPLES - 1)));
  let voltage = 0;
  let input = 0;
  let output = 0;
  let steps = 0;
  port.setPin(1, false);
  while (steps < settings.steps && cpu.cycles * 1000 / CLOCK_HZ < settings.timeMs && transitions.length < MAX_EVENTS) {
    const startCycles = cpu.cycles;
    avrInstruction(cpu);
    cpu.tick();
    const seconds = (cpu.cycles - startCycles) / CLOCK_HZ;
    voltage = output * SUPPLY_V + (voltage - output * SUPPLY_V) * Math.exp(-seconds / circuit.tau_s);
    const time_ms = cpu.cycles * 1000 / CLOCK_HZ;
    if ((cpu.data[portBConfig.DDR] & 2) || (cpu.data[portBConfig.PORT] & 2)) {
      throw new Error('Firmware must keep PB1 as an input without pull-up');
    }
    const nextInput = input ? (voltage > LOW_V ? 1 : 0) : (voltage >= HIGH_V ? 1 : 0);
    if (nextInput !== input) {
      input = nextInput;
      port.setPin(1, Boolean(input));
      transitions.push({ time_ms, pin: 'PB1', level: input, voltage_v: voltage });
    }
    const nextOutput = port.pinState(0) === PinState.High ? 1 : 0;
    if (nextOutput !== output && transitions.length < MAX_EVENTS) {
      output = nextOutput;
      transitions.push({ time_ms, pin: 'PB0', level: output, voltage_v: voltage });
    }
    steps++;
    if (steps % sampleEvery === 0 && samples.length < MAX_SAMPLES) samples.push({ time_ms, voltage_v: voltage });
  }
  const time_ms = cpu.cycles * 1000 / CLOCK_HZ;
  if (samples[samples.length - 1].time_ms !== time_ms) {
    if (samples.length === MAX_SAMPLES) samples.pop();
    samples.push({ time_ms, voltage_v: voltage });
  }
  return {
    target: 'avr-rc', circuit, samples, transitions, steps,
    limitations: [
      'Ideal 5 V/0 V source, R and C; PB0 high impedance is modeled as an ideal 0 V source. PB1 draws zero current, with no pull-up.',
      'PB1 hysteresis thresholds are assumed 3 V rising and 1.5 V falling, not guaranteed device specifications.',
      'The RC solution is exact between instruction boundaries; GPIO changes and threshold observations are quantized to those boundaries.',
      'Execution stops at instruction, simulated-time or transition limits; an instruction can cross the time limit. No wall-clock deadline or other peripherals are modeled.'
    ]
  };
}

try {
  console.log(JSON.stringify(simulate(parseOptions(process.argv.slice(2)))));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
