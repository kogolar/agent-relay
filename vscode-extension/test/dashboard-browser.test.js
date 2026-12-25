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
waiting = Job(task='docs', provider='codex', model='gpt-6.3-astra', cwd='/none/shop')
waiting.update('awaiting_acceptance', attempts=[{
    'provider': 'codex', 'model': 'gpt-6.3-astra', 'effort': 'low', 'cost_usd': None, 'input_tokens': 1000000,
    'cache_read_tokens': 900000, 'output_tokens': 10000, 'seconds': 60, 'verification_expected': True, 'verified': True}])
producer = Job(task='coding', workflow_id=workflow, step_id='Build<A>')
producer.update('completed')
consumer = Job(task='coding', workflow_id=workflow, step_id='Use<A>',
               depends_on=['Build<A>'], base_from='Build<A>', base_commit=base,
               input_commit=input_commit, snapshot_commit=snapshot)
consumer.update('completed')
skipped = Job(task='coding', workflow_id=workflow, step_id='Skipped')
skipped.update('skipped', stop_reason='prerequisite_failed')
rejected = Job(task='coding', workflow_id=workflow, step_id='Rejected')
rejected.update('rejected', attempts=[{'provider': 'gemini', 'model': 'gemini-4-neon', 'effort': 'medium',
    'worker_ok': False, 'denied_tools': ['Bash (command)', 'Read<File>']}] * 2)
from job_text import save_job_text
save_job_text(producer.key, answer='Decisions\\n- Keep <b>one</b> table')
rejected.update('rejected', diagnosis={'status': 'completed', 'verdict': 'test', 'model': 'gpt-6.3-astra', 'job_id': waiting.key})
gate = Job(task='coding', workflow_id=workflow, step_id='Gate', depends_on=['Build<A>', 'Skipped'], record_job_text=False)
gate_lock = gate.track()
gate_lock.__enter__()
gate.update('awaiting_step_approval', approval={'for': ['Build<A>', 'Skipped'], 'results': [
    {'step': 'Build<A>', 'job_id': producer.key}, {'step': 'Skipped', 'job_id': skipped.key}]})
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
from datetime import datetime, timedelta, timezone
from provider_quota import ProviderQuota, QuotaWindow
from quota_history import record_quota
now = datetime.now(timezone.utc)
for minutes, left in ((30, 90), (0, 70)):
    record_quota('claude', ProviderQuota((QuotaWindow('5-hour window', left, now + timedelta(hours=3)),)), now=now - timedelta(minutes=minutes))
import os
from pathlib import Path
log = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects' / 'work' / 'chat.jsonl'
log.parent.mkdir(parents=True)
log.write_text(json.dumps({'type': 'assistant', 'sessionId': 'chat', 'entrypoint': 'cli', 'timestamp': now.isoformat(), 'message': {
    'id': 'm1', 'model': 'claude-opus-5-6', 'usage': {'output_tokens': 100000}}}) + '\\n')
with live_server(10, dict) as server:
    print(json.dumps({'port': server.server_port, 'producer': producer.key,
                      'consumer': consumer.key, 'skipped': skipped.key, 'rejected': rejected.key,
                      'planner': planner.key, 'coder': coder.key,
                      'waiting': waiting.key, 'gate': gate.key}), flush=True)
    server.serve_forever()
`;

async function startDashboard(t) {
    const cache = await fs.mkdtemp(path.join(os.tmpdir(), 'relay-dashboard-test-'));
    const server = spawn('python3', ['-u', '-c', fixture], {
        cwd: scripts,
        env: { ...process.env, AGY_ORCHESTRATOR_CACHE_DIR: cache, CLAUDE_CONFIG_DIR: path.join(cache, 'claude-home'), CODEX_HOME: path.join(cache, 'codex-home') },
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
    assert.equal(await skipped.locator('dt').filter({ hasText: /^(Denied tools|Failure review)$/ }).count(), 0);
    assert.equal(await skipped.getByRole('button', { name: 'Retry job', exact: true }).count(), 0);

    await select(jobs.rejected);
    const rejected = await detailFor(page, jobs.rejected);
    await rejected.getByRole('button', { name: 'Recover job', exact: true }).waitFor({ state: 'visible' });
    await rejected.getByRole('button', { name: 'Retry job', exact: true }).waitFor({ state: 'visible' });
    const denied = rejected.locator('dt').filter({ hasText: /^Denied tools$/ }).locator('+ dd');
    assert.equal(await denied.textContent(), 'Bash (command), Read<File>');
    const review = rejected.locator('dt').filter({ hasText: /^Failure review$/ }).locator('+ dd');
    assert.equal(await review.textContent(), 'The check is wrong for this task (gpt-6.3-astra)');

    await select(jobs.gate);
    const gate = await detailFor(page, jobs.gate);
    const result = step => gate.locator('.detail-top details').filter({ has: page.locator('summary', { hasText: `Result of ${step}` }) });
    assert.equal(await result('Build<A>').locator('pre').textContent(), 'Decisions\n- Keep <b>one</b> table');
    assert.match(String(await result('Skipped').textContent()), /did not save this result, because "Save prompts and answers" was off/);
    assert.match(String(await gate.locator('.detail-top').textContent()), /Read the results below/);
    await gate.getByRole('button', { name: 'Approve step', exact: true }).waitFor({ state: 'visible' });
    if (process.env.RELAY_TEST_SCREENSHOT) await page.screenshot({ path: process.env.RELAY_TEST_SCREENSHOT });
    await result('Build<A>').getByRole('link', { name: 'Open this step' }).click();
    await detailFor(page, jobs.producer);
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
    const rows = await page.locator('#job-rows tr').evaluateAll(list => list.slice(0, 5).map(row => row.querySelector('button').textContent));
    // The first row is the workflow step that waits for approval.
    assert.deepEqual(rows, ['Coding', 'Orchestrator · Claude', 'Coding', 'Planner', 'Review']);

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

test('the Usage tab shows cost and tokens, filters them, and lists open decisions', { timeout: 45000 }, async t => {
    const jobs = await startDashboard(t);
    const browser = await chromium.launch({
        ...(process.env.RELAY_TEST_BROWSER_CHANNEL ? { channel: process.env.RELAY_TEST_BROWSER_CHANNEL } : {}),
    });
    t.after(() => browser.close());
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
    await page.goto(`http://127.0.0.1:${jobs.port}/#usage`);
    const usage = page.locator('#usage-report');
    // 0.1M new input at $8, 0.9M cached input at $0.40 and 0.01M output at $40.
    await usage.getByText('$1.56').first().waitFor({ state: 'visible' });
    for (const title of ['Where the money goes', 'Token mix', 'Which model does which task', 'Most expensive jobs']) {
        await usage.getByRole('heading', { name: title }).waitFor({ state: 'visible' });
    }
    await usage.getByText('Relay jobs $1.56, other chats $2.00').first().waitFor({ state: 'visible' });
    await usage.getByText('$3.56').first().waitFor({ state: 'visible' });
    const filtered = page.waitForResponse(response => response.url().includes('/api/usage') && response.url().includes('task=review'));
    await usage.locator('select').filter({ has: page.locator('option[value="review"]') }).selectOption('review');
    assert.equal((await filtered).status(), 200);
    await usage.getByRole('button', { name: 'Clear filters' }).click();
    await usage.getByText('$1.56').first().waitFor({ state: 'visible' });

    // 30% of the quota is used and 40% of the time is gone.
    const meter = usage.getByRole('meter', { name: 'Claude 5-hour window, quota used' });
    assert.equal(await meter.getAttribute('aria-valuenow'), '30');
    assert.deepEqual(await meter.evaluate(item => [item.querySelector('i').style.width, item.querySelector('b').style.left]), ['30%', '40%']);
    await usage.getByText('30% used', { exact: true }).waitFor({ state: 'visible' });
    assert.doesNotMatch(String(await usage.textContent()), /% left/);
    // More use draws a higher line. The vertical axis of the chart goes down.
    const heights = await usage.locator('.u-trend polyline').evaluate(line => line.getAttribute('points').split(' ').map(point => Number(point.split(',')[1])));
    assert.ok(heights[0] > heights.at(-1));
    await page.locator('#show-settings').click();
    const interval = page.locator('#settings-field-quota-check-minutes');
    await interval.waitFor({ state: 'visible' });
    assert.equal(await interval.inputValue(), '');
    await page.locator('#show-usage').click();
    const automatic = usage.getByLabel('Check automatically');
    assert.equal(await automatic.inputValue(), '3');
    const changed = page.waitForResponse(response => response.url().endsWith('/api/quota-interval'));
    await automatic.selectOption('10');
    assert.equal((await changed).status(), 200);
    await page.locator('#show-settings').click();
    await page.waitForFunction(() => document.getElementById('settings-field-quota-check-minutes').value === '10');
    await page.locator('#show-usage').click();
    await page.waitForFunction(() => [...document.querySelectorAll('#usage-report select')].some(item => item.value === '10'));
    if (process.env.RELAY_TEST_SCREENSHOT) {
        await usage.locator('.u-card').filter({ has: page.getByRole('heading', { name: 'Provider quota' }) })
            .screenshot({ path: process.env.RELAY_TEST_SCREENSHOT.replace(/\.png$/, '-quota.png') });
    }

    // A sum without the unknown costs is a minimum.
    await page.route('**/api/usage*', async route => {
        const response = await route.fetch();
        const report = await response.json();
        report.groups.model.find(row => row.key === 'gpt-6.3-astra').unknown_cost_attempts = 2;
        Object.assign(report.outcomes.find(row => row.status === 'awaiting_acceptance'), { cost_usd: 0.004, unknown_cost_attempts: 1 });
        await route.fulfill({ response, json: report });
    });
    await page.goto('about:blank');
    await page.goto(`http://127.0.0.1:${jobs.port}/#usage`);
    const minimum = usage.getByText('≥ $1.56', { exact: true });
    await minimum.waitFor({ state: 'visible' });
    assert.equal(await minimum.getAttribute('title'), '2 attempts without a known cost');
    await usage.getByText('≥ $0.00', { exact: true }).waitFor({ state: 'visible' });
    await usage.getByText('Unknown', { exact: true }).first().waitFor({ state: 'visible' });
    await usage.getByText('“≥” means that the real cost is at least this amount.').waitFor({ state: 'visible' });
    if (process.env.RELAY_TEST_SCREENSHOT) {
        await usage.locator('.u-card').filter({ has: page.getByRole('heading', { name: 'Where the money goes' }) })
            .screenshot({ path: process.env.RELAY_TEST_SCREENSHOT.replace(/\.png$/, '-minimum.png') });
    }
    await page.unroute('**/api/usage*');

    await page.goto('about:blank');
    await page.goto(`http://127.0.0.1:${jobs.port}/`);
    await page.locator('[data-group="review"]').click();
    await page.locator('#job-rows').getByRole('button', { name: /Docs/ }).click();
    await detailFor(page, jobs.waiting);
    assert.deepEqual(errors, []);
});
