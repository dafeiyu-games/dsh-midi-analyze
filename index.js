import { spawn } from 'node:child_process';
import { stat } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const name = 'midi-analyze';
export const inject = ['tools', 'workingDirectory'];

const ENGINE = fileURLToPath(new URL('./lib/cli.py', import.meta.url));

function parametersSchema() {
  return {
    type: 'object',
    additionalProperties: false,
    properties: {
      input: {
        type: 'string',
        description: 'A .mid/.midi file or a directory, workspace-relative or absolute inside the session working directory.',
      },
      out_dir: {
        type: 'string',
        description: 'Report directory inside the session working directory. Default: 产出/分析/<input name>. An existing non-empty directory gets a numeric suffix unless overwrite is true.',
      },
      overwrite: {
        type: 'boolean',
        description: 'Reuse out_dir even when it is not empty. Default false.',
        default: false,
      },
      recursive: {
        type: 'boolean',
        description: 'When input is a directory, include subfolders. Default true.',
        default: true,
      },
      top: {
        type: 'integer',
        minimum: 1,
        maximum: 50,
        description: 'Ranking rows per batch group returned by the tool. Default 10; full summaries on disk keep all rows.',
        default: 10,
      },
      brief: {
        type: 'boolean',
        description: 'Shorter ranking lines in the returned text. Full reports are unchanged. Default false.',
        default: false,
      },
    },
    required: ['input'],
  };
}

function outputSchema() {
  const rankingItem = {
    type: 'object',
    additionalProperties: false,
    properties: {
      rank: { type: 'integer' },
      file: { type: 'string' },
      title: { type: 'string' },
      status: { type: 'string' },
      score: { type: 'number' },
      risks: { type: 'array', items: { type: 'string' } },
      features: { type: 'string' },
      report_json: { type: 'string' },
      report_md: { type: 'string' },
    },
    required: ['rank', 'file', 'title', 'status', 'score', 'risks', 'features', 'report_json', 'report_md'],
  };
  return {
    type: 'object',
    additionalProperties: false,
    properties: {
      format: { type: 'string' },
      input: { type: 'string' },
      out_dir: { type: 'string' },
      summary_json: { type: 'string' },
      summary_md: { type: 'string' },
      count: { type: 'integer' },
      passed: { type: 'integer' },
      failed: { type: 'integer' },
      group_count: { type: 'integer' },
      groups: {
        type: 'array',
        items: {
          type: 'object',
          additionalProperties: false,
          properties: {
            label: { type: 'string' },
            tool: { type: 'string' },
            manifest: { type: 'string' },
            count: { type: 'integer' },
            passed: { type: 'integer' },
            failed: { type: 'integer' },
            total_ranked: { type: 'integer' },
            ranking: { type: 'array', items: rankingItem },
          },
          required: ['label', 'tool', 'manifest', 'count', 'passed', 'failed', 'total_ranked', 'ranking'],
        },
      },
      failures: {
        type: 'array',
        items: {
          type: 'object',
          additionalProperties: false,
          properties: {
            file: { type: 'string' },
            relative: { type: 'string' },
            error: { type: 'string' },
            report_json: { type: 'string' },
            report_md: { type: 'string' },
          },
          required: ['file', 'relative', 'error', 'report_json', 'report_md'],
        },
      },
      text: { type: 'string' },
    },
    required: [
      'format', 'input', 'out_dir', 'summary_json', 'summary_md', 'count', 'passed',
      'failed', 'group_count', 'groups', 'failures', 'text',
    ],
  };
}

function renderResult(_args, value) {
  return [{ type: 'text', text: value.text || '' }];
}

function resolveInput(cwd, requested) {
  const target = path.resolve(cwd, requested);
  const relative = path.relative(cwd, target);
  if (path.isAbsolute(relative) || relative.startsWith('..')) {
    throw new Error('input must stay inside the session working directory');
  }
  return target;
}

function resolveInside(cwd, requested) {
  const target = path.resolve(cwd, requested);
  const relative = path.relative(cwd, target);
  if (relative === '' || relative.startsWith('..') || path.isAbsolute(relative)) {
    throw new Error('out_dir must be a subdirectory of the session working directory');
  }
  return target;
}

function unique(items) {
  return [...new Set(items.filter(Boolean))];
}

function pythonCandidates() {
  const home = os.homedir();
  const dshHome = process.env.DSH_HOME || path.join(home, '.dsh');
  const runtime = path.join(dshHome, 'dsh-runtimes', 'dsh-primary-runtime', 'dependencies', 'python');
  const candidates = [
    process.env.MIDI_ANALYZE_PYTHON,
    process.env.DSH_PYTHON,
    process.platform === 'win32' ? path.join(runtime, 'python.exe') : path.join(runtime, 'bin', 'python3'),
    process.platform === 'win32' ? path.join(runtime, 'python.exe') : path.join(runtime, 'bin', 'python'),
    'python',
    'python3',
  ];
  if (process.platform === 'win32') candidates.push('py');
  return unique(candidates);
}

function runEngine(interpreter, args, cwd, signal) {
  return new Promise((resolve, reject) => {
    const child = spawn(interpreter, [ENGINE, ...args], {
      cwd,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      signal,
      env: {
        ...process.env,
        PYTHONUTF8: '1',
        PYTHONIOENCODING: 'utf-8',
      },
    });
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (chunk) => { stdout += chunk; });
    child.stderr.on('data', (chunk) => { stderr += chunk; });
    child.on('error', (error) => reject(error));
    child.on('close', (code, signalName) => {
      if (code === 0) {
        resolve(stdout);
        return;
      }
      const message = (stderr || stdout || '').trim();
      const error = new Error(message || `MIDI engine exited with code ${code ?? 'null'}${signalName ? ` (${signalName})` : ''}`);
      error.code = code;
      error.stdout = stdout;
      error.stderr = stderr;
      reject(error);
    });
  });
}

async function runWithCandidates(args, cwd, signal) {
  let lastError = null;
  for (const interpreter of pythonCandidates()) {
    try {
      return await runEngine(interpreter, args, cwd, signal);
    } catch (error) {
      if (error && (error.name === 'AbortError' || error.code === 'ABORT_ERR')) throw error;
      lastError = error;
      const missing = error && (error.code === 'ENOENT' || error.code === 9009 || error.code === 127);
      if (!missing) break;
    }
  }
  throw new Error(
    `midi_analyze could not start its Python engine. Tried: ${pythonCandidates().join(', ')}. `
    + `Last error: ${lastError ? lastError.message : 'unknown'}`,
  );
}

function parsePayload(stdout) {
  let value;
  try {
    value = JSON.parse(stdout.trim());
  } catch (error) {
    throw new Error(`MIDI engine returned invalid JSON: ${error.message}`);
  }
  if (!value || value.format !== 'midi-analyze-tool/v1') {
    throw new Error('MIDI engine returned an unexpected payload');
  }
  return value;
}

function buildTool(ctx) {
  return {
    name: 'midi_analyze',
    description:
      'Analyze one MIDI file or a directory of MIDI files and return a compact within-group ranking: '
      + 'engineering-health score, risk flags, and key features per candidate. '
      + 'Writes complete per-file JSON/Markdown reports plus summary.json/summary.md on disk. '
      + 'Reads piano_map_generate and piano_piece_generate manifests for title and declared form; '
      + 'title falls back title -> name -> id -> filename. '
      + 'The gate fails parse errors, empty/silent content, velocity saturation (the MIDI proxy for clipping), and extreme density; '
      + 'other findings are evidence-bearing warnings. '
      + 'The 1-10 score is a heuristic engineering-health score, not a listening-quality score; no human listening step is required. '
      + 'Candidates are ranked only within their manifest/batch group; across-group scores are not directly comparable.',
    parameters: parametersSchema(),
    output: {
      schema: outputSchema(),
      render: renderResult,
    },
    timeoutMs: 300000,
    async execute(args, exec) {
      const cwd = exec.agent
        ? await ctx.workingDirectory.ensure(exec.agent, exec.signal)
        : process.cwd();
      const inputAbs = resolveInput(cwd, args.input);
      let inputInfo;
      try {
        inputInfo = await stat(inputAbs);
      } catch (error) {
        throw new Error(`input does not exist: ${inputAbs}`);
      }
      if (!inputInfo.isFile() && !inputInfo.isDirectory()) {
        throw new Error('input must be a MIDI file or a directory');
      }
      const defaultName = inputInfo.isDirectory()
        ? path.basename(inputAbs)
        : path.parse(inputAbs).name;
      const outDir = resolveInside(
        cwd,
        args.out_dir ?? path.join('产出', '分析', defaultName),
      );
      const top = Number.isInteger(args.top) ? Math.min(50, Math.max(1, args.top)) : 10;
      const engineArgs = [
        inputAbs,
        '--tool',
        '--out',
        outDir,
        '--top',
        String(top),
      ];
      if (args.overwrite) engineArgs.push('--overwrite');
      if (args.brief) engineArgs.push('--brief');
      if (args.recursive === false) engineArgs.push('--no-recursive');
      const stdout = await runWithCandidates(engineArgs, cwd, exec.signal);
      return parsePayload(stdout);
    },
  };
}

export function apply(ctx) {
  ctx.effect(() => ctx.tools.register(buildTool(ctx)));
}
