// @ts-check
'use strict';

const { execFile, spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { promisify } = require('node:util');
const { changePath } = require('./model');

const execute = promisify(execFile);
const OUTPUT_LIMIT = 16 * 1024 * 1024;

/**
 * @typedef {{ python: string, script: string }} Runner
 * @typedef {import('./model').JobOptions} JobOptions
 */

/** @param {string} python @param {string | undefined} configuredPath @returns {Promise<Runner>} */
async function locateRunner(python, configuredPath) {
    const home = os.homedir();
    const candidates = configuredPath ? [configuredPath] : [
        path.join(home, '.agents/skills/model-orchestrator/scripts/orchestrator_job.py'),
        path.join(home, '.claude/skills/model-orchestrator/scripts/orchestrator_job.py'),
        path.join(home, '.gemini/config/plugins/model-orchestrator/skills/model-orchestrator/scripts/orchestrator_job.py'),
    ];
    for (const script of candidates) {
        if (!path.isAbsolute(script)) {
            throw new Error('Set Model Orchestrator: Runner Path to an absolute path.');
        }
        try {
            if ((await fs.stat(script)).isFile()) {
                return { python, script };
            }
        } catch (error) {
            const code = /** @type {NodeJS.ErrnoException} */ (error).code;
            if (code !== 'ENOENT' && code !== 'ENOTDIR') {
                throw new Error('Check permissions for Model Orchestrator: Runner Path.', { cause: error });
            }
        }
    }
    throw new Error('Install the orchestrator or set Model Orchestrator: Runner Path.');
}

/**
 * The folder with job records. It must match get_cache_dir() in runtime_state.py.
 * @param {NodeJS.ProcessEnv} env @param {string} home
 */
function jobsDirectory(env = process.env, home = os.homedir()) {
    const override = env.AGY_ORCHESTRATOR_CACHE_DIR;
    const base = override || '~/.cache/agy-orchestrator';
    const expanded = base === '~' || base.startsWith('~/') ? path.join(home, base.slice(1)) : base;
    return path.join(path.resolve(expanded), 'jobs');
}

/** @param {string} root @param {string} candidate */
function containsPath(root, candidate) {
    const relative = path.relative(root, candidate);
    return relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative);
}

/**
 * The real path of a file that a job changed, inside the open workspace.
 * A deleted file gives the path where it was, so the caller can show the old version.
 * @param {string} cwd @param {string} entry Git porcelain entry @param {string[]} roots
 * @returns {Promise<{ path: string, deleted: boolean }>}
 */
async function resolveChangedFile(cwd, entry, roots) {
    const { stdout } = await execute('git', ['rev-parse', '--show-toplevel'], { cwd, timeout: 5000 });
    const root = await fs.realpath(stdout.replace(/\r?\n$/, ''));
    // The runner stores Git porcelain status with each path, relative to the worktree root.
    const candidate = path.resolve(root, changePath(entry));
    if (!containsPath(root, candidate) || !roots.some(folder => containsPath(folder, candidate))) {
        throw new Error('The changed file is outside the open workspace.');
    }
    let target;
    let deleted = false;
    try {
        target = await fs.realpath(candidate);
    } catch (error) {
        if (/** @type {NodeJS.ErrnoException} */ (error).code !== 'ENOENT') throw error;
        if (!entry.slice(0, 2).includes('D')) {
            throw new Error('The changed file could not be opened. Check the change in Source Control.');
        }
        try {
            target = path.join(await fs.realpath(path.dirname(candidate)), path.basename(candidate));
        } catch (parentError) {
            if (/** @type {NodeJS.ErrnoException} */ (parentError).code !== 'ENOENT') throw parentError;
            // The folder of the deleted file is gone too. Its path is still inside the checked root.
            target = candidate;
        }
        deleted = true;
    }
    if (!roots.some(folder => containsPath(folder, target)) || !containsPath(root, target)) {
        throw new Error('The changed file is outside the open workspace.');
    }
    return { path: target, deleted };
}

/** @param {string} input */
function parseVerifier(input) {
    let args;
    try {
        args = JSON.parse(input);
    } catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
    }
    if (!Array.isArray(args) || !args.every(value => typeof value === 'string' && !value.includes('\0')) ||
        !args[0]?.trim()) {
        throw new Error('Enter a JSON array with a command and its arguments, such as ["npm", "test"].');
    }
    return /** @type {string[]} */ (args);
}

/**
 * @param {'plan' | 'dispatch'} command @param {string} cwd @param {string[]} providers @param {string[]} verify
 * @param {Partial<JobOptions>} options
 */
function dispatchArgs(command, cwd, providers, verify, options = {}) {
    const flags = [];
    if (options.maxAttempts !== undefined) flags.push('--max-attempts', String(options.maxAttempts));
    if (options.maxCostUsd !== undefined) flags.push('--max-job-cost-usd', String(options.maxCostUsd));
    if (options.preferredModel) {
        flags.push('--preferred-model', options.preferredModel);
        if (options.preferredEffort) flags.push('--preferred-effort', options.preferredEffort);
    }
    return [
        command, '--task-type', options.taskType ?? 'coding', '--cwd', cwd,
        ...providers.flatMap(provider => ['--allow-provider', provider]),
        '--verify-json', JSON.stringify(verify), ...flags, '--prompt', '-',
    ];
}

/**
 * @param {Runner} runner @param {string[]} args @param {import('node:child_process').SpawnOptions} options
 * @returns {import('node:child_process').ChildProcess}
 */
function start({ python, script }, args, options) {
    return spawn(python, [script, ...args], { cwd: os.homedir(), ...options, shell: false });
}

/**
 * Run one runner command and parse its JSON result.
 * @param {Runner} runner @param {string[]} args
 * @param {{ input?: string, detached?: boolean }} [options]
 * @returns {Promise<{ code: number | null, data: any }>}
 */
function run(runner, args, { input, detached = false } = {}) {
    return new Promise((resolve, reject) => {
        const child = start(runner, args, {
            detached,
            stdio: [input === undefined ? 'ignore' : 'pipe', 'pipe', 'ignore'],
        });
        // Keep dispatch independent of the extension host. Job records hold its final state.
        if (detached) child.unref();
        /** @type {Buffer[]} */
        const chunks = [];
        let size = 0;
        const timer = detached ? undefined : setTimeout(() => {
            child.kill();
            reject(new Error('The runner timed out. Check the Python path and retry.'));
        }, 15_000);
        child.once('error', () => {
            clearTimeout(timer);
            reject(new Error('Could not start Python. Check Model Orchestrator: Python Path.'));
        });
        child.stdout?.on('data', chunk => {
            size += chunk.length;
            if (size <= OUTPUT_LIMIT) chunks.push(chunk);
        });
        child.once('close', (code, signal) => {
            clearTimeout(timer);
            if (size > OUTPUT_LIMIT) {
                reject(new Error('Runner output is too large. Inspect the job in the dashboard.'));
                return;
            }
            const output = Buffer.concat(chunks).toString('utf8').trim();
            if (output) {
                try {
                    resolve({ code, data: JSON.parse(output) });
                } catch (error) {
                    reject(new Error('The runner returned invalid JSON. Check the installed runner version.', { cause: error }));
                }
                return;
            }
            const result = signal ? `signal ${signal}` : `exit code ${code}`;
            reject(new Error(`The runner returned no result (${result}). Check the command in the terminal.`));
        });
        if (child.stdin) {
            child.stdin.on('error', error => {
                if (/** @type {NodeJS.ErrnoException} */ (error).code !== 'EPIPE') {
                    reject(new Error('Could not send the prompt to the runner.', { cause: error }));
                }
            });
            child.stdin.end(input);
        }
    });
}

/**
 * Run a runner command that prints one JSON record for each line, such as `watch <job_id>`.
 * `done` resolves when the command exits and rejects on invalid output.
 * @param {Runner} runner @param {string[]} args @param {(record: any) => void} onRecord
 * @returns {{ stop: () => void, done: Promise<{ code: number | null, signal: NodeJS.Signals | null }> }}
 */
function follow(runner, args, onRecord) {
    const child = start(runner, args, { stdio: ['ignore', 'pipe', 'ignore'] });
    const done = new Promise((resolve, reject) => {
        let buffer = '';
        /** @param {Error} error */
        function fail(error) {
            child.kill();
            reject(error);
        }
        child.once('error', () => reject(new Error('Could not start Python. Check Model Orchestrator: Python Path.')));
        child.stdout?.setEncoding('utf8');
        child.stdout?.on('data', chunk => {
            buffer += chunk;
            let end;
            while ((end = buffer.indexOf('\n')) >= 0) {
                const line = buffer.slice(0, end).trim();
                buffer = buffer.slice(end + 1);
                if (!line) continue;
                let record;
                try {
                    record = JSON.parse(line);
                } catch (error) {
                    fail(new Error('The runner returned invalid JSON. Check the installed runner version.', { cause: error }));
                    return;
                }
                try {
                    onRecord(record);
                } catch (error) {
                    fail(/** @type {Error} */ (error));
                    return;
                }
            }
            if (buffer.length > OUTPUT_LIMIT) fail(new Error('Runner output is too large. Inspect the job in the dashboard.'));
        });
        child.once('close', (code, signal) => resolve({ code, signal }));
    });
    return { stop: () => { child.kill(); }, done };
}

module.exports = {
    containsPath, dispatchArgs, follow, jobsDirectory, locateRunner, parseVerifier, resolveChangedFile, run, start,
};
