const assert = require('node:assert/strict');
const { test } = require('node:test');
const model = require('../model');

const id = 'a'.repeat(32);
const job = (fields = {}) => ({ job_id: id, cwd: '/workspace', status: 'running', ...fields });

test('accepts only plans inside the permitted providers', () => {
    assert.ok(model.validPlan({ plan: [['claude', 'claude-sonnet-5-6', 'high']] }, ['claude']));
    assert.ok(!model.validPlan({ plan: [['codex', 'gpt-6.2-sol', 'high']] }, ['claude']));
    assert.ok(!model.validPlan({ plan: [] }, ['claude']));
    assert.ok(!model.validPlan({ plan: [['claude', 'claude-sonnet-5-6']] }, ['claude']));
    assert.ok(!model.validPlan({ plan: [['claude', 1, 'high']] }, ['claude']));
    assert.ok(!model.validPlan(undefined, ['claude']));
});

test('reports finished jobs only after the first refresh', () => {
    const done = job({ status: 'completed' });
    assert.deepEqual(model.finishedSince(undefined, [done]), []);
    assert.deepEqual(model.finishedSince(new Map([[id, 'running']]), [done]), [done]);
    assert.deepEqual(model.finishedSince(new Map([[id, 'completed']]), [done]), []);
    assert.deepEqual(model.finishedSince(new Map(), [done]), [done], 'a new job that already ended counts');
    assert.deepEqual(model.finishedSince(new Map([[id, 'planned']]), [job({ status: 'verifying' })]), []);
});

test('polls fast only while a job is active and the view is visible', () => {
    assert.equal(model.pollDelay(true, true), 3_000);
    assert.equal(model.pollDelay(true, false), 10_000);
    assert.equal(model.pollDelay(false, true), 30_000);
    assert.equal(model.pollDelay(false, false), 30_000);
});

test('plans the next quota check from the last check of any window', () => {
    const now = Date.parse('2026-12-25T12:00:00Z');
    const at = seconds => new Date(now - seconds * 1000).toISOString();
    const delay = (minutes, seconds, tried = 0) => model.quotaDelay({ minutes, checked_at: seconds === null ? null : at(seconds) }, tried, now);
    assert.equal(delay(3, null), 0);
    assert.equal(delay(3, 60), 120_000);
    assert.equal(delay(3, 600), 0);
    assert.equal(delay(3, 600, now), 180_000, 'A failed try must not repeat at once.');
    assert.equal(delay(3, -3600), 0, 'Ignore a time in the future.');
    assert.equal(delay(1440, 0), 1440 * 60_000);
    for (const minutes of [0, -1, 1.5, 1441, '3', null, undefined]) assert.equal(delay(minutes, 600), undefined);
    assert.equal(model.quotaDelay(undefined, 0, now), undefined, 'An older runner reports no schedule.');
});

test('reads renamed, deleted and untracked entries from Git porcelain', () => {
    const entries = model.changeEntries(job({
        changed_files: ['R  old.js -> new.js', ' D gone.txt', '?? new file.txt', 'not porcelain', 7],
    }));
    assert.deepEqual(entries, [
        { entry: 'R  old.js -> new.js', file: 'new.js', code: 'R' },
        { entry: ' D gone.txt', file: 'gone.txt', code: 'D' },
        { entry: '?? new file.txt', file: 'new file.txt', code: '??' },
    ]);
});

test('formats activity and attempts for the log', () => {
    assert.equal(model.formatActivity({
        status: 'retry_pending', phase: 'verification', provider: 'claude', model: 'claude-sonnet-5-6',
        attempts: 1, at: '2026-01-01T10:00:00+00:00',
    }), '2026-01-01 10:00:00  retry pending · verification · claude / claude-sonnet-5-6 · attempts 1');
    assert.equal(model.formatActivity({ status: 'planned' }), 'planned');
    assert.equal(model.formatAttempt({
        model: 'gpt-6.2-sol', effort: 'high', verified: true, seconds: 61.6, cost_usd: 1.234,
        input_tokens: 1_645_827, output_tokens: 44_252,
    }, 0), 'Attempt 1: gpt-6.2-sol (high) · checks passed · 62 s · $1.23 · 1.6M in / 44k out');
    assert.equal(model.formatAttempt({ model: 'm', check_exit: 1 }, 1), 'Attempt 2: m · check exit 1');
});

test('maps each status to an icon', () => {
    assert.equal(model.statusIcon(job()).icon, 'loading~spin');
    assert.equal(model.statusIcon(job({ status: 'completed' })).icon, 'pass');
    assert.deepEqual(model.statusIcon(job({ status: 'awaiting_acceptance', verified: true })),
        { icon: 'eye', color: 'testing.iconPassed' });
    assert.equal(model.statusIcon(job({ status: 'quota_blocked' })).icon, 'warning');
    assert.equal(model.statusIcon(job({ status: 'execution_error' })).icon, 'error');
});

test('shows skipped steps with their own icon', () => {
    assert.deepEqual(model.statusIcon(job({ status: 'skipped' })), { icon: 'debug-step-over' });
});

test('titles start with the step id', () => {
    assert.equal(model.jobTitle(job({ step_id: 'check_API', task: 'tests_fast' })),
        'check_API · tests fast · aaaaaaaa');
    assert.equal(model.jobTitle(job({ step_id: 7, task: 'tests_fast' })), 'tests fast · aaaaaaaa');
});

test('groups the jobs of one chat and keeps other jobs single', () => {
    const session = '11111111-2222-4333-8444-555555555555';
    const ids = ['a', 'b', 'c', 'd'].map(letter => letter.repeat(32));
    const chat = { host_provider: 'claude', host_session_id: session };
    const groups = model.groupByOrchestrator([
        job({ job_id: ids[0], ...chat }), job({ job_id: ids[1] }), job({ job_id: ids[2], ...chat }),
        job({ job_id: ids[3], host_provider: 7, host_session_id: session }),
    ]);
    assert.deepEqual(groups.map(group => [group.provider, group.jobs.map(item => item.job_id)]),
        [['claude', [ids[0], ids[2]]], ['', [ids[1]]], ['', [ids[3]]]]);
});

test('titles show the role of a job in place of its task', () => {
    assert.equal(model.jobTitle(job({ role: 'planner', task: 'run' })), 'planner · aaaaaaaa');
    assert.equal(model.jobTitle(job({ role: 7, task: 'run' })), 'run · aaaaaaaa');
});

test('shows the workflow facts with exact step ids and the token estimate', () => {
    assert.deepEqual(model.workflowFacts(job({
        workflow_id: '0123456789abcdef'.repeat(2),
        step_id: 'check_API',
        depends_on: ['a', 'b'],
        results_from: ['a'],
        result_status: 'valid',
        upstream_sources: ['a'],
        upstream_chars: 812,
        upstream_estimated_tokens: 203,
        status: 'skipped',
        stop_reason: 'result_invalid',
        blocked_by: ['a'],
    })), [
        'Workflow: 01234567',
        'Step: check_API',
        'Waits for: a, b',
        'Takes results from: a',
        'Result: valid',
        'Upstream: 812 characters (about 203 tokens, estimate)',
        'Skipped: result_invalid (blocked by a)',
    ]);
});

test('workflow facts show the commit IDs', () => {
    const commit = id => id.repeat(40);
    assert.deepEqual(model.workflowFacts(job({
        base_from: 'build_API',
        base_commit: commit('a'),
        input_commit: commit('b'),
        snapshot_commit: commit('c'),
    })), [
        'Base from: build_API',
        `Base commit: ${commit('a')}`,
        `Input commit: ${commit('b')}`,
        `Snapshot commit: ${commit('c')}`,
    ]);
    assert.deepEqual(model.workflowFacts(job({ base_commit: commit('d').repeat(1) + 'd'.repeat(24) })),
        [`Base commit: ${'d'.repeat(64)}`]);
    assert.deepEqual(model.workflowFacts(job({
        base_from: 7, base_commit: 'not a commit', input_commit: 'A'.repeat(40), snapshot_commit: '',
    })), []);
});

test('workflow facts ignore negative and unsafe upstream sizes', () => {
    for (const upstream_chars of [-1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
        assert.deepEqual(model.workflowFacts(job({ upstream_chars, upstream_estimated_tokens: 3 })), []);
    }
    assert.deepEqual(model.workflowFacts(job({ upstream_chars: 12, upstream_estimated_tokens: -3 })),
        ['Upstream: 12 characters']);
});

test('workflow facts list the earlier checks', () => {
    assert.deepEqual(model.workflowFacts(job({ upstream_checks: [
        { step: 'build', passed: true, exit_code: 0, check_seconds: 1.5 },
        { step: 'use', passed: false, exit_code: 3, check_seconds: 0.25 },
    ] })), ['Earlier check build: passed (exit 0, 1.5 s)', 'Earlier check use: failed (exit 3, 0.25 s)']);
});

test('workflow facts skip malformed earlier checks', () => {
    for (const upstream_checks of ['build passed', 3, null, {}]) {
        assert.deepEqual(model.workflowFacts(job({ upstream_checks })), []);
    }
    assert.deepEqual(model.workflowFacts(job({ upstream_checks: [
        null, 'x', { step: 1, passed: true }, { step: 'a', passed: 'yes' },
        { step: 'b', passed: false, exit_code: '1', check_seconds: -2 },
    ] })), ['Earlier check b: failed']);
});

test('a step that waits for approval has its own icon and stays active', () => {
    assert.deepEqual(model.statusIcon(job({ status: 'awaiting_step_approval' })),
        { icon: 'question', color: 'testing.iconQueued' });
    assert.ok(model.ACTIVE.has(model.AWAITING_STEP_APPROVAL));
});

test('workflow facts show manual checks and the approval', () => {
    assert.deepEqual(model.workflowFacts(job({
        manual_checks: ['Open the page', 3],
        approval: { for: ['a'], decision: 'rejected', source: 'cli', reason: 'Wrong file',
            checklist: [{ step: 'a', manual_checks: ['Look at the diff'] }, { step: 2 }, null] },
    })), ['Manual check (not run by Relay): Open the page', 'Approval: rejected by cli: Wrong file',
        'Check before approval (a): Look at the diff']);
    assert.deepEqual(model.workflowFacts(job({ approval: { for: ['a'] } })), ['Approval: needed']);
    for (const approval of ['yes', [], null, 3]) assert.deepEqual(model.workflowFacts(job({ approval })), []);
});

test('workflow facts ignore malformed fields', () => {
    assert.deepEqual(model.workflowFacts(job({
        workflow_id: 1,
        step_id: [],
        depends_on: 'a',
        results_from: ['a', false],
        result_status: {},
        upstream_sources: 'a',
        upstream_chars: 'x',
        upstream_estimated_tokens: 203,
        status: 'skipped',
        stop_reason: 'prerequisite_failed',
        blocked_by: ['a', 2],
    })), ['Skipped: prerequisite_failed']);
});

test('legacy jobs have no workflow facts', () => {
    assert.deepEqual(model.workflowFacts(job({ status: 'failed', stop_reason: 'provider_stopped' })), []);
});

test('jobWorkspace prefers origin_cwd and falls back to cwd', () => {
    assert.equal(model.jobWorkspace(job({ cwd: '/worktrees/step', origin_cwd: '/workspace' })), '/workspace');
    assert.equal(model.jobWorkspace(job({ origin_cwd: '' })), '/workspace');
    assert.equal(model.jobWorkspace(job({ origin_cwd: 1 })), '/workspace');
    assert.equal(model.jobWorkspace(job()), '/workspace');
    assert.equal(model.jobWorkspace({ cwd: 1 }), undefined);
});

test('suggests check commands from the project files', () => {
    const packageJson = JSON.stringify({ scripts: { test: 'node --test', lint: 'eslint .' } });
    assert.deepEqual(model.suggestVerifiers(['package.json'], { 'package.json': packageJson }),
        [['npm', 'test'], ['npm', 'run', 'lint']]);
    assert.deepEqual(model.suggestVerifiers(['package.json', 'pnpm-lock.yaml'], { 'package.json': packageJson })[0],
        ['pnpm', 'test']);
    assert.deepEqual(model.suggestVerifiers(['package.json'], { 'package.json': '{ broken' }), []);
    assert.deepEqual(model.suggestVerifiers(['Makefile'], { Makefile: 'build:\n\tcc\ntest: build\n\t./run\n' }),
        [['make', 'test']]);
    assert.deepEqual(model.suggestVerifiers(['Makefile'], { Makefile: 'build:\n' }), []);
    assert.deepEqual(model.suggestVerifiers(['pyproject.toml', 'go.mod', 'Cargo.toml'], {}),
        [['python3', '-m', 'pytest'], ['cargo', 'test'], ['go', 'test', './...']]);
    assert.deepEqual(model.suggestVerifiers(['pubspec.yaml'], { 'pubspec.yaml': 'flutter:\n  sdk: flutter\n' }),
        [['flutter', 'test']]);
    assert.deepEqual(model.suggestVerifiers(['pubspec.yaml'], { 'pubspec.yaml': 'name: cli\n' }), [['dart', 'test']]);
});

test('builds task text from a file and a selection', () => {
    assert.equal(model.contextPrompt({ instruction: ' Fix it ', file: 'src/a.js' }), 'Fix it\n\nContext: src/a.js');
    assert.equal(model.contextPrompt({ instruction: 'Fix', file: 'a.js', startLine: 3, endLine: 3, text: 'x' }),
        'Fix\n\nContext: a.js, line 3\n```\nx\n```');
    assert.match(model.contextPrompt({ instruction: 'Fix', file: 'a.md', startLine: 1, endLine: 2, text: '```js\n```' }),
        /^Fix\n\nContext: a.md, lines 1-2\n````\n/);
    const long = model.contextPrompt({
        instruction: 'Fix', file: 'a.js', startLine: 1, endLine: 900, text: 'x'.repeat(model.SELECTION_LIMIT + 1),
    });
    assert.match(long, /too long to include/);
    assert.ok(!long.includes('xxx'));
});

test('rejects empty or very long editor tasks', () => {
    assert.equal(model.editorPrompt('  task \n'), 'task');
    assert.throws(() => model.editorPrompt(' \n '), /Write the task/);
    assert.throws(() => model.editorPrompt('x'.repeat(100_001)), /longer than/);
});

test('validates job options from settings', () => {
    const tasks = ['coding', 'review'];
    assert.deepEqual(model.normalizeOptions({}, tasks), { taskType: 'coding' });
    assert.deepEqual(model.normalizeOptions({
        taskType: 'review', maxAttempts: 2, maxCostUsd: 1.5, preferredModel: ' gpt-6.2-sol ', preferredEffort: 'high',
    }, tasks), { taskType: 'review', maxAttempts: 2, maxCostUsd: 1.5, preferredModel: 'gpt-6.2-sol', preferredEffort: 'high' });
    assert.deepEqual(model.normalizeOptions({ maxAttempts: null, maxCostUsd: null, preferredModel: '', preferredEffort: 'high' }, tasks),
        { taskType: 'coding' }, 'effort without a model is ignored');
    assert.throws(() => model.normalizeOptions({ taskType: 'unknown' }, tasks), /Task Type/);
    assert.throws(() => model.normalizeOptions({ maxAttempts: 4 }, tasks), /Max Attempts/);
    for (const cost of [0, -1, Number.NaN, Number.POSITIVE_INFINITY, '2']) {
        assert.throws(() => model.normalizeOptions({ maxCostUsd: cost }, tasks), /Max Job Cost/);
    }
    assert.throws(() => model.normalizeOptions({ preferredModel: 'm', preferredEffort: 'low' }, tasks), /Preferred Effort/);
});

test('keeps the explicit worktree and skip-check choices when options change', () => {
    const tasks = ['coding'];
    const selected = model.normalizeOptions({ worktree: true, skipCheck: true, maxAttempts: 3 }, tasks);
    assert.deepEqual(selected, { taskType: 'coding', maxAttempts: 1, worktree: true, skipCheck: true });
    assert.deepEqual(model.normalizeOptions({ ...selected, worktree: false }, tasks),
        { taskType: 'coding', maxAttempts: 1, skipCheck: true });
});

test('validates the attempt timeout in minutes', () => {
    const tasks = ['coding'];
    assert.deepEqual(model.normalizeOptions({ attemptTimeoutMinutes: 180 }, tasks), { taskType: 'coding', attemptTimeoutMinutes: 180 });
    assert.deepEqual(model.normalizeOptions({ attemptTimeoutMinutes: null }, tasks), { taskType: 'coding' },
        'an empty setting keeps the runner default or the dashboard setting');
    for (const minutes of [0, -5, 1.5, Number.NaN, '60']) {
        assert.throws(() => model.normalizeOptions({ attemptTimeoutMinutes: minutes }, tasks), /Attempt Timeout Minutes/);
    }
    assert.ok(model.describeOptions({ taskType: 'coding' }).includes('Attempt timeout: runner default'));
    assert.ok(model.describeOptions({ taskType: 'coding', attemptTimeoutMinutes: 90 }).includes('Attempt timeout: 90 minutes'));
});

test('validates the host provider and its quota reserve', () => {
    const tasks = ['coding'];
    assert.deepEqual(model.normalizeOptions({ hostProvider: '', hostReservePercent: 50, allowUnknownHostQuota: true }, tasks),
        { taskType: 'coding' }, 'reserve options without a host are ignored');
    assert.deepEqual(model.normalizeOptions({ hostProvider: 'claude', hostReservePercent: null }, tasks),
        { taskType: 'coding', hostProvider: 'claude' }, 'an empty reserve leaves the runner default or saved reserve');
    assert.deepEqual(model.normalizeOptions({ hostProvider: 'codex', hostReservePercent: 0, allowUnknownHostQuota: true }, tasks),
        { taskType: 'coding', hostProvider: 'codex', hostReservePercent: 0, allowUnknownHostQuota: true });
    assert.deepEqual(model.normalizeOptions({ hostProvider: 'codex', allowUnknownHostQuota: false }, tasks),
        { taskType: 'coding', hostProvider: 'codex' });
    assert.throws(() => model.normalizeOptions({ hostProvider: 'openai' }, tasks), /Host Provider/);
    for (const percent of [-1, 101, 2.5, '20']) {
        assert.throws(() => model.normalizeOptions({ hostProvider: 'claude', hostReservePercent: percent }, tasks),
            /Host Reserve Percent/);
    }
});

test('keeps the editor environment and detects the Antigravity editor', () => {
    const tasks = ['coding'];
    assert.deepEqual(model.normalizeOptions({ outsideAntigravity: true }, tasks),
        { taskType: 'coding', outsideAntigravity: true });
    assert.deepEqual(model.normalizeOptions({ outsideAntigravity: 'yes' }, tasks), { taskType: 'coding' });
    const picked = model.normalizeOptions({ hostProvider: 'gemini', outsideAntigravity: true }, tasks);
    assert.equal(model.normalizeOptions({ ...picked, taskType: 'coding' }, tasks).outsideAntigravity, true,
        'the options picker normalizes again and must keep the environment');
    assert.ok(model.isAntigravityEditor('Antigravity'));
    assert.ok(model.isAntigravityEditor('Google Antigravity Insiders'));
    assert.ok(!model.isAntigravityEditor('Visual Studio Code'));
    assert.ok(!model.isAntigravityEditor(undefined));
});

test('describes the host that the runner plan reports', () => {
    const options = { taskType: 'coding' };
    assert.equal(model.planHost({ host_provider: null, host_reserve_percent: 20 }, options), 'Host provider: none');
    assert.equal(model.planHost({}, options), 'Host provider: none');
    // A host saved in the dashboard settings or set in the environment reaches the plan without an extension setting.
    assert.equal(model.planHost({ host_provider: 'codex', host_reserve_percent: 40 }, options),
        'Host provider: codex (keep 40% of its quota)');
    assert.equal(model.planHost({ host_provider: 'claude', host_reserve_percent: 20 },
        { ...options, hostProvider: 'claude', allowUnknownHostQuota: true }),
    'Host provider: claude (keep 20% of its quota, share an unknown quota)');
    assert.equal(model.planHost({ host_provider: 'gemini', host_reserve_percent: 'x' }, options),
        'Host provider: gemini');
    assert.equal(model.planHost({ host_provider: 'other' }, options), 'Host provider: none');
    assert.ok(!model.describeOptions({ taskType: 'coding', hostProvider: 'codex' }).some(line => line.startsWith('Host')),
        'the plan shows the host from the runner, not from the settings');
});

test('validates job records', () => {
    assert.ok(model.validJob(job()));
    assert.ok(!model.validJob(job({ job_id: 'short' })));
    assert.ok(!model.validJob(job({ cwd: 'relative' })));
    assert.ok(!model.validJob(job({ status: 1 })));
    assert.ok(!model.validJob(null));
});

test('lists the task types with the current type first, so Enter keeps it', () => {
    const catalog = [
        { id: 'orchestration', description: 'Plan the work.' },
        { id: 'coding', description: 'Write code.' },
        { id: 'ui_prototype', description: '' },
    ];
    const items = model.taskTypeItems(catalog, 'coding');
    assert.deepEqual(items.map(item => item.id), ['coding', 'orchestration', 'ui_prototype']);
    assert.equal(items[0].label, 'coding');
    assert.equal(items[0].description, 'current · Write code.');
    assert.equal(items[1].description, 'Plan the work.');
    assert.equal(items[2].label, 'ui prototype');
});

test('keeps the catalog order when the current task type is not in the catalog', () => {
    const catalog = [{ id: 'orchestration', description: 'Plan.' }, { id: 'coding', description: 'Code.' }];
    assert.deepEqual(model.taskTypeItems(catalog, 'unknown').map(item => item.id), ['orchestration', 'coding']);
    assert.deepEqual(model.taskTypeItems(catalog, undefined).map(item => item.id), ['orchestration', 'coding']);
});


test('an explicitly skipped check has no verified result', () => {
    const job = { status: 'awaiting_acceptance', verification_skipped: true, verified: false,
        attempts: [{ verification_skipped: true, verified: false }] };
    assert.equal(model.verification(job), 'Check skipped');
    assert.equal(model.passed(job), false);
    assert.equal(model.statusIcon(job).color, undefined);
    assert.match(model.formatAttempt(job.attempts[0], 0), /Check skipped/);
    assert.match(model.formatAttempt({ ...job.attempts[0], failure: 'worker_error' }, 0), /worker error/);
});

test('shows workflow budget fields and ignores bad values', () => {
    assert.deepEqual(model.workflowFacts(job({ workflow_budget_usd: 10, workflow_budget_reservation_usd: 2,
        workflow_budget_charge_usd: 0 })), ['Workflow budget (USD): 10', 'Step reservation (USD): 2',
        'Step budget charge (USD): 0']);
    assert.deepEqual(model.workflowFacts(job({ workflow_budget_usd: '10', workflow_budget_reservation_usd: -1,
        workflow_budget_charge_usd: Infinity })), []);
});

test('orders open decisions as the runner does and ignores bad ones', () => {
    const rows = [
        { job_id: 'a', attention: { kind: 'review', since: '2026-05-20T10:00:00Z', order: 2 } },
        { job_id: 'b', attention: { kind: 'approve_step', since: '2026-05-20T11:00:00Z', order: 0 } },
        { job_id: 'c' }, { job_id: 'd', attention: { kind: 'delete_all', since: '2026-05-20T10:00:00Z', order: 1 } },
    ];
    assert.deepEqual(model.attentionJobs(rows).map(row => row.job_id), ['b', 'a']);
});

test('says what an open decision needs and how much time is left', () => {
    const now = new Date('2026-05-20T10:00:00Z');
    const text = fields => model.attentionText({ since: now.toISOString(), order: 0, ...fields }, now);
    assert.equal(text({ kind: 'review' }), 'review');
    assert.equal(text({ kind: 'recover' }), 'recover or leave');
    assert.equal(text({ kind: 'approve_step', expires_at: '2026-05-20T10:45:00Z', waiting_steps: ['test'] }),
        'approve or reject · 45 min left · 1 step waits');
    assert.equal(text({ kind: 'approve_step', expires_at: '2026-05-20T15:00:00Z', waiting_steps: ['a', 'b'] }),
        'approve or reject · 5 h left · 2 steps wait');
    assert.equal(text({ kind: 'approve_step', expires_at: '2026-05-20T09:00:00Z' }), 'approve or reject · the wait ends now');
});

test('the status bar names what each amount covers', () => {
    const report = { days: 30, today: { cost_usd: 1 }, totals: { cost_usd: 2 } };
    assert.deepEqual(model.spendLines(report).slice(0, -1), ['Relay jobs in all projects: $1.00 today, $2.00 in 30 days']);
    const lines = model.spendLines({ ...report, chats: { today: { cost_usd: 3 }, totals: { cost_usd: 4 } } });
    assert.equal(lines[1], 'Other Claude and Codex chats: $3.00 today, $4.00 in 30 days');
    assert.match(lines[2], /API prices/);
});

test('the spend alert counts other chats only when the user wants it', () => {
    const report = { to: '2026-12-25', today: { cost_usd: 4 }, chats: { today: { cost_usd: 7 } } };
    assert.equal(model.spendAlert(report, 10, false), undefined);
    assert.deepEqual(model.spendAlert(report, 4, false), { mark: '2026-12-25/4',
        message: 'Relay jobs cost $4.00 today. Your alert is set to $4.00. Relay does not stop jobs at this limit.' });
    const all = model.spendAlert(report, 10, true);
    assert.match(all.message, /^Relay jobs and your other chats cost \$11\.00 today \(\$4\.00 and \$7\.00\)\. Your alert is set to \$10\.00\./);
    assert.equal(all.mark, model.spendAlert({ ...report, chats: { today: { cost_usd: 90 } } }, 10, true).mark);
    assert.notEqual(all.mark, model.spendAlert({ ...report, today: { cost_usd: 10 } }, 10, false).mark);
    assert.ok(model.spendAlert({ ...report, today: { cost_usd: 0 } }, 7, true), 'Other chats alone can reach the limit.');
});

test('the spend alert says when the other chats are missing', () => {
    for (const chats of [undefined, null]) {
        const report = { to: '2026-12-25', today: { cost_usd: 4 }, chats };
        assert.equal(model.spendAlert(report, 10, true), undefined);
        assert.match(model.spendAlert(report, 4, true).message, /^Relay jobs cost \$4\.00 today\. The cost of your other chats is not available/);
    }
    for (const limit of [null, undefined, 0, -1, NaN, '5']) assert.equal(model.spendAlert({ today: { cost_usd: 9 } }, limit, false), undefined);
    assert.equal(model.spendAlert(undefined, 5, true), undefined);
});

test('the status bar shows only what is known', () => {
    assert.equal(model.statusText({ active: 0, waiting: 0, today: undefined }), '');
    assert.equal(model.statusText({ active: 0, waiting: 0, today: 0 }), 'Relay $(graph) $0.00 today');
    assert.equal(model.statusText({ active: 2, waiting: 1, today: 3.456 }), 'Relay $(loading~spin) 2 active · $(bell-dot) 1 · $3.46 today');
    assert.equal(model.money(0.001), '<$0.01');
});

test('unknown job totals stay empty', () => {
    assert.deepEqual(model.totalsText(job({})), { short: '', tokens: '' });
    assert.deepEqual(model.totalsText(job({ totals: { cost_usd: null, seconds: 0, tokens: null } })), { short: '', tokens: '' });
    assert.deepEqual(model.totalsText(job({ totals: { cost_usd: '9', seconds: NaN, tokens: -1 } })), { short: '', tokens: '' });
    assert.match(model.totalsText(job({ totals: { cost_usd: 0.42, seconds: 75, tokens: 1200 } })).short, /^\$0\.42 · /);
});

test('counts changed files with the correct word', () => {
    assert.equal(model.changeCountText(job({})), '0 changed files');
    assert.equal(model.changeCountText(job({ changed_files: [' M a.txt'] })), '1 changed file');
});

test('the plan forecast names its basis and never guesses a cost', () => {
    const row = { basis: 'task', jobs: 12, median_cost_usd: 0.4, p90_cost_usd: 1.2, median_seconds: 90 };
    assert.match(model.forecastText({ forecast: [row] }, 0), /^usually \$0\.40, 90% below \$1\.20, .+ \(12 earlier jobs of this type\)$/);
    assert.match(model.forecastText({ forecast: [{ ...row, basis: 'model', median_cost_usd: null }] }, 0), /^cost not known.*jobs with this model\)$/);
    assert.equal(model.forecastText({ forecast: [{ ...row, basis: null }] }, 0), '');
    assert.equal(model.forecastText({}, 0), '');
});

test('usage filters stay one argument each and bad filters fail', () => {
    assert.deepEqual(model.usageArgs({}), ['usage', '--days=30']);
    assert.deepEqual(model.usageArgs({ days: 'all', provider: '', task: '--help' }), ['usage', '--all', '--task=--help']);
    for (const bad of [{ days: '0' }, { days: '7 --all' }, { days: 7 }, { task: ['a'] }, { project: 'x\0y' }, { task: 'x'.repeat(100_000) }]) {
        assert.throws(() => model.usageArgs(bad), /Select a valid/);
    }
});

test('worker text cannot end its block in the activity document', () => {
    const text = model.traceDocument({ available: true, steps: [
        { kind: 'message', text: '````\n# Not a heading' }, { kind: 'tool', name: 'read_file', input: 'a.txt', output: '', error: true },
    ] }, job({}));
    assert.ok(text.includes('`````\n````\n# Not a heading\n`````'));
    assert.match(text, /\(error\)[^]*\(no output\)/);
    assert.match(model.traceDocument({ available: false, reason: 'The transcript is gone.' }, job({})), /The transcript is gone\./);
});

test('validates the failure options and shows them in the plan', () => {
    const normalize = raw => model.normalizeOptions({ taskType: 'coding', ...raw }, ['coding']);
    assert.deepEqual(normalize({ failureOutput: null, diagnoseFailures: undefined }), { taskType: 'coding' });
    assert.deepEqual(normalize({ failureOutput: false, diagnoseFailures: true }),
        { taskType: 'coding', failureOutput: false, diagnoseFailures: true });
    assert.throws(() => normalize({ failureOutput: 'off' }), /Failure Output to true or false/);
    assert.throws(() => normalize({ diagnoseFailures: 1 }), /Diagnose Failures to true or false/);

    const two = ['claude', 'codex'];
    const wanted = { taskType: 'coding', maxAttempts: 3, diagnoseFailures: true };
    assert.ok(model.reviewPossible(wanted, two));
    assert.ok(!model.reviewPossible(wanted, ['claude', 'claude']));
    assert.ok(!model.reviewPossible({ ...wanted, maxAttempts: 2 }, two));
    assert.ok(!model.reviewPossible({ ...wanted, skipCheck: true }, two));

    // The runner plan has priority over the options, because it includes the dashboard settings.
    assert.deepEqual(model.planRetries({ failure_output: false, diagnose_failures: true }, { taskType: 'coding' }, two),
        ['Check output in retries: off', 'Failure review: on (adds one paid run after two failed attempts)']);
    assert.deepEqual(model.planRetries({ diagnose_failures: false }, { ...wanted, maxAttempts: 2 }, two),
        ['Check output in retries: runner default', 'Failure review: off (needs Max attempts 3 and two providers)']);
    assert.deepEqual(model.planRetries({}, wanted, two), ['Failure review: off (needs Relay runner 1.14.0 or later)']);
    assert.deepEqual(model.planRetries({ failure_output: true, diagnose_failures: false }, { ...wanted, skipCheck: true }, two), []);
});

test('shows the verdict of the failure review in the job facts', () => {
    const facts = diagnosis => model.workflowFacts(job({ diagnosis }));
    assert.deepEqual(facts({ status: 'completed', verdict: 'test', model: 'gpt-6.2-sol' }),
        ['Failure review: the check is wrong for this task (gpt-6.2-sol)']);
    assert.deepEqual(facts({ status: 'failed' }), ['Failure review: the reviewer gave no usable answer']);
    assert.deepEqual(facts({ status: 'unavailable' }), ['Failure review: no independent reviewer was available']);
    assert.deepEqual(facts({ status: 'completed', verdict: ['x'] }), ['Failure review: unknown verdict']);
    for (const value of [undefined, null, 'code', {}, { status: 1 }]) assert.deepEqual(facts(value), []);
});
