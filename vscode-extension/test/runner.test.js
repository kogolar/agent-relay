const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');

test('dispatch sends the prompt on stdin and keeps verifier arguments literal', async () => {
    const { dispatchArgs, run } = require('../runner');
    const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'orchestrator-test-'));
    try {
        const script = path.join(folder, 'runner.py');
        await fs.writeFile(script, 'import json, sys\nprint(json.dumps([sys.argv[1:], sys.stdin.read()]))\n');
        const prompt = 'Keep --flags, quotes and $(literal) intact.';
        const verify = ['python3', 'check me.py', '$(literal)'];
        const args = dispatchArgs('dispatch', folder, ['codex'], verify);
        // run() unrefs a detached child. Node 20 then has no active handle and cancels the test file,
        // so hold one for the test. The VS Code extension host always keeps its event loop alive.
        const keepAlive = setInterval(() => {}, 1_000);
        let result;
        try {
            result = await run({ python: 'python3', script }, args, { input: prompt, detached: true });
        } finally {
            clearInterval(keepAlive);
        }
        assert.equal(result.code, 0);
        assert.deepEqual(result.data, [args, prompt]);
        assert.equal(args[args.indexOf('--verify-json') + 1], JSON.stringify(verify));
        assert.deepEqual(args.slice(-2), ['--prompt', '-']);
    } finally {
        await fs.rm(folder, { recursive: true, force: true });
    }
});

test('rejects invalid verifier input', () => {
    const { parseVerifier } = require('../runner');
    assert.deepEqual(parseVerifier('["npm", "test"]'), ['npm', 'test']);
    for (const invalid of ['npm test', '[]', '[""]', '[1]', '["npm", null]', '["npm","\\u0000"]']) {
        assert.throws(() => parseVerifier(invalid), /JSON array/);
    }
});

test('checks workspace containment on path boundaries', () => {
    const { containsPath } = require('../runner');
    assert.ok(containsPath('/workspace', '/workspace'));
    assert.ok(containsPath('/workspace', '/workspace/file'));
    assert.ok(!containsPath('/workspace', '/workspace-other/file'));
    assert.ok(!containsPath('/workspace', '/workspace/../outside'));
});

test('returns the result of an unsuccessful job and rejects malformed output', async () => {
    const { run } = require('../runner');
    const valid = await run({ python: 'python3', script: '-c' }, [
        'import sys; print(\'{"status":"cancelled"}\'); sys.exit(130)',
    ]);
    assert.deepEqual(valid, { code: 130, data: { status: 'cancelled' } });
    await assert.rejects(run({ python: 'python3', script: '-c' }, [
        "print('not JSON')",
    ]), /invalid JSON/);
});

test('resolves recorded Git paths from the worktree root and rejects paths outside the open folder', async () => {
    const { execFileSync } = require('node:child_process');
    const { resolveChangedFile } = require('../runner');
    const temporary = await fs.mkdtemp(path.join(os.tmpdir(), 'orchestrator-files-'));
    try {
        const root = await fs.realpath(temporary);
        execFileSync('git', ['init', '-q', root]);
        const cwd = path.join(root, 'nested');
        await fs.mkdir(cwd);
        const changed = path.join(cwd, 'file name.txt');
        await fs.writeFile(changed, 'content');
        await fs.writeFile(path.join(root, 'outside.txt'), 'content');
        await fs.symlink('../outside.txt', path.join(cwd, 'link.txt'));
        assert.deepEqual(await resolveChangedFile(cwd, '?? nested/file name.txt', [cwd]), { path: changed, deleted: false });
        assert.deepEqual(await resolveChangedFile(cwd, 'R  nested/old.txt -> nested/file name.txt', [cwd]),
            { path: changed, deleted: false });
        assert.deepEqual(await resolveChangedFile(cwd, ' D nested/gone.txt', [cwd]),
            { path: path.join(cwd, 'gone.txt'), deleted: true });
        assert.deepEqual(await resolveChangedFile(cwd, ' D nested/gone/dir/file.txt', [cwd]),
            { path: path.join(cwd, 'gone/dir/file.txt'), deleted: true });
        await assert.rejects(resolveChangedFile(cwd, ' M nested/missing.txt', [cwd]), /could not be opened/);
        for (const entry of [' D outside-gone.txt', '?? outside.txt', '?? nested/link.txt']) {
            await assert.rejects(resolveChangedFile(cwd, entry, [cwd]), { code: 'OUTSIDE_WORKSPACE' });
        }
    } finally {
        await fs.rm(temporary, { recursive: true, force: true });
    }
});

test('adds job options as runner flags before the prompt', () => {
    const { dispatchArgs } = require('../runner');
    assert.deepEqual(dispatchArgs('plan', '/w', ['claude'], ['make']), [
        'plan', '--task-type', 'coding', '--cwd', '/w', '--allow-provider', 'claude', '--verify-json', '["make"]',
        '--prompt', '-',
    ]);
    const args = dispatchArgs('dispatch', '/w', ['claude', 'gemini'], ['make'], {
        taskType: 'review', maxAttempts: 1, maxCostUsd: 2.5, preferredModel: 'claude-opus-5-6', preferredEffort: 'max',
    });
    assert.deepEqual(args, [
        'dispatch', '--task-type', 'review', '--cwd', '/w', '--allow-provider', 'claude', '--allow-provider', 'gemini',
        '--verify-json', '["make"]', '--max-attempts', '1', '--max-job-cost-usd', '2.5',
        '--preferred-model', 'claude-opus-5-6', '--preferred-effort', 'max', '--prompt', '-',
    ]);
    assert.ok(!dispatchArgs('plan', '/w', ['claude'], ['make'], { preferredEffort: 'max' }).includes('--preferred-effort'));
});

test('sends the failure options only when the runner and the job support them', () => {
    const { dispatchArgs } = require('../runner');
    const flags = (options, version = '1.20.0', providers = ['claude', 'codex']) =>
        dispatchArgs('dispatch', '/w', providers, ['make'], { taskType: 'coding', maxAttempts: 3, ...options }, version)
            .filter(arg => /failure/.test(arg));
    assert.deepEqual(flags({}), []);
    assert.deepEqual(flags({ failureOutput: true, diagnoseFailures: true }), ['--failure-output', '--diagnose-failures']);
    assert.deepEqual(flags({ failureOutput: false, diagnoseFailures: false }), ['--no-failure-output', '--no-diagnose-failures']);
    // Runner 1.14.0 has the options. Only 1.20.0 can turn a saved review off.
    assert.deepEqual(flags({ failureOutput: false, diagnoseFailures: true }, '1.14.0'), ['--no-failure-output', '--diagnose-failures']);
    assert.deepEqual(flags({ failureOutput: false, diagnoseFailures: false }, '1.19.0'), ['--no-failure-output']);
    for (const version of ['1.13.9', null]) assert.deepEqual(flags({ failureOutput: false, diagnoseFailures: true }, version), []);
    // The runner rejects a review without three attempts and two providers.
    for (const maxAttempts of [undefined, 1, 2]) assert.deepEqual(flags({ maxAttempts, diagnoseFailures: true }), []);
    assert.deepEqual(flags({ diagnoseFailures: true }, '1.20.0', ['claude']), []);
    assert.deepEqual(flags({ failureOutput: false, diagnoseFailures: true, skipCheck: true }), []);
});

test('sends the attempt timeout to the runner in seconds', () => {
    const { dispatchArgs } = require('../runner');
    const args = dispatchArgs('dispatch', '/w', ['claude'], ['make'], { taskType: 'coding', attemptTimeoutMinutes: 180 });
    assert.deepEqual(args.slice(args.indexOf('--timeout'), args.indexOf('--timeout') + 2), ['--timeout', '10800']);
    assert.ok(!dispatchArgs('dispatch', '/w', ['claude'], ['make'], { taskType: 'coding' }).includes('--timeout'),
        'without the setting, the runner keeps the dashboard setting or its default');
});

test('adds the host provider and its reserve as runner flags', () => {
    const { dispatchArgs } = require('../runner');
    assert.deepEqual(dispatchArgs('plan', '/w', ['codex'], ['make'], {
        taskType: 'coding', hostProvider: 'claude', hostReservePercent: 30, allowUnknownHostQuota: true,
    }), [
        'plan', '--task-type', 'coding', '--cwd', '/w', '--allow-provider', 'codex', '--verify-json', '["make"]',
        '--host-provider', 'claude', '--host-reserve-percent', '30', '--allow-unknown-host-quota', '--prompt', '-',
    ]);
    const plain = dispatchArgs('plan', '/w', ['codex'], ['make'], { taskType: 'coding', hostReservePercent: 30 });
    assert.ok(!plain.some(flag => flag.startsWith('--host') || flag === '--allow-unknown-host-quota'),
        'the runner rejects reserve flags without a host provider');
    const saved = dispatchArgs('plan', '/w', ['codex'], ['make'], { taskType: 'coding', hostProvider: 'claude' });
    assert.ok(saved.includes('--host-provider') && !saved.includes('--host-reserve-percent'),
        'without an extension reserve, the runner keeps the saved reserve or its default');
});

test('marks a caller outside Antigravity only for runners that know the flag', () => {
    const { dispatchArgs, supportsOutsideAntigravity } = require('../runner');
    const args = dispatchArgs('dispatch', '/w', ['gemini'], ['make'], {
        taskType: 'coding', hostProvider: 'gemini', outsideAntigravity: true,
    });
    assert.deepEqual(args.slice(-5), ['--host-provider', 'gemini', '--outside-antigravity', '--prompt', '-']);
    // A host can also come from the dashboard settings or the environment, so the flag does not need a host here.
    assert.ok(dispatchArgs('plan', '/w', ['gemini'], ['make'], { taskType: 'coding', outsideAntigravity: true })
        .includes('--outside-antigravity'));
    assert.ok(!dispatchArgs('plan', '/w', ['gemini'], ['make'], { taskType: 'coding' }).includes('--outside-antigravity'));
    assert.ok(supportsOutsideAntigravity('1.2.0'));
    assert.ok(supportsOutsideAntigravity('2.0.0'));
    assert.ok(!supportsOutsideAntigravity('1.1.0'), 'an older runner exits with an error for an unknown flag');
    assert.ok(!supportsOutsideAntigravity(null));
});

test('follows a stream of JSON records and rejects malformed lines', async () => {
    const { follow } = require('../runner');
    const records = [];
    const runner = { python: 'python3', script: '-c' };
    const ok = follow(runner, ['import json\nfor i in range(3): print(json.dumps({"n": i}), flush=True)'],
        record => records.push(record.n));
    assert.deepEqual(await ok.done, { code: 0, signal: null });
    assert.deepEqual(records, [0, 1, 2]);
    await assert.rejects(follow(runner, ["print('{\"n\": 1}'); print('oops')"], () => {}).done, /invalid JSON/);
    await assert.rejects(follow(runner, ["print('{}')"], () => { throw new Error('wrong job'); }).done, /wrong job/);
    const stopped = follow(runner, ['import time; time.sleep(30)'], () => {});
    stopped.stop();
    assert.equal((await stopped.done).signal, 'SIGTERM');
});

test('finds the job folder the same way as the runner', () => {
    const { jobsDirectory } = require('../runner');
    assert.equal(jobsDirectory({}, '/home/user'), '/home/user/.cache/agy-orchestrator/jobs');
    assert.equal(jobsDirectory({ AGY_ORCHESTRATOR_CACHE_DIR: '~/cache' }, '/home/user'), '/home/user/cache/jobs');
    assert.equal(jobsDirectory({ AGY_ORCHESTRATOR_CACHE_DIR: '/tmp/c/../d' }, '/home/user'), '/tmp/d/jobs');
});

/** Write a fake runner that reports `version`, or exits 2 like a runner before 1.1.0 when version is null. */
async function fakeRunner(script, version) {
    await fs.mkdir(path.dirname(script), { recursive: true });
    const body = version === null
        ? 'import sys\nsys.exit(2)\n'
        : `import json\nprint(json.dumps({"runner": ${JSON.stringify(version)}, "cache_format": 1}))\n`;
    await fs.writeFile(script, body);
}

async function withHome(callback) {
    const home = await fs.mkdtemp(path.join(os.tmpdir(), 'orchestrator-home-'));
    try {
        const { installedRunnerPaths } = require('../runner');
        const [agents, claude] = installedRunnerPaths(home);
        await callback({ home, agents, claude, bundled: path.join(home, 'extension/bundled-runner/orchestrator_job.py') });
    } finally {
        await fs.rm(home, { recursive: true, force: true });
    }
}

test('compares runner versions and puts unknown versions first', () => {
    const { compareVersions } = require('../runner');
    assert.ok(compareVersions('1.10.0', '1.9.9') > 0);
    assert.ok(compareVersions('1.1.0', '1.1.1') < 0);
    assert.equal(compareVersions('1.1.0', '1.1.0'), 0);
    assert.ok(compareVersions(null, '0.0.1') < 0);
    assert.equal(compareVersions(null, null), 0);
});

test('uses the newest runner and reports older skill installs', () => withHome(async ({ home, claude, bundled }) => {
    const { locateRunner } = require('../runner');
    await fakeRunner(claude, '1.0.5');
    await fakeRunner(bundled, '1.2.0');
    const runner = await locateRunner('python3', undefined, bundled, { home });
    assert.equal(runner.script, bundled);
    assert.equal(runner.source, 'bundled');
    assert.equal(runner.version, '1.2.0');
    assert.deepEqual(runner.olderInstalls, [{ script: claude, version: '1.0.5' }]);
}));

test('prefers an installed runner when it is as new as the bundled one', () => withHome(async ({ home, agents, bundled }) => {
    const { locateRunner } = require('../runner');
    await fakeRunner(agents, '1.2.0');
    await fakeRunner(bundled, '1.2.0');
    const runner = await locateRunner('python3', undefined, bundled, { home });
    assert.equal(runner.script, agents);
    assert.equal(runner.source, 'installed');
    assert.deepEqual(runner.olderInstalls, []);
}));

test('a runner without a version or a broken install loses to a runner with a version', () => withHome(async ({ home, agents, claude, bundled }) => {
    const { locateRunner } = require('../runner');
    await fakeRunner(agents, null);
    await fs.mkdir(path.dirname(claude), { recursive: true });
    await fs.writeFile(claude, 'raise SystemExit("broken")\n');
    await fakeRunner(bundled, '1.1.0');
    const runner = await locateRunner('python3', undefined, bundled, { home });
    assert.equal(runner.script, bundled);
    assert.deepEqual(runner.olderInstalls, [{ script: agents, version: null }, { script: claude, version: null }]);
}));

test('the Runner Path setting wins over a newer runner', () => withHome(async ({ home, claude, bundled }) => {
    const { locateRunner } = require('../runner');
    await fakeRunner(claude, '1.0.0');
    await fakeRunner(bundled, '9.0.0');
    const runner = await locateRunner('python3', claude, bundled, { home });
    assert.equal(runner.script, claude);
    assert.equal(runner.source, 'setting');
    await assert.rejects(locateRunner('python3', 'relative/orchestrator_job.py', bundled, { home }), /absolute path/);
    await assert.rejects(locateRunner('python3', path.join(home, 'missing.py'), bundled, { home }), /does not name a runner/);
}));

test('reports a missing runner and a missing Python', () => withHome(async ({ home, bundled }) => {
    const { locateRunner } = require('../runner');
    await assert.rejects(locateRunner('python3', undefined, bundled, { home }), /Install the Relay skill/);
    await fakeRunner(bundled, '1.1.0');
    await assert.rejects(locateRunner(path.join(home, 'no-python'), undefined, bundled, { home }), /Could not start Python/);
}));

test('asks the runner again after its version file changes', () => withHome(async ({ home, claude }) => {
    const { locateRunner } = require('../runner');
    await fakeRunner(claude, '1.1.0');
    assert.equal((await locateRunner('python3', undefined, undefined, { home })).version, '1.1.0');
    await fakeRunner(claude, '1.3.0');
    const later = new Date(Date.now() + 5000);
    await fs.writeFile(path.join(path.dirname(claude), 'runtime_state.py'), '');
    await fs.utimes(path.join(path.dirname(claude), 'runtime_state.py'), later, later);
    assert.equal((await locateRunner('python3', undefined, undefined, { home })).version, '1.3.0');
}));

async function withRelayWorktree(body) {
    const { execFileSync } = require('node:child_process');
    const temporary = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'orchestrator-worktree-')));
    const git = (cwd, ...args) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@t', ...args], { cwd, stdio: 'pipe' });
    try {
        const origin = path.join(temporary, 'workspace');
        const cache = path.join(temporary, 'cache');
        await fs.mkdir(origin);
        await fs.mkdir(path.join(cache, 'worktrees'), { recursive: true });
        git(origin, 'init', '-q');
        await fs.writeFile(path.join(origin, 'a.txt'), 'a');
        git(origin, 'add', '.');
        git(origin, 'commit', '-q', '-m', 'first');
        const worktree = path.join(cache, 'worktrees', 'step-1');
        git(origin, 'worktree', 'add', '-q', '--detach', worktree);
        await body({ temporary, origin, cache, worktree, git });
    } finally {
        await fs.rm(temporary, { recursive: true, force: true });
    }
}

test('relayWorktree accepts a cache worktree of the same repository', () => withRelayWorktree(async ({ origin, cache, worktree }) => {
    const { relayWorktree } = require('../runner');
    const job = { cwd: worktree, origin_cwd: origin };
    assert.equal(await relayWorktree(job, cache, [origin]), worktree);
    // A cache folder or workspace root that is a symbolic link resolves to the same real paths.
    const link = path.join(path.dirname(cache), 'cache-link');
    await fs.symlink(cache, link);
    assert.equal(await relayWorktree({ cwd: path.join(link, 'worktrees', 'step-1'), origin_cwd: origin }, link, [origin]), worktree);
}));

test('relayWorktree rejects a forged cwd', () => withRelayWorktree(async ({ temporary, origin, cache, worktree, git }) => {
    const { relayWorktree } = require('../runner');
    const elsewhere = path.join(temporary, 'elsewhere');
    git(origin, 'worktree', 'add', '-q', '--detach', elsewhere);
    assert.equal(await relayWorktree({ cwd: elsewhere, origin_cwd: origin }, cache, [origin]), undefined);
    assert.equal(await relayWorktree({ cwd: origin, origin_cwd: origin }, cache, [origin]), undefined);
    assert.equal(await relayWorktree({ cwd: path.join(cache, 'worktrees'), origin_cwd: origin }, cache, [origin]), undefined);
    assert.equal(await relayWorktree({ cwd: path.join(cache, 'worktrees', 'missing'), origin_cwd: origin }, cache, [origin]), undefined);
    assert.equal(await relayWorktree({ cwd: 'worktrees/step-1', origin_cwd: origin }, cache, [origin]), undefined);
    assert.equal(await relayWorktree({ cwd: worktree }, cache, [origin]), undefined);
    assert.equal(await relayWorktree({ cwd: worktree, origin_cwd: origin }, cache, [path.join(temporary, 'other')]), undefined);
}));

test('relayWorktree rejects a symbolic link out of the cache', () => withRelayWorktree(async ({ temporary, origin, cache }) => {
    const { relayWorktree } = require('../runner');
    const outside = path.join(temporary, 'outside');
    await fs.mkdir(outside);
    const link = path.join(cache, 'worktrees', 'escape');
    await fs.symlink(origin, link);
    assert.equal(await relayWorktree({ cwd: link, origin_cwd: origin }, cache, [origin]), undefined);
    const toOutside = path.join(cache, 'worktrees', 'outside');
    await fs.symlink(outside, toOutside);
    assert.equal(await relayWorktree({ cwd: toOutside, origin_cwd: origin }, cache, [origin]), undefined);
}));

test('relayWorktree rejects another repository', () => withRelayWorktree(async ({ temporary, origin, cache, worktree, git }) => {
    const { relayWorktree } = require('../runner');
    const other = path.join(temporary, 'other-repo');
    await fs.mkdir(other);
    git(other, 'init', '-q');
    await fs.writeFile(path.join(other, 'b.txt'), 'b');
    git(other, 'add', '.');
    git(other, 'commit', '-q', '-m', 'other');
    const foreign = path.join(cache, 'worktrees', 'foreign');
    git(other, 'worktree', 'add', '-q', '--detach', foreign);
    assert.equal(await relayWorktree({ cwd: foreign, origin_cwd: origin }, cache, [origin]), undefined);
    // A folder with a copied .git file has the same Git folder, but Git does not list it as a worktree.
    const copy = path.join(cache, 'worktrees', 'copy');
    await fs.mkdir(copy);
    await fs.copyFile(path.join(worktree, '.git'), path.join(copy, '.git'));
    assert.equal(await relayWorktree({ cwd: copy, origin_cwd: origin }, cache, [origin]), undefined);
}));

test('relayWorktree rejects a subfolder of a worktree', () => withRelayWorktree(async ({ origin, cache, worktree }) => {
    const { relayWorktree } = require('../runner');
    await fs.mkdir(path.join(worktree, 'src'));
    assert.equal(await relayWorktree({ cwd: path.join(worktree, 'src'), origin_cwd: origin }, cache, [origin]), undefined);
}));

test('relayWorktree rejects a regular file in place of a folder', () => withRelayWorktree(async ({ origin, cache }) => {
    const { relayWorktree } = require('../runner');
    const file = path.join(cache, 'worktrees', 'file');
    await fs.writeFile(file, 'not a folder');
    assert.equal(await relayWorktree({ cwd: file, origin_cwd: origin }, cache, [origin]), undefined);
    assert.equal(await relayWorktree({ cwd: path.join(cache, 'worktrees', 'step-1'), origin_cwd: path.join(origin, 'a.txt') },
        cache, [origin]), undefined);
}));


test('workspace check refuses relative origins, other folders, and watch records without a folder', () => {
    const { inWorkspace } = require('../runner');
    const root = path.resolve('project');
    const job = { job_id: 'a'.repeat(32), cwd: root, status: 'running' };
    assert.equal(inWorkspace(job, [root]), true);
    assert.equal(inWorkspace({ ...job, origin_cwd: 'relative' }, [root]), false);
    assert.equal(inWorkspace({ ...job, origin_cwd: `${root}-other` }, [root]), false);
    assert.equal(inWorkspace({ job_id: job.job_id, status: 'running' }, [root]), false);
});


test('skip check sends the sentinel, explicit flag and only one attempt', () => {
    const { dispatchArgs } = require('../runner');
    const args = dispatchArgs('dispatch', '/project', ['claude'], ['true'], { skipCheck: true, maxAttempts: 3 });
    assert.equal(args[args.indexOf('--verify-json') + 1], '["true"]');
    assert.ok(args.includes('--skip-check'));
    assert.equal(args[args.indexOf('--max-attempts') + 1], '1');
    assert.equal(args.filter(arg => arg === '--max-attempts').length, 1);
});


test('new worktree and skip-check options require a compatible runner', () => {
    const { requireWorktreeFeatures, dispatchArgs } = require('../runner');
    assert.throws(() => requireWorktreeFeatures('1.10.0'), /Update Relay/);
    assert.throws(() => requireWorktreeFeatures(null), /Update Relay/);
    assert.doesNotThrow(() => requireWorktreeFeatures('1.11.0'));
    assert.ok(dispatchArgs('dispatch', '/project', ['claude'], ['true'], { worktree: true }).includes('--worktree'));
});

test('a failed command reports the reason of the runner', async () => {
    const { run } = require('../runner');
    const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'orchestrator-test-'));
    try {
        const script = path.join(folder, 'runner.py');
        await fs.writeFile(script, 'import sys\nprint("Warning: old", file=sys.stderr)\nprint("Error: The model is not in the catalog.", file=sys.stderr)\nsys.exit(2)\n');
        await assert.rejects(run({ python: 'python3', script }, ['usage']), /The model is not in the catalog\./);
    } finally {
        await fs.rm(folder, { recursive: true, force: true });
    }
});

test('usage needs runner 1.18.0', () => {
    const { supportsUsage } = require('../runner');
    assert.equal(supportsUsage('1.17.9'), false);
    assert.equal(supportsUsage('1.18.0'), true);
    assert.equal(supportsUsage('2.0.0'), true);
});
