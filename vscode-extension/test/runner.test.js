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
        const result = await run({ python: 'python3', script }, args, { input: prompt, detached: true });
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
        assert.equal(await resolveChangedFile(cwd, '?? nested/file name.txt', [cwd]), changed);
        await assert.rejects(resolveChangedFile(cwd, '?? outside.txt', [cwd]), /outside/);
        await assert.rejects(resolveChangedFile(cwd, '?? nested/link.txt', [cwd]), /outside/);
    } finally {
        await fs.rm(temporary, { recursive: true, force: true });
    }
});
