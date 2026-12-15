const { execFile, spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { promisify } = require('node:util');

const execute = promisify(execFile);

const ACTIVE = new Set(['planned', 'running', 'verifying', 'retry_pending']);
const JOB_ID = /^[a-f0-9]{32}$/;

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
            if (error.code !== 'ENOENT' && error.code !== 'ENOTDIR') {
                throw new Error('Check permissions for Model Orchestrator: Runner Path.', { cause: error });
            }
        }
    }
    throw new Error('Install the orchestrator or set Model Orchestrator: Runner Path.');
}

function containsPath(root, candidate) {
    const relative = path.relative(root, candidate);
    return relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative);
}

async function resolveChangedFile(cwd, entry, roots) {
    const { stdout } = await execute('git', ['rev-parse', '--show-toplevel'], { cwd, timeout: 5000 });
    const root = await fs.realpath(stdout.replace(/\r?\n$/, ''));
    // The runner stores Git porcelain status with each path, relative to the worktree root.
    const candidate = path.resolve(root, entry.slice(3));
    if (!containsPath(root, candidate) || !roots.some(folder => containsPath(folder, candidate))) {
        throw new Error('The changed file is outside the open workspace.');
    }
    let target;
    try {
        target = await fs.realpath(candidate);
    } catch (error) {
        if (error.code !== 'ENOENT') throw error;
        throw new Error('The changed file could not be opened. Check the change in Source Control.');
    }
    if (!roots.some(folder => containsPath(folder, target)) || !containsPath(root, target)) {
        throw new Error('The changed file is outside the open workspace.');
    }
    return target;
}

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
    return args;
}

function dispatchArgs(command, cwd, providers, verify) {
    return [
        command, '--task-type', 'coding', '--cwd', cwd,
        ...providers.flatMap(provider => ['--allow-provider', provider]),
        '--verify-json', JSON.stringify(verify), '--prompt', '-',
    ];
}

function start({ python, script }, args, options) {
    return spawn(python, [script, ...args], { cwd: os.homedir(), ...options, shell: false });
}

function run(runner, args, { input, detached = false } = {}) {
    return new Promise((resolve, reject) => {
        const child = start(runner, args, {
            detached,
            stdio: [input === undefined ? 'ignore' : 'pipe', 'pipe', 'ignore'],
        });
        // Keep dispatch independent of the extension host. Job records hold its final state.
        if (detached) child.unref();
        const chunks = [];
        const limit = 16 * 1024 * 1024;
        let size = 0;
        const timer = detached ? undefined : setTimeout(() => {
            child.kill();
            reject(new Error('The runner timed out. Check the Python path and retry.'));
        }, 15_000);
        child.once('error', () => {
            clearTimeout(timer);
            reject(new Error('Could not start Python. Check Model Orchestrator: Python Path.'));
        });
        child.stdout.on('data', chunk => {
            size += chunk.length;
            if (size <= limit) chunks.push(chunk);
        });
        child.once('close', (code, signal) => {
            clearTimeout(timer);
            if (size > limit) {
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
                if (error.code !== 'EPIPE') {
                    reject(new Error('Could not send the prompt to the runner.', { cause: error }));
                }
            });
            child.stdin.end(input);
        }
    });
}

module.exports = {
    ACTIVE, JOB_ID, containsPath, dispatchArgs, locateRunner, parseVerifier, resolveChangedFile, run, start,
};
