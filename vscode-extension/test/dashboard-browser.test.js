'use strict';

// Exercise the real live dashboard and Python API in a browser with an isolated cache.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { test } = require('node:test');
const { chromium } = require('playwright');

const scripts = path.resolve(__dirname, '../../skills/agent-relay/scripts');
const commits = ['1'.repeat(40), '2'.repeat(40), '3'.repeat(40)];
const fixture = `
import json
import os
from pathlib import Path
from dashboard import live_server
from job_state import Job
workflow = 'a' * 32
base, input_commit, snapshot = ${JSON.stringify(commits)}
producer = Job(task='coding', workflow_id=workflow, step_id='Build<A>')
producer.update('completed')
consumer = Job(task='coding', workflow_id=workflow, step_id='Use<A>',
               depends_on=['Build<A>'], base_from='Build<A>', base_commit=base,
               input_commit=input_commit, snapshot_commit=snapshot)
consumer.update('completed')
skipped = Job(task='coding', workflow_id=workflow, step_id='Skipped')
skipped.update('skipped', stop_reason='prerequisite_failed')
rejected = Job(task='coding', workflow_id=workflow, step_id='Rejected')
rejected.update('rejected')
bad = producer.path.parent / 'bad<record>.json'
bad.write_text('fixture-private-damaged-data')
os.environ['CLAUDE_CODE_SESSION_ID'] = '11111111-2222-4333-8444-555555555555'
planner = Job(task='run', role='planner', host_provider='claude')
planner.update('completed')
single = Job(task='review')
single.update('completed')
coder = Job(task='coding', host_provider='claude')
coder.update('completed')
transcript = Path(os.environ['CLAUDE_CONFIG_DIR'], 'projects', 'repo', '11111111-2222-4333-8444-555555555555.jsonl')
transcript.parent.mkdir(parents=True)
transcript.write_text(json.dumps({'type': 'assistant', 'message': {'content': [
    {'type': 'text', 'text': 'I start a planner.'}]}}) + '\\n')
with live_server(10, dict) as server:
    print(json.dumps({'port': server.server_port, 'producer': producer.key,
                      'consumer': consumer.key, 'skipped': skipped.key, 'rejected': rejected.key,
                      'planner': planner.key, 'coder': coder.key}), flush=True)
    server.serve_forever()
`;

async function startDashboard(t) {
    const cache = await fs.mkdtemp(path.join(os.tmpdir(), 'relay-dashboard-test-'));
    const server = spawn('python3', ['-u', '-c', fixture], {
        cwd: scripts,
        env: { ...process.env, AGY_ORCHESTRATOR_CACHE_DIR: cache, CLAUDE_CONFIG_DIR: path.join(cache, 'claude-home') },
        stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stderr = '';
    server.stderr.on('data', chunk => { stderr += String(chunk); });
    const closed = once(server, 'close');
    t.after(async () => {
        if (server.exitCode === null && server.signalCode === null) server.kill();
        await closed;
        await fs.rm(cache, { recursive: true, force: true });
    });
    const output = readline.createInterface({ input: server.stdout });
    try {
        const line = await Promise.race([
            once(output, 'line', { signal: AbortSignal.timeout(10000) }).then(([line]) => line),
            closed.then(() => { throw new Error(`Dashboard exited before it started: ${stderr}`); }),
        ]);
        return JSON.parse(line);
    } finally {
        output.close();
    }
}

async function detailFor(page, job) {
    const detail = page.locator(`#detail[data-job="${job}"]`);
    await detail.locator('.detail-top').waitFor({ state: 'visible', timeout: 10000 });
    return detail;
}

test('workflow links, complete commit IDs, and recovery controls in the live dashboard', { timeout: 45000 }, async t => {
    const jobs = await startDashboard(t);
    const browser = await chromium.launch({
        ...(process.env.RELAY_TEST_BROWSER_CHANNEL ? { channel: process.env.RELAY_TEST_BROWSER_CHANNEL } : {}),
    });
    t.after(() => browser.close());
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const address = `http://127.0.0.1:${jobs.port}/`;
    await page.goto(`${address}#job=${jobs.consumer}`);
    const consumer = await detailFor(page, jobs.consumer);
    const warning = page.locator('#job-record-warning');
    await warning.waitFor({ state: 'visible' });
    assert.match(await warning.textContent(), /bad<record>\.json/);
    assert.equal(await warning.locator('record').count(), 0);
    assert.doesNotMatch(await page.locator('body').textContent(), /fixture-private-damaged-data/);
    const link = consumer.locator('dt').filter({ hasText: /^Starts from$/ }).locator('+ dd').getByRole('link');
    assert.equal(await link.textContent(), 'Build<A>');
    assert.equal(await link.getAttribute('href'), `#job=${jobs.producer}`);
    for (const [index, title] of ['Base commit', 'Input commit', 'Snapshot'].entries()) {
        const value = consumer.locator('dt').filter({ hasText: new RegExp(`^${title}$`) }).locator('+ dd span');
        assert.equal(await value.textContent(), commits[index].slice(0, 12));
        assert.equal(await value.getAttribute('title'), commits[index]);
    }
    await link.click();
    await detailFor(page, jobs.producer);
    assert.equal(new URL(page.url()).hash, `#job=${jobs.producer}`);

    const select = job => page.getByRole('button', { name: `Coding job ${job}`, exact: true }).click();
    await select(jobs.skipped);
    const skipped = await detailFor(page, jobs.skipped);
    assert.equal(await skipped.getByRole('button', { name: 'Recover job', exact: true }).count(), 0);
    assert.equal(await skipped.getByRole('button', { name: 'Retry job', exact: true }).count(), 0);

    await select(jobs.rejected);
    const rejected = await detailFor(page, jobs.rejected);
    await rejected.getByRole('button', { name: 'Recover job', exact: true }).waitFor({ state: 'visible' });
    await rejected.getByRole('button', { name: 'Retry job', exact: true }).waitFor({ state: 'visible' });
    assert.deepEqual(errors, []);
});

test('groups jobs under their orchestrator and loads its activity on request', { timeout: 45000 }, async t => {
    const jobs = await startDashboard(t);
    const browser = await chromium.launch({
        ...(process.env.RELAY_TEST_BROWSER_CHANNEL ? { channel: process.env.RELAY_TEST_BROWSER_CHANNEL } : {}),
    });
    t.after(() => browser.close());
    const page = await browser.newPage();
    const errors = [];
    const extras = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => { if (request.url().includes('/api/job-extra')) extras.push(request.url()); });
    await page.goto(`http://127.0.0.1:${jobs.port}/`);
    const chat = page.getByRole('button', { name: /^Orchestrator Claude chat/ });
    await chat.waitFor({ state: 'visible' });
    assert.equal(await chat.count(), 1);
    // The review job started between the two jobs of the chat, and it must not split the group.
    const rows = await page.locator('#job-rows tr').evaluateAll(list => list.slice(0, 4).map(row => row.querySelector('button').textContent));
    assert.deepEqual(rows, ['Orchestrator · Claude', 'Coding', 'Planner', 'Review']);

    await chat.click();
    const detail = page.locator('#detail[data-job^="chat-"]');
    await detail.getByRole('heading', { name: 'Orchestrator · Claude' }).waitFor({ state: 'visible' });
    assert.equal(new URL(page.url()).hash, `#orchestrator=${jobs.coder}`);
    assert.deepEqual(extras, []);
    await detail.locator('summary', { hasText: 'Activity' }).click();
    await detail.getByText('I start a planner.').waitFor({ state: 'visible' });
    await detail.getByRole('button', { name: 'Reload activity' }).click();
    await detail.getByText('I start a planner.').waitFor({ state: 'visible' });
    assert.equal(extras.length, 2);

    await detail.getByRole('button', { name: 'Planner', exact: true }).click();
    await detailFor(page, jobs.planner);
    await page.goto('about:blank');
    await page.goto(`http://127.0.0.1:${jobs.port}/#orchestrator%3D${jobs.planner}`);
    await page.locator('#detail').getByRole('heading', { name: 'Orchestrator · Claude' }).waitFor({ state: 'visible' });
    assert.deepEqual(errors, []);
});
