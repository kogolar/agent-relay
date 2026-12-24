// @ts-check
'use strict';

const { execFile, spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { promisify } = require('node:util');
const { changePath, reviewPossible } = require('./model');

const execute = promisify(execFile);
const OUTPUT_LIMIT = 16 * 1024 * 1024;
const ERROR_LIMIT = 4096;

/**
 * @typedef {{ python: string, script: string }} Runner
 * @typedef {'setting' | 'installed' | 'bundled'} RunnerSource
 * @typedef {{ script: string, version: string | null }} RunnerInstall
 * @typedef {Runner & { version: string | null, source: RunnerSource, olderInstalls: RunnerInstall[] }} LocatedRunner
 * @typedef {import('./model').JobOptions} JobOptions
 */

const RUNNER_FILE = 'orchestrator_job.py';
// The file that holds RUNNER_VERSION. A `git pull` in a symlinked install can change it alone.
const VERSION_FILE = 'runtime_state.py';

/** @param {string} home @returns {string[]} The skill installs, in the order install.sh documents them. */
function installedRunnerPaths(home = os.homedir()) {
    return [
        path.join(home, '.agents/skills/agent-relay/scripts', RUNNER_FILE),
        path.join(home, '.claude/skills/agent-relay/scripts', RUNNER_FILE),
        path.join(home, '.gemini/config/plugins/agent-relay/skills/agent-relay/scripts', RUNNER_FILE),
    ];
}

/** @param {string} script @returns {Promise<number | null>} A change stamp, or null when the runner is absent. */
async function runnerStamp(script) {
    try {
        const stat = await fs.stat(script);
        if (!stat.isFile()) return null;
        let stamp = stat.mtimeMs;
        try {
            stamp = Math.max(stamp, (await fs.stat(path.join(path.dirname(script), VERSION_FILE))).mtimeMs);
        } catch (error) {
            if (/** @type {NodeJS.ErrnoException} */ (error).code !== 'ENOENT') throw error;
        }
        return stamp;
    } catch (error) {
        const code = /** @type {NodeJS.ErrnoException} */ (error).code;
        if (code === 'ENOENT' || code === 'ENOTDIR') return null;
        throw new Error(`Check the permissions for the runner at ${script}.`, { cause: error });
    }
}

/** @param {string} value */
function parseVersion(value) {
    const match = /^(\d+)\.(\d+)\.(\d+)$/.exec(value);
    return match ? match.slice(1).map(Number) : null;
}

/**
 * Compare two runner versions. An unknown version (null) is older than all known versions,
 * because runners before 1.1.0 have no --version flag.
 * @param {string | null} a @param {string | null} b
 */
function compareVersions(a, b) {
    const left = a === null ? null : parseVersion(a);
    const right = b === null ? null : parseVersion(b);
    if (!left || !right) return (left ? 1 : 0) - (right ? 1 : 0);
    for (let i = 0; i < 3; i++) {
        if (left[i] !== right[i]) return left[i] - right[i];
    }
    return 0;
}

/** @type {Map<string, { stamp: number, version: string | null }>} */
const versionCache = new Map();

/**
 * Ask a runner for its version. Cached for each Python, script, and change stamp, because the
 * Jobs view locates the runner on each refresh.
 * @param {string} python @param {string} script @param {number} stamp @returns {Promise<string | null>}
 */
async function runnerVersion(python, script, stamp) {
    const key = `${python}\0${script}`;
    const cached = versionCache.get(key);
    if (cached && cached.stamp === stamp) return cached.version;
    let stdout;
    try {
        ({ stdout } = await execute(python, [script, '--version'], { cwd: os.homedir(), timeout: 10_000 }));
    } catch (error) {
        const failure = /** @type {NodeJS.ErrnoException & { killed?: boolean }} */ (error);
        if (failure.code === 'ENOENT') {
            throw new Error('Could not start Python. Check Relay: Python Path.', { cause: error });
        }
        // A slow start is not a version. Ask again on the next refresh.
        if (failure.killed) return null;
        // A runner before 1.1.0 exits with code 2 for the unknown flag. A broken install also fails.
        // Both count as unknown, so that they lose to a runner that reports its version.
        stdout = '';
    }
    let version = null;
    try {
        const data = JSON.parse(stdout);
        if (typeof data?.runner === 'string' && parseVersion(data.runner)) version = data.runner;
    } catch {
        // Output that is not JSON comes from a runner without the flag: the version is unknown.
    }
    versionCache.set(key, { stamp, version });
    return version;
}

/**
 * Select the runner. The Runner Path setting always wins. Otherwise the newest of the skill
 * installs and the runner bundled with the extension wins. On a tie an installed runner wins,
 * so that the terminal and the extension use the same files.
 * @param {string} python @param {string | undefined} configuredPath @param {string | undefined} bundledScript
 * @param {{ home?: string }} [options]
 * @returns {Promise<LocatedRunner>}
 */
async function locateRunner(python, configuredPath, bundledScript, { home = os.homedir() } = {}) {
    if (configuredPath) {
        if (!path.isAbsolute(configuredPath)) {
            throw new Error('Set Relay: Runner Path to an absolute path.');
        }
        const stamp = await runnerStamp(configuredPath);
        if (stamp === null) throw new Error('Relay: Runner Path does not name a runner file.');
        const version = await runnerVersion(python, configuredPath, stamp);
        return { python, script: configuredPath, version, source: 'setting', olderInstalls: [] };
    }
    /** @type {(RunnerInstall & { source: RunnerSource })[]} */
    const found = [];
    const candidates = [
        ...installedRunnerPaths(home).map(script => ({ script, source: /** @type {RunnerSource} */ ('installed') })),
        ...(bundledScript ? [{ script: bundledScript, source: /** @type {RunnerSource} */ ('bundled') }] : []),
    ];
    for (const { script, source } of candidates) {
        const stamp = await runnerStamp(script);
        if (stamp !== null) found.push({ script, source, version: await runnerVersion(python, script, stamp) });
    }
    if (!found.length) throw new Error('Install the Relay skill or set Relay: Runner Path.');
    const chosen = found.reduce((best, next) => compareVersions(next.version, best.version) > 0 ? next : best);
    const olderInstalls = found
        .filter(item => item.source === 'installed' && compareVersions(item.version, chosen.version) < 0)
        .map(({ script, version }) => ({ script, version }));
    return { python, script: chosen.script, version: chosen.version, source: chosen.source, olderInstalls };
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

/** @param {import('./model').Job} job @param {string[]} roots */
function inWorkspace(job, roots) {
    const workspace = require('./model').jobWorkspace(job);
    return workspace !== undefined && path.isAbsolute(workspace) && roots.some(root => containsPath(root, workspace));
}


const OUTSIDE_WORKSPACE = 'OUTSIDE_WORKSPACE';

function outsideWorkspace() {
    return Object.assign(new Error('The changed file is outside the open workspace.'), { code: OUTSIDE_WORKSPACE });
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
        throw outsideWorkspace();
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
        throw outsideWorkspace();
    }
    return { path: target, deleted };
}

/** @param {string} folder @returns {Promise<string | undefined>} The real path, or undefined when it is missing. */
async function realPathOrUndefined(folder) {
    try {
        return await fs.realpath(folder);
    } catch (error) {
        const code = /** @type {NodeJS.ErrnoException} */ (error).code;
        if (code === 'ENOENT' || code === 'ENOTDIR') return undefined;
        throw error;
    }
}

/**
 * Run Git in a folder. A Git failure (not a repository, bad folder) gives undefined.
 * A missing Git program is an error, because the user can fix it.
 * @param {string} cwd @param {string[]} args @returns {Promise<string | undefined>}
 */
async function gitOutput(cwd, args) {
    try {
        return (await execute('git', args, { cwd, timeout: 10_000 })).stdout;
    } catch (error) {
        if (typeof (/** @type {NodeJS.ErrnoException} */ (error)).code === 'number') return undefined;
        throw error;
    }
}

/** @param {string} cwd @returns {Promise<string | undefined>} The real path of the shared Git folder. */
async function commonGitDirectory(cwd) {
    const output = await gitOutput(cwd, ['rev-parse', '--git-common-dir']);
    return output === undefined ? undefined : realPathOrUndefined(path.resolve(cwd, output.replace(/\r?\n$/, '')));
}

/**
 * The real path of a worktree that a workflow step ran in, or undefined when it is not safe to open.
 * The worktree must be a worktree root that Git lists for the origin repository, inside
 * `<cacheDir>/worktrees/`, and the origin must be inside an open workspace folder.
 * @param {{ cwd?: unknown, origin_cwd?: unknown }} job @param {string} cacheDir @param {string[]} roots
 * @returns {Promise<string | undefined>}
 */
async function relayWorktree(job, cacheDir, roots) {
    if (typeof job?.cwd !== 'string' || typeof job.origin_cwd !== 'string' ||
        !path.isAbsolute(job.cwd) || !path.isAbsolute(job.origin_cwd)) return undefined;
    const [worktree, origin, cache] = await Promise.all([job.cwd, job.origin_cwd, cacheDir].map(realPathOrUndefined));
    if (!worktree || !origin || !cache) return undefined;
    // Git cannot run in a file. Refuse before it fails with a raw system error.
    if (!(await Promise.all([worktree, origin].map(folder => fs.stat(folder)))).every(stat => stat.isDirectory())) {
        return undefined;
    }
    const realRoots = (await Promise.all(roots.map(realPathOrUndefined))).filter(root => root !== undefined);
    if (!realRoots.some(root => containsPath(root, origin))) return undefined;
    const folder = path.join(cache, 'worktrees');
    if (worktree === folder || !containsPath(folder, worktree)) return undefined;
    const [worktreeGit, originGit] = await Promise.all([worktree, origin].map(commonGitDirectory));
    if (!worktreeGit || worktreeGit !== originGit) return undefined;
    const listing = await gitOutput(origin, ['worktree', 'list', '--porcelain']);
    if (listing === undefined) return undefined;
    const listed = await Promise.all(listing.split(/\r?\n/)
        .filter(line => line.startsWith('worktree '))
        .map(line => realPathOrUndefined(line.slice('worktree '.length))));
    return listed.includes(worktree) ? worktree : undefined;
}

/** @param {import('./model').Job} job @param {string[]} roots */
async function worktreeDestination(job, roots) {
    if (!await relayWorktree(job, path.dirname(jobsDirectory()), roots)) {
        throw new Error('Relay cannot open this worktree.');
    }
    const output = await gitOutput(job.origin_cwd, ['rev-parse', '--show-toplevel']);
    const root = output === undefined ? undefined : await realPathOrUndefined(output.replace(/\r?\n$/, ''));
    if (!root || !roots.some(folder => containsPath(folder, root))) {
        throw new Error('Open the original repository root in VS Code to apply or inspect these changes.');
    }
    return root;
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

/** @param {Partial<JobOptions>} options @param {string[]} providers @param {string | null} version @returns {string[]} */
function failureFlags(options, providers, version) {
    if (options.skipCheck || !supportsFailureOptions(version)) return [];
    const flags = [];
    if (options.failureOutput !== undefined) flags.push(options.failureOutput ? '--failure-output' : '--no-failure-output');
    if (options.diagnoseFailures && reviewPossible(options, providers)) flags.push('--diagnose-failures');
    // An older runner has no saved setting for the review, so it needs no flag to turn it off.
    if (options.diagnoseFailures === false && compareVersions(version, SAVED_REVIEW_RUNNER) >= 0) flags.push('--no-diagnose-failures');
    return flags;
}

/**
 * @param {'plan' | 'dispatch'} command @param {string} cwd @param {string[]} providers @param {string[]} verify
 * @param {Partial<JobOptions>} options @param {string | null} version The runner version, so no option goes to a runner that rejects it.
 */
function dispatchArgs(command, cwd, providers, verify, options = {}, version = null) {
    const flags = failureFlags(options, providers, version);
    if (options.worktree) flags.push('--worktree');
    if (options.skipCheck) flags.push('--skip-check', '--max-attempts', '1');
    else if (options.maxAttempts !== undefined) flags.push('--max-attempts', String(options.maxAttempts));
    if (options.maxCostUsd !== undefined) flags.push('--max-job-cost-usd', String(options.maxCostUsd));
    if (options.attemptTimeoutMinutes !== undefined) flags.push('--timeout', String(options.attemptTimeoutMinutes * 60));
    if (options.preferredModel) {
        flags.push('--preferred-model', options.preferredModel);
        if (options.preferredEffort) flags.push('--preferred-effort', options.preferredEffort);
    }
    if (options.hostProvider) {
        flags.push('--host-provider', options.hostProvider);
        if (options.hostReservePercent !== undefined) flags.push('--host-reserve-percent', String(options.hostReservePercent));
        if (options.allowUnknownHostQuota) flags.push('--allow-unknown-host-quota');
    }
    if (options.outsideAntigravity) flags.push('--outside-antigravity');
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
    return spawn(python, [script, ...args], { cwd: os.homedir(), env: runnerEnv(), ...options, shell: false });
}

// The same names as SESSION_VARIABLES in host_session.py.
const HOST_SESSION_VARIABLES = ['CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID',
    'ANTIGRAVITY_ROOT_CONVERSATION_ID', 'ANTIGRAVITY_CONVERSATION_ID'];

/**
 * The user starts these jobs. An editor that a chat opened must not link them to that chat.
 * @param {NodeJS.ProcessEnv} env
 */
function runnerEnv(env = process.env) {
    return Object.fromEntries(Object.entries(env).filter(([name]) => !HOST_SESSION_VARIABLES.includes(name)));
}

/** @param {string | null} version */
function requireWorktreeFeatures(version) {
    if (compareVersions(version, '1.11.0') < 0) {
        throw new Error('This feature needs Relay runner 1.11.0 or later. Update Relay or clear the older Relay: Runner Path setting.');
    }
}

const USAGE_RUNNER = '1.18.0';

/** @param {string | null} version */
function supportsUsage(version) {
    return compareVersions(version, USAGE_RUNNER) >= 0;
}

/** Runners before 1.14.0 reject the check output and failure review flags. */
const FAILURE_OPTIONS_RUNNER = '1.14.0';
/** The first runner with a saved failure review setting and with --no-diagnose-failures. */
const SAVED_REVIEW_RUNNER = '1.20.0';

/** @param {string | null} version */
function supportsFailureOptions(version) {
    return compareVersions(version, FAILURE_OPTIONS_RUNNER) >= 0;
}

/** Runners before 1.2.0 reject the --outside-antigravity flag on dispatch and plan. */
const OUTSIDE_ANTIGRAVITY_RUNNER = '1.2.0';

/** @param {string | null} version */
function supportsOutsideAntigravity(version) {
    return compareVersions(version, OUTSIDE_ANTIGRAVITY_RUNNER) >= 0;
}

/**
 * Run one runner command and parse its JSON result.
 * @param {Runner} runner @param {string[]} args
 * @param {{ input?: string, detached?: boolean, timeoutMs?: number }} [options]
 * @returns {Promise<{ code: number | null, data: any }>}
 */
function run(runner, args, { input, detached = false, timeoutMs = 15_000 } = {}) {
    return new Promise((resolve, reject) => {
        const child = start(runner, args, {
            detached,
            // A detached job can outlive this process, and then a write to a closed pipe would stop it.
            stdio: [input === undefined ? 'ignore' : 'pipe', 'pipe', detached ? 'ignore' : 'pipe'],
        });
        // Keep dispatch independent of the extension host. Job records hold its final state.
        if (detached) child.unref();
        /** @type {Buffer[]} */
        const chunks = [];
        let size = 0;
        let problems = '';
        child.stderr?.setEncoding('utf8').on('data', chunk => { problems = (problems + chunk).slice(-ERROR_LIMIT); });
        const timer = detached || timeoutMs === 0 ? undefined : setTimeout(() => {
            child.kill();
            reject(new Error('The runner timed out. Check the Python path and retry.'));
        }, timeoutMs);
        child.once('error', () => {
            clearTimeout(timer);
            reject(new Error('Could not start Python. Check Relay: Python Path.'));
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
            // The runner explains a rejected command in its last "Error:" line.
            const reason = problems.split('\n').filter(line => line.startsWith('Error: ')).at(-1);
            if (reason) {
                reject(new Error(reason.slice('Error: '.length)));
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
        child.once('error', () => reject(new Error('Could not start Python. Check Relay: Python Path.')));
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
    compareVersions, containsPath, inWorkspace, dispatchArgs, follow, installedRunnerPaths, jobsDirectory, locateRunner,
    OUTSIDE_WORKSPACE, parseVerifier, relayWorktree, resolveChangedFile, run, start, supportsOutsideAntigravity, worktreeDestination, requireWorktreeFeatures, supportsFailureOptions, supportsUsage,
};
