'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const { createRequire } = require('node:module');
const path = require('node:path');
const { test } = require('node:test');
const { compileFunction } = require('node:vm');

const START = Date.parse('2026-12-25T12:00:00Z');
const filename = path.resolve(__dirname, '../usage.js');
const settle = async () => { for (let turn = 0; turn < 50; turn++) await Promise.resolve(); };

/** Load the usage view with a fake editor and a fake runner. */
function createView(t, { own = null, code = 0 } = {}) {
    t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: START });
    const state = { own, saved: 3, checkedAt: null, calls: [], warnings: [], errors: [], posted: [] };
    let provider;
    let receive;
    const disposable = { dispose() {} };
    const vscode = {
        Uri: { file: file => file, joinPath: (...parts) => parts.join('/') },
        ConfigurationTarget: { Global: 1 },
        workspace: { getConfiguration: () => ({ get: () => state.own, update: async (name, value) => { state.own = value; state.calls.push(['config', name, value]); } }) },
        window: { registerWebviewViewProvider(_id, value) { provider = value; return disposable; } },
    };
    const runner = {
        supportsUsage: () => true,
        async run(_runner, args) {
            state.calls.push(args);
            if (args[0] === 'usage') {
                return { code: 0, data: { today: { cost_usd: 0 }, totals: { cost_usd: 0 }, series: { points: [] }, quota: [], insights: [],
                    groups: {}, attention: {}, quota_checks: { minutes: state.saved, checked_at: state.checkedAt } } };
            }
            if (args[1]?.startsWith('--save-interval=')) state.saved = Number(args[1].split('=')[1]);
            else if (!code) state.checkedAt = new Date().toISOString();
            return { code, data: {} };
        },
    };
    const module = { exports: {} };
    const load = createRequire(filename);
    compileFunction(fs.readFileSync(filename, 'utf8'), ['require', 'module'], { filename })(
        name => ({ vscode, './runner': runner })[name] ?? load(name), module);
    const usage = module.exports.createUsage({
        context: { extensionPath: '/extension' }, runnerConfig: async () => ({ script: '/runner/orchestrator_job.py', version: '9.0.0' }),
        report: error => state.errors.push(error.message), warn: message => state.warnings.push(message),
        openJob: async () => {}, openJobs: async () => {}, review: async () => {}, changed() {},
    });
    const checks = () => state.calls.filter(args => args[1] === '--if-due').map(args => args[2]);
    const advance = async minutes => { t.mock.timers.tick(minutes * 60_000); await settle(); };
    const connect = async () => {
        await provider.resolveWebviewView({ onDidDispose: () => disposable, webview: {
            cspSource: 'x', asWebviewUri: uri => uri, postMessage: async message => { state.posted.push(message); return true; },
            onDidReceiveMessage(handler) { receive = handler; return disposable; },
        } });
        return message => receive(message);
    };
    return { usage, state, checks, advance, connect };
}

test('checks the quota at the saved interval until the view closes', async t => {
    const { usage, checks, advance } = createView(t);
    await usage.refresh(true);
    assert.deepEqual(checks(), []);
    await advance(0);
    assert.deepEqual(checks(), ['--interval=3'], 'The first check is due now.');
    await advance(2);
    assert.equal(checks().length, 1);
    await advance(1);
    assert.equal(checks().length, 2);
    usage.dispose();
    await advance(60);
    assert.equal(checks().length, 2);
});

test('a failed quota check waits for the next interval', async t => {
    const { usage, state, checks, advance } = createView(t, { code: 2 });
    await usage.refresh(true);
    await advance(0);
    await advance(1);
    assert.equal(checks().length, 1);
    assert.match(state.warnings[0], /regular quota check failed.*exit code 2/);
    await advance(2);
    assert.equal(checks().length, 2);
    usage.dispose();
});

test('the selector changes the interval where it comes from', async t => {
    const { usage, state, checks, advance, connect } = createView(t);
    const send = await connect();
    await send({ type: 'setQuotaInterval', minutes: 0 });
    assert.equal(state.saved, 0);
    await advance(60);
    assert.deepEqual(checks(), [], 'Zero minutes means manual checks only.');

    state.own = 5;
    await send({ type: 'setQuotaInterval', minutes: 10 });
    assert.deepEqual([state.own, state.saved], [10, 0], 'The VS Code setting comes first.');
    await advance(0);
    assert.deepEqual(checks(), ['--interval=10']);

    const before = state.calls.length;
    for (const minutes of [-1, 1.5, '5', undefined, 1441]) await send({ type: 'setQuotaInterval', minutes });
    assert.equal(state.calls.length, before);
    assert.equal(state.errors.length, 5);
    usage.dispose();
});
