import assert from 'node:assert/strict';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { apply } from '../index.js';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
process.chdir(repoRoot);

function vlq(value) {
  const out = [value & 0x7f];
  for (let rest = Math.floor(value / 128); rest > 0; rest = Math.floor(rest / 128)) {
    out.unshift((rest & 0x7f) | 0x80);
  }
  return out;
}

function buildMidi(notes, tempo = 500000, ppq = 480) {
  const events = [];
  let sequence = 0;
  const push = (tick, order, bytes) => events.push({ tick, order, sequence: sequence++, bytes });
  push(0, 0, [0xff, 0x51, 0x03, (tempo >> 16) & 0xff, (tempo >> 8) & 0xff, tempo & 0xff]);
  push(0, 0, [0xff, 0x58, 0x04, 0x04, 0x02, 0x18, 0x08]);
  push(0, 1, [0xc0, 0x00]);
  for (const [start, duration, pitch, velocity] of notes) {
    push(start, 2, [0x90, pitch, velocity]);
    push(start + duration, 1, [0x80, pitch, 0]);
  }
  push(16 * ppq, 4, [0xff, 0x2f, 0x00]);
  events.sort((a, b) => a.tick - b.tick || a.order - b.order || a.sequence - b.sequence);
  const track = [];
  let lastTick = 0;
  for (const event of events) {
    track.push(...vlq(event.tick - lastTick), ...event.bytes);
    lastTick = event.tick;
  }
  const header = [
    0x4d, 0x54, 0x68, 0x64, 0, 0, 0, 6,
    0x00, 0x00, 0x00, 0x01,
    (ppq >> 8) & 0xff, ppq & 0xff,
  ];
  const trackHeader = [
    0x4d, 0x54, 0x72, 0x6b,
    (track.length >>> 24) & 0xff,
    (track.length >>> 16) & 0xff,
    (track.length >>> 8) & 0xff,
    track.length & 0xff,
  ];
  return Buffer.from([...header, ...trackHeader, ...track]);
}

const fixtures = path.join(repoRoot, 'test', 'fixtures');
const seedDir = path.join(fixtures, 'seed_demo');
const outDir = path.join(fixtures, '_tool-smoke-out');
await rm(seedDir, { recursive: true, force: true });
await rm(outDir, { recursive: true, force: true });
await mkdir(seedDir, { recursive: true });

const scale = [60, 62, 64, 65, 67, 69, 71, 72, 74, 76, 77, 79, 81, 83, 84, 72];
const notes = scale.map((pitch, index) => [index * 480, 480, pitch, 80 + index]);
const pieces = [];
for (const name of ['map_001', 'map_002']) {
  await writeFile(path.join(seedDir, `${name}.mid`), buildMidi(notes));
  pieces.push({
    id: name,
    midi: `${name}.mid`,
    form: 'A B',
    tempo: 120,
    meter: '4/4',
    bars: 4,
    durationSeconds: 8.0,
    noteCount: notes.length,
  });
}
await writeFile(
  path.join(seedDir, 'manifest.json'),
  JSON.stringify({
    format: 'piano-parkour-maps/v2',
    tool: 'piano_map_generate',
    params: { pitch_min: 60 },
    pieces,
  }, null, 2),
);

const registered = [];
const ctx = {
  effect(callback) {
    const cleanup = callback();
    if (typeof cleanup === 'function') registered.push({ cleanup });
  },
  tools: {
    register(tool) {
      registered.push(tool);
      return () => {};
    },
  },
  workingDirectory: {
    async ensure() {
      return process.cwd();
    },
  },
};

apply(ctx);
const tool = registered.find((entry) => entry.name === 'midi_analyze');
assert.ok(tool, 'midi_analyze was not registered');

const input = path.join('test', 'fixtures', 'seed_demo');
const payload = await tool.execute(
  { input, out_dir: path.join('test', 'fixtures', '_tool-smoke-out'), top: 2, recursive: true, brief: true },
  { agent: { id: 'test-agent' }, signal: new AbortController().signal },
);

assert.equal(payload.format, 'midi-analyze-tool/v1');
assert.equal(payload.count, 2);
assert.equal(payload.passed, 2);
assert.equal(payload.failed, 0);
assert.equal(payload.group_count, 1);
assert.equal(payload.groups[0].label, 'seed_demo · piano_map_generate');
assert.equal(payload.groups[0].ranking.length, 2);
assert.equal(payload.groups[0].total_ranked, 2);
assert.match(payload.groups[0].ranking[0].title, /^map_\d{3}$/);
assert.equal(payload.groups[0].ranking[0].report_json.endsWith('.json'), true);
assert.equal(payload.groups[0].ranking[0].report_md.endsWith('.md'), true);
assert.ok(payload.text.includes('seed_demo · piano_map_generate'));
assert.ok(payload.text.includes('报告目录:'));

const full = JSON.parse(await readFile(payload.groups[0].ranking[0].report_json, 'utf8'));
assert.equal(full.schema, 'midi-analyze-full/v1');
assert.ok(['ok', 'warn'].includes(full.status), `unexpected status ${full.status}`);
assert.ok(full.melody.available);
assert.equal(full.structure.section_source, 'manifest.form');
assert.equal(full.manifest.title_source, 'manifest.id');
assert.equal('_notes' in full, false);
assert.equal('_pitched_notes' in full, false);
assert.equal('humanReview' in full, false);
assert.equal('human_review' in full, false);

const rendered = tool.output.render({}, payload);
assert.equal(rendered[0].type, 'text');
assert.equal(rendered[0].text, payload.text);

console.log(payload.text);
if (process.env.KEEP_TEST_OUTPUT !== '1') {
  await rm(seedDir, { recursive: true, force: true });
  await rm(outDir, { recursive: true, force: true });
}
console.log('tool smoke passed');
