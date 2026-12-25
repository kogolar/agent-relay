const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { createRequire } = require('node:module');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { compileFunction } = require('node:vm');
const vscode = require('vscode');
const { dispatchArgs, follow, run: invoke } = require('../runner');
const { validPlan } = require('../model');

const COMMANDS = ['preview', 'runWithSelection', 'runForFile', 'runFromEditor', 'refresh', 'details', 'logs',
    'openChange', 'openWorktree', 'showChanges', 'applyWorktree', 'cancel', 'acceptJob', 'rejectJob', 'dashboard', 'orchestratorActivity',
    'activity', 'reviewJobs', 'usage'];

async function checkWorkflow(extension) {
    const subscriptions = [];
    const handlers = new Map();
    const log = [];
    const errors = [];
    const opened = [];
    const refused = [];
    const warnings = [];
    const worktreeCommands = [];
    const modalAnswers = [];
    const diffs = [];
    const links = [];
    const documents = new Map();
    let overview;
    let marks;
    let attention;
    const shown = [];
    let answer;
    let details;
    // Scripted answers for the Play flow: each quick pick takes the next function, then the stub records the items.
    const picks = [];
    const pickTitles = [];
    let confirmDetail;
    let tree;
    let treeChanged;
    const ready = new Promise(resolve => { treeChanged = resolve; });
    const output = {
        info: line => log.push(line), error: line => errors.push(line),
        warn() {}, show() {}, dispose() {},
    };
    // Capture the UI values without sending input to the editor or replacing the real Relay view.
    // Spreading the vscode namespace reads every getter, and proposed-API getters throw, so use proxies.
    const override = (target, values) => new Proxy(target, {
        get: (base, key) => key in values ? values[key] : Reflect.get(base, key),
    });
    const api = override(vscode, {
        window: override(vscode.window, {
            createOutputChannel: () => output,
            registerWebviewViewProvider(id, provider) {
                assert.equal(id, 'agentRelay.overview');
                overview = provider;
                return new vscode.Disposable(() => {});
            },
            registerFileDecorationProvider(provider) {
                marks = provider;
                return new vscode.Disposable(() => {});
            },
            async showTextDocument(uri) { shown.push(uri); },
            createTreeView(id, { treeDataProvider }) {
                if (id === 'agentRelay.attention') {
                    attention = { provider: treeDataProvider, view: { onDidChangeVisibility: () => new vscode.Disposable(() => {}), dispose() {} } };
                    return attention.view;
                }
                tree = treeDataProvider;
                const subscription = tree.onDidChangeTreeData(treeChanged);
                return {
                    visible: false,
                    onDidChangeVisibility: () => new vscode.Disposable(() => {}),
                    dispose: () => subscription.dispose(),
                };
            },
            async showQuickPick(items, options) {
                if (!picks.length) { details = items; return undefined; }
                pickTitles.push(options?.title ?? options?.placeHolder);
                return picks.shift()(await items);
            },
            async showInputBox(options) {
                return options?.title === 'Local check command' ? '["python3", "-c", "pass"]' : 'preview';
            },
            async showWorkspaceFolderPick() { return vscode.workspace.workspaceFolders[0]; },
            async showInformationMessage(_message, options) {
                if (options?.modal) {
                    confirmDetail = options.detail;
                    if (modalAnswers.length) return modalAnswers.shift();
                }
                return answer;
            },
            async showErrorMessage(message) { refused.push(message); },
            async showWarningMessage(message) { warnings.push(message); return answer; },
        }),
        env: override(vscode.env, { async openExternal(uri) { links.push(uri.toString()); return true; } }),
        workspace: override(vscode.workspace, {
            registerTextDocumentContentProvider(scheme, provider) {
                documents.set(scheme, provider);
                return new vscode.Disposable(() => {});
            },
        }),
        commands: override(vscode.commands, {
            executeCommand(id, ...args) {
                if (id === 'agentRelay.openWorktree') {
                    worktreeCommands.push(args);
                    return Promise.resolve();
                }
                if (id === 'vscode.diff') { diffs.push(args); return Promise.resolve(); }
                if (id !== 'vscode.openFolder') return vscode.commands.executeCommand(id, ...args);
                opened.push(args);
                return Promise.resolve();
            },
            registerCommand(id, handler) {
                handlers.set(id, handler);
                return new vscode.Disposable(() => handlers.delete(id));
            },
        }),
    });
    const filename = path.join(extension.extensionPath, 'extension.js');
    const load = createRequire(filename);
    const evaluate = async (file, modules) => {
        const entry = { exports: {} };
        compileFunction(await fs.readFile(file, 'utf8'), ['require', 'module'], { filename: file })(
            name => modules[name] ?? load(name), entry);
        return entry;
    };
    const usage = await evaluate(path.join(extension.extensionPath, 'usage.js'), { vscode: api });
    const entry = await evaluate(filename, { vscode: api, './usage': usage.exports });
    try {
        const stored = new Map();
        const workspaceState = { get: key => stored.get(key), update: async (key, value) => { stored.set(key, value); } };
        entry.exports.activate({ extension, extensionPath: extension.extensionPath, subscriptions, workspaceState, globalState: workspaceState });
        await ready;
        const chat = tree.getChildren().find(item => item.kind === 'orchestrator');
        const chatItem = tree.getTreeItem(chat);
        assert.deepEqual([chatItem.label, chatItem.description, chatItem.contextValue],
            ['Orchestrator · claude', '1 job', 'orchestrator']);
        const [planner] = tree.getChildren(chat);
        assert.equal(tree.getTreeItem(planner).label, 'planner · 44444444');
        assert.equal(tree.getParent(planner), chat);
        await handlers.get('agentRelay.orchestratorActivity')(chat);
        assert.match(links[0] ?? '', new RegExp(`^http://127\\.0\\.0\\.1:\\d+/#orchestrator(=|%3D)${'4'.repeat(32)}$`));
        const element = tree.getChildren().find(item => item.id === '1'.repeat(32));
        assert.ok(element, 'Show the worktree step in its original workspace.');
        const item = tree.getTreeItem(element);
        const skip = 'Skipped: result_invalid (blocked by build_API)';
        assert.equal(item.label, 'check_API · tests fast · 11111111');
        assert.equal(item.iconPath.id, 'debug-step-over');
        assert.equal(item.description, 'skipped');
        assert.equal(item.contextValue, 'job.finished');
        assert.ok(item.tooltip.split('\n').includes(skip));
        await handlers.get('agentRelay.details')(element);
        assert.ok(details?.some(row => row.label === skip));
        await handlers.get('agentRelay.logs')(element);
        assert.ok(log.some(line => line.endsWith(skip)));
        assert.deepEqual(errors, []);
        assert.deepEqual(refused, []);
        // The smoke test has one chat outside Relay, and no Relay job has a cost today.
        await until(() => warnings.length);
        assert.equal(warnings.length, 1);
        assert.match(warnings.pop(), /^Relay jobs and your other chats cost \$2\.00 today \(\$0\.00 and \$2\.00\)\. Your alert is set to \$1\.00\./);
        const worktree = await fs.realpath(path.join(process.env.AGY_ORCHESTRATOR_CACHE_DIR, 'worktrees/check_API'));
        await handlers.get('agentRelay.openWorktree')(element);
        assert.equal(opened.length, 1, 'Open the worktree of a workflow step in a new window.');
        assert.equal(opened[0][0].fsPath, worktree);
        assert.deepEqual(opened[0][1], { forceNewWindow: true });
        await handlers.get('agentRelay.openWorktree')({ job_id: '3'.repeat(32) });
        assert.equal(opened.length, 1, 'Refuse a worktree outside the cache.');
        assert.deepEqual(refused, ['Relay cannot open this worktree.']);
        assert.deepEqual(errors, ['Relay cannot open this worktree.']);
        // The prompt for a file in a worktree starts the command only when the user selects its button.
        const change = { entry: '?? changed.txt', code: '??' };
        await handlers.get('agentRelay.openChange')({ job: element.job, change });
        assert.equal(worktreeCommands.length, 0, 'Do not open a worktree without the button.');
        answer = 'Open Worktree';
        await handlers.get('agentRelay.openChange')({ job: element.job, change });
        assert.equal(worktreeCommands.length, 1, 'Open the worktree when the user selects the button.');
        assert.equal(worktreeCommands[0][0].job.job_id, '1'.repeat(32));
        assert.deepEqual(errors, ['Relay cannot open this worktree.'], 'The prompt branch reports no new error.');
        assert.deepEqual(refused, ['Relay cannot open this worktree.']);
        assert.deepEqual(warnings, [], 'The workflow checks must show no warnings.');
        const runner = { python: vscode.workspace.getConfiguration('agentRelay').get('pythonPath'),
            script: vscode.workspace.getConfiguration('agentRelay').get('runnerPath') };
        const cwd = await fs.realpath(vscode.workspace.workspaceFolders[0].uri.fsPath);
        await checkOverview(overview, links, refused);
        for (const [command, expected] of [['acceptJob', 'completed'], ['rejectJob', 'rejected']]) {
            const result = await invoke(runner, dispatchArgs('dispatch', cwd, ['claude'], ['true']), { input: 'finish' });
            assert.equal(result.data.status, 'awaiting_acceptance');
            await handlers.get('agentRelay.refresh')();
            const awaiting = tree.getChildren().find(row => row.id === result.data.job_id);
            assert.equal(tree.getTreeItem(awaiting).contextValue, 'job.awaiting');
            const children = tree.getChildren(awaiting);
            assert.ok(children.some(row => row.kind === 'attempt'));
            const changes = children.find(row => row.kind === 'changes');
            if (command === 'acceptJob') {
                assert.ok(changes, 'The first job writes a new file.');
                assert.ok(tree.getChildren(changes).some(row => row.change.file === 'changed.txt'));
                const [waiting] = attention.provider.getChildren();
                assert.equal(waiting.job.job_id, result.data.job_id);
                assert.match(attention.provider.getTreeItem(waiting).description, /(^| · )review( · |$)/);
                assert.equal(attention.view.badge.value, attention.provider.getChildren().length);
                const changed = vscode.Uri.file(path.join(cwd, 'changed.txt'));
                const mark = await until(() => marks.provideFileDecoration(changed));
                assert.equal(mark.badge, 'R');
                await handlers.get('agentRelay.activity')(awaiting);
                assert.equal(shown.length, 1);
                assert.match(documents.get('relay-activity').provideTextDocumentContent(shown[0]), /^# coding · [^]*transcript is not on this computer/);
            }

            answer = 'Reject Job';
            await handlers.get(`agentRelay.${command}`)(awaiting);
            assert.equal((await invoke(runner, ['status', result.data.job_id])).data.status, expected);
            const finished = tree.getChildren().find(row => row.id === result.data.job_id);
            assert.equal(tree.getTreeItem(finished).contextValue, 'job.finished');
        }
        assert.deepEqual(errors, ['Relay cannot open this worktree.']);
        const several = [];
        for (let index = 0; index < 2; index++) {
            several.push((await invoke(runner, dispatchArgs('dispatch', cwd, ['claude'], ['true']), { input: 'finish' })).data.job_id);
        }
        picks.push(items => items.filter(item => several.includes(item.job.job_id)));
        answer = 'Accept All';
        await handlers.get('agentRelay.reviewJobs')();
        for (const id of several) assert.equal((await invoke(runner, ['status', id])).data.status, 'completed');
        pickTitles.length = 0;
        await checkTaskTypePick(handlers, picks, pickTitles, () => confirmDetail, value => { answer = value; }, refused);
        const { data: before } = await invoke(runner, ['jobs']);
        const existing = new Set(before.map(job => job.job_id));
        answer = 'Run Job';
        picks.push(items => items.filter(item => item.provider === 'claude'),
            items => items.find(item => item.id === 'tests_fast'),
            items => items.find(item => item.custom));
        await handlers.get('agentRelay.preview')();
        const dispatched = await waitForJob(runner, job => !existing.has(job.job_id) && job.status === 'awaiting_acceptance');
        assert.equal(dispatched.task, 'tests_fast');
        assert.equal(dispatched.provider, 'claude');
        modalAnswers.push('Change Options', 'Run Job');
        picks.push(items => items.filter(item => item.provider === 'claude'),
            items => items.find(item => item.id === 'tests_fast'),
            items => items.find(item => item.skipCheck),
            items => items.find(item => item.key === 'taskType'),
            items => items.find(item => item.id === 'tests_fast'),
            items => items.find(item => item.key === 'done'));
        await handlers.get('agentRelay.preview')();
        assert.match(confirmDetail, /Check: skipped/);
        assert.match(confirmDetail, /Max attempts: 1/);
        const skipped = await waitForJob(runner, job => job.verification_skipped === true && job.status === 'awaiting_acceptance');
        assert.equal(skipped.verified, false);
        assert.equal(skipped.attempts.length, 1);
        answer = undefined;
        picks.push(items => items.filter(item => item.provider === 'claude'),
            items => items.find(item => item.id === 'tests_fast'),
            items => { assert.equal(items[0].description, 'Last used'); assert.equal(items[0].skipCheck, true); return undefined; });
        await handlers.get('agentRelay.preview')();

        assert.deepEqual(errors, ['Relay cannot open this worktree.']);
        // The failure review appears only after the job has three attempts and two providers. This plan does not run.
        modalAnswers.push('Change Options', 'Close');
        picks.push(items => items.filter(item => ['claude', 'codex'].includes(item.provider)),
            items => items.find(item => item.id === 'tests_fast'),
            items => items.find(item => item.custom),
            items => {
                assert.ok(!items.some(item => item.key === 'diagnoseFailures'));
                return items.find(item => item.key === 'maxAttempts');
            },
            items => items.find(item => item.value === 3),
            items => items.find(item => item.key === 'failureOutput'),
            items => items.find(item => item.value === false),
            items => items.find(item => item.key === 'diagnoseFailures'),
            items => items.find(item => item.value === true),
            items => items.find(item => item.key === 'done'));
        await handlers.get('agentRelay.preview')();
        assert.match(confirmDetail, /Check output in retries: off\nFailure review: on/, JSON.stringify({ errors, remainingPicks: picks.length }));
        // Start a worktree through the same options flow as a normal job.
        modalAnswers.push('Change Options', 'Run Job');
        picks.push(items => items.filter(item => item.provider === 'claude'),
            items => items.find(item => item.id === 'tests_fast'),
            items => items.find(item => item.custom),
            items => items.find(item => item.key === 'worktree'),
            items => items.find(item => item.value === true),
            items => items.find(item => item.key === 'done'));
        await handlers.get('agentRelay.preview')();
        assert.match(confirmDetail, /Workspace: new worktree/, JSON.stringify({ errors, pickTitles, remainingPicks: picks.length }));
        const worktreeJob = await waitForJob(runner, job => job.origin_cwd === cwd && job.status === 'awaiting_acceptance');
        assert.ok(worktreeJob.base_commit);
        assert.notEqual(worktreeJob.cwd, cwd);
        await handlers.get('agentRelay.refresh')();
        const worktreeRow = tree.getChildren().find(row => row.id === worktreeJob.job_id);
        assert.equal(tree.getTreeItem(worktreeRow).contextValue, 'job.awaiting.worktree');
        const changedFiles = tree.getChildren(worktreeRow).find(row => row.kind === 'changes');
        const file = tree.getChildren(changedFiles).find(row => row.change.file === 'changed.txt');
        await handlers.get('agentRelay.openChange')(file);
        assert.equal(diffs.length, 1);
        assert.equal(documents.get('relay-worktree').provideTextDocumentContent(diffs[0][0]), '');
        assert.equal(documents.get('relay-worktree').provideTextDocumentContent(diffs[0][1]), 'verified');
        answer = 'Apply Changes';
        await handlers.get('agentRelay.applyWorktree')(worktreeRow);
        assert.match(errors.at(-1), /Cannot apply the worktree changes/);
        // Remove the conflicting file in this isolated test workspace and try again.
        await fs.unlink(path.join(cwd, 'changed.txt'));
        await handlers.get('agentRelay.applyWorktree')(worktreeRow);
        assert.equal(await fs.readFile(path.join(cwd, 'changed.txt'), 'utf8'), 'verified');
        assert.equal(errors.length, 2);
    } finally {
        for (const subscription of subscriptions.reverse()) subscription.dispose();
    }
}

async function until(read) {
    for (let attempt = 0; attempt < 100; attempt++) {
        const value = read();
        if (value) return value;
        await delay(50);
    }
    throw new Error('The expected value did not appear.');
}

// The page gets a strict policy, and each message from it gets a check.
async function checkOverview(overview, links, refused) {
    const received = [];
    let send;
    const webview = {
        cspSource: 'https://webview.example', options: {}, html: '',
        asWebviewUri: uri => uri,
        onDidReceiveMessage(handler) { send = handler; return new vscode.Disposable(() => {}); },
        async postMessage(message) { received.push(message); return true; },
    };
    await overview.resolveWebviewView({ webview, onDidDispose: () => new vscode.Disposable(() => {}) });
    assert.match(webview.html, /default-src 'none'; style-src https:\/\/webview\.example; script-src 'nonce-[\w+/=]+'/);
    assert.doesNotMatch(webview.html, /unsafe-|<script(?! nonce)/);
    assert.match(webview.html, /usage_view\.js/);
    await send({ type: 'ready' });
    const report = received.find(message => message.type === 'report')?.report;
    assert.equal(report.days, 30);
    assert.ok(report.attention && report.groups.model);
    const [opened, errors] = [links.length, refused.length];
    for (const message of [{ type: 'openJob', id: '../x' }, { type: 'openJobs', ids: ['--help'] }, { type: 'saveCsv', content: 'x', name: '../x.csv' },
        { type: 'unknown' }, null]) await send(message);
    assert.deepEqual([links.length, refused.length], [opened, errors], 'Ignore messages that are not valid.');
    await send({ type: 'openJob', id: 'f'.repeat(32) });
    assert.match(links.at(-1), /#job(=|%3D)f{32}$/, 'Open a job of another project in the dashboard.');
}

// The Play button asks for the task type, Enter keeps the setting, and the plan uses the chosen type.
async function checkTaskTypePick(handlers, picks, pickTitles, confirmDetail, setAnswer, refused) {
    const claude = items => items.filter(item => item.provider === 'claude');
    const verifier = items => items.find(item => item.args && !item.skipCheck) ?? items.find(item => item.custom);
    setAnswer(undefined);
    let offered;
    picks.push(claude, items => { offered = items; return items.find(item => item.id === 'orchestration'); }, verifier);
    await handlers.get('agentRelay.preview')();
    assert.deepEqual(pickTitles.splice(0), [
        'Select the providers that can receive the task', 'Task type', 'Local check command',
    ], `The Play flow stopped early: ${JSON.stringify(refused.slice(1))}`);
    assert.equal(offered[0].id, 'coding', 'Show the Task Type setting first, so Enter keeps it.');
    assert.ok(offered[0].description.startsWith('current'));
    assert.ok(confirmDetail().split('\n').includes('Task type: orchestration'), 'Plan the job with the chosen type.');

    picks.push(claude, () => undefined);
    await handlers.get('agentRelay.preview')();
    assert.deepEqual(pickTitles.splice(0), ['Select the providers that can receive the task', 'Task type']);
    assert.equal(picks.length, 0, 'Esc on the task type stops the job before the task and the check.');
}

async function waitForJob(runner, predicate) {
    for (let attempt = 0; attempt < 100; attempt++) {
        const { data: jobs } = await invoke(runner, ['jobs']);
        const job = jobs.find(predicate);
        if (job) return job;
        await delay(100);
    }
    throw new Error('The expected job state was not recorded.');
}

async function run() {
    const phase = process.env.ORCHESTRATOR_EXTENSION_TEST_PHASE;
    assert.ok(['restricted', 'start', 'cancel'].includes(phase), 'Select a smoke test phase.');
    const extension = vscode.extensions.getExtension('kogolar.relay-agents');
    if (phase === 'restricted') {
        assert.equal(vscode.workspace.isTrusted, false);
        assert.ok(!extension?.isActive, 'The orchestrator must stay inactive in Restricted Mode.');
        assert.ok(!(await vscode.commands.getCommands()).includes('agentRelay.preview'));
        const cache = process.env.AGY_ORCHESTRATOR_CACHE_DIR;
        await fs.mkdir(cache, { recursive: true });
        await fs.writeFile(path.join(cache, 'restricted-ok'), '');
        console.log('Orchestrator smoke test: verified Restricted Mode.');
        return;
    }
    assert.equal(vscode.workspace.isTrusted, true, 'Open the isolated smoke test workspace as trusted.');
    const cwd = await fs.realpath(vscode.workspace.workspaceFolders[0].uri.fsPath);
    const config = vscode.workspace.getConfiguration('agentRelay');
    const runner = { python: config.get('pythonPath'), script: config.get('runnerPath') };
    const sidebar = 'workbench.view.extension.agentRelay';
    assert.ok((await vscode.commands.getCommands()).includes(sidebar), 'The Activity Bar must have a Relay view.');
    await vscode.commands.executeCommand(sidebar);
    await extension.activate();
    await vscode.commands.executeCommand('agentRelay.refresh');
    const registered = await vscode.commands.getCommands(true);
    for (const command of COMMANDS) {
        assert.ok(registered.includes(`agentRelay.${command}`), `Register agentRelay.${command}.`);
    }

    if (phase === 'start') {
        await checkWorkflow(extension);
        const verify = ['python3', '-c', 'from pathlib import Path; assert Path("changed.txt").is_file()'];
        const preview = await invoke(runner, dispatchArgs('plan', cwd, ['claude'], verify), { input: 'preview' });
        assert.equal(preview.data.plan[0][0], 'claude');
        // The runner must accept every option flag that the extension can send.
        const options = {
            taskType: 'tests_fast', maxAttempts: 1, maxCostUsd: 5,
            preferredModel: 'claude-sonnet-5-6', preferredEffort: 'high',
        };
        const limited = await invoke(runner, dispatchArgs('plan', cwd, ['claude'], verify, options), { input: 'preview' });
        assert.equal(limited.code, 0);
        assert.ok(validPlan(limited.data, ['claude']));
        assert.equal(limited.data.plan.length, 1);
        assert.deepEqual(limited.data.limits, { cost_usd: 5 });

        const finished = await invoke(runner, dispatchArgs('dispatch', cwd, ['claude'], verify), {
            detached: true, input: 'finish',
        });
        assert.equal(finished.data.status, 'awaiting_acceptance');
        assert.equal(finished.data.verified, true);
        assert.ok((await waitForJob(runner, job => job.job_id === finished.data.job_id))
            .changed_files.includes('?? changed.txt'));

        // The next launch checks this job after the first extension host exits.
        const args = [...dispatchArgs('dispatch', cwd, ['claude'], verify), '--max-job-seconds', '90'];
        void invoke(runner, args, { detached: true, input: 'hold' }).catch(error => {
            console.error(error.message);
            process.exitCode = 1;
        });
        await waitForJob(runner, job => job.status === 'running');
        console.log('Orchestrator smoke test: verified a completed job and left one job running.');
        await fs.writeFile(path.join(process.env.AGY_ORCHESTRATOR_CACHE_DIR, 'start-ok'), '');
        return;
    }

    const active = await waitForJob(runner, job => job.status === 'running');
    // The logs command depends on `watch`: one JSON record for each change, and exit when the job ends.
    let latest;
    const watcher = follow(runner, ['watch', active.job_id], record => { latest = record; });
    await vscode.commands.executeCommand('agentRelay.cancel', active);
    await waitForJob(runner, job => job.job_id === active.job_id && job.status === 'cancelled');
    assert.deepEqual(await watcher.done, { code: 0, signal: null });
    assert.equal(latest.job_id, active.job_id);
    assert.equal(latest.status, 'cancelled');
    assert.ok(latest.activity.some(entry => entry.status === 'running'));
    console.log('Orchestrator smoke test: recovered the active job and confirmed cancellation.');
    await fs.writeFile(path.join(process.env.AGY_ORCHESTRATOR_CACHE_DIR, 'cancel-ok'), '');
}

module.exports = { async run() {
    try {
        await run();
    } catch (error) {
        const cache = process.env.AGY_ORCHESTRATOR_CACHE_DIR;
        await fs.writeFile(path.join(cache, 'smoke-error.txt'), error.stack ?? String(error));
        throw error;
    }
} };
