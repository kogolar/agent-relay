// @ts-check
'use strict';

const vscode = require('vscode');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { setTimeout: delay } = require('node:timers/promises');
const {
    inWorkspace, dispatchArgs, follow, jobsDirectory, locateRunner, OUTSIDE_WORKSPACE, parseVerifier, relayWorktree,
    resolveChangedFile, run, start, supportsFailureOptions, supportsOutsideAntigravity, worktreeDestination, requireWorktreeFeatures, supportsUsage,
} = require('./runner');
const model = require('./model');
const { createUsage } = require('./usage');

const { ACTIVE, AWAITING_STEP_APPROVAL, JOB_ID, jobTitle, label, verification } = model;
const SETTINGS = 'agentRelay';
const PROVIDER_LABELS = { claude: 'Claude', codex: 'Codex', gemini: 'Gemini' };
const VERIFIER_FILES = ['package.json', 'Makefile', 'pubspec.yaml'];
const READ_LIMIT = 1024 * 1024;
// Older results are most probably in a commit already, so a mark in the Explorer would only distract.
const DECORATION_AGE = 24 * 60 * 60 * 1000;

async function workspacePaths() {
    const folders = (vscode.workspace.workspaceFolders ?? []).filter(folder => folder.uri.scheme === 'file');
    return Promise.all(folders.map(folder => fsp.realpath(folder.uri.fsPath)));
}

async function readJob(runner, id, roots) {
    if (typeof id !== 'string' || !JOB_ID.test(id)) throw new Error('Select a valid job in the Jobs view.');
    const { code, data } = await run(runner, ['status', id]);
    roots ??= await workspacePaths();
    if (code !== 0 || !model.validJob(data) || data.job_id !== id ||
        !inWorkspace(data, roots)) {
        throw new Error('The job is unavailable in this workspace. Refresh the Jobs view.');
    }
    return data;
}

function taskCatalog(context) {
    const property = context.extension.packageJSON?.contributes?.configuration?.properties?.[`${SETTINGS}.taskType`];
    const ids = Array.isArray(property?.enum) ? property.enum : ['coding'];
    const descriptions = Array.isArray(property?.enumDescriptions) ? property.enumDescriptions : [];
    return ids.map((id, index) => ({ id, description: descriptions[index] ?? '' }));
}

function settingsOptions(catalog, runner) {
    const settings = vscode.workspace.getConfiguration(SETTINGS);
    return model.normalizeOptions({
        taskType: settings.get('taskType'),
        maxAttempts: settings.get('maxAttempts'),
        failureOutput: settings.get('failureOutput'),
        diagnoseFailures: settings.get('diagnoseFailures'),
        maxCostUsd: settings.get('maxJobCostUsd'),
        attemptTimeoutMinutes: settings.get('attemptTimeoutMinutes'),
        preferredModel: settings.get('preferredModel'),
        preferredEffort: settings.get('preferredEffort'),
        hostProvider: settings.get('hostProvider'),
        hostReservePercent: settings.get('hostReservePercent'),
        allowUnknownHostQuota: settings.get('allowUnknownHostQuota'),
        outsideAntigravity: !model.isAntigravityEditor(vscode.env.appName) && supportsOutsideAntigravity(runner.version),
    }, catalog.map(task => task.id));
}

async function modelCatalog(runner) {
    const { code, data } = await run(runner, ['capabilities']);
    if (code !== 0 || !data || typeof data !== 'object' || Array.isArray(data)) {
        throw new Error('The runner returned an invalid model list. Check the runner version.');
    }
    return Object.entries(data)
        .filter(([, info]) => model.PROVIDERS.includes(info?.provider))
        .map(([id, info]) => ({
            id,
            provider: info.provider,
            name: typeof info.display_name === 'string' ? info.display_name : id,
            efforts: Array.isArray(info.supported_efforts)
                ? info.supported_efforts.filter(effort => model.EFFORTS.includes(effort)) : model.EFFORTS,
        }));
}

function selectedJobId(item) {
    return item?.job?.job_id ?? item?.job_id;
}

async function selectJob(jobs, item, activeOnly = false) {
    const id = selectedJobId(item);
    if (id) return id;
    /** @type {{label: string, description: string, id: string}[]} */
    const choices = jobs.filter(job => !activeOnly || ACTIVE.has(job.status))
        .map(job => ({ label: jobTitle(job), description: label(job.status), id: job.job_id }));
    if (!choices.length) {
        await vscode.window.showInformationMessage(activeOnly ? 'No active jobs.' : 'No jobs in this workspace.');
        return;
    }
    return (await vscode.window.showQuickPick(choices, { placeHolder: 'Select a job' }))?.id;
}

async function gitApi() {
    const extension = vscode.extensions.getExtension('vscode.git');
    if (!extension) return undefined;
    const exports = extension.isActive ? extension.exports : await extension.activate();
    return exports?.enabled ? exports.getAPI(1) : undefined;
}

function isWorktreeJob(job) {
    return typeof job.origin_cwd === 'string' && job.origin_cwd !== '' && job.origin_cwd !== job.cwd;
}

async function openChange(job, change, openWorktreeDiff) {
    if (!model.validJob(job) || typeof change?.entry !== 'string') {
        throw new Error('Select a changed file in the Jobs view.');
    }
    if (isWorktreeJob(job) && job.base_commit && !ACTIVE.has(job.status)) {
        await openWorktreeDiff(job, change);
        return;
    }
    let target;
    try {
        target = await resolveChangedFile(job.cwd, change.entry, await workspacePaths());
    } catch (error) {
        if (error?.code !== OUTSIDE_WORKSPACE || !isWorktreeJob(job)) throw error;
        const choice = await vscode.window.showInformationMessage(
            'This file is in a Relay worktree. Open the worktree to see the diff.', 'Open Worktree');
        // Only this button starts the command. The command reads the job again and checks the path.
        if (choice === 'Open Worktree') await vscode.commands.executeCommand(`${SETTINGS}.openWorktree`, { job });
        return;
    }
    const uri = vscode.Uri.file(target.path);
    const git = await gitApi();
    // Added and untracked files have no HEAD version, so the file itself is the whole change.
    const added = /[A?]/.test(change.code);
    if (git && !added) {
        const head = git.toGitUri(uri, 'HEAD');
        if (target.deleted) {
            await vscode.window.showTextDocument(head, { preview: true });
            return;
        }
        await vscode.commands.executeCommand('vscode.diff', head, uri, `${path.basename(target.path)} (HEAD ↔ Working Tree)`);
        return;
    }
    if (target.deleted) throw new Error('The file was deleted. Check the change in Source Control.');
    await vscode.window.showTextDocument(uri);
}

async function showDetails(job, openWorktreeDiff) {
    /** @type {vscode.QuickPickItem & {change?: ReturnType<typeof model.changeEntries>[number]}} */
    const summary = {
        label: label(job.status),
        description: verification(job),
        detail: [job.model, job.status === 'skipped' ? '' : label(job.stop_reason)].filter(Boolean).join(' · '),
    };
    const facts = model.workflowFacts(job).map(fact => ({ label: fact }));
    const changes = model.changeEntries(job).map(change => ({ label: change.file, description: change.code, change }));
    /** @type {(vscode.QuickPickItem & {change?: ReturnType<typeof model.changeEntries>[number]})[]} */
    const items = [summary, ...facts, ...changes];
    const selected = await vscode.window.showQuickPick(items, {
        title: jobTitle(job),
        placeHolder: changes.length ? 'Select a changed file to see its diff' : 'This job has no changed files to open',
    });
    if (selected?.change) await openChange(job, selected.change, openWorktreeDiff);
}

async function detectVerifiers(cwd) {
    const names = await fsp.readdir(cwd);
    /** @type {Record<string, string>} */
    const contents = {};
    for (const name of VERIFIER_FILES) {
        if (!names.includes(name)) continue;
        const file = path.join(cwd, name);
        const stat = await fsp.stat(file);
        if (stat.isFile() && stat.size <= READ_LIMIT) contents[name] = await fsp.readFile(file, 'utf8');
    }
    return model.suggestVerifiers(names, contents);
}

function validateVerifier(value) {
    try {
        parseVerifier(value);
    } catch (error) {
        return error.message;
    }
}

async function pickVerifier(context, output, cwd) {
    const key = `verifier:${cwd}`;
    const stored = context.workspaceState.get(key);
    let last;
    const lastSkipped = stored?.skipCheck === true;
    if (stored !== undefined && !lastSkipped) {
        try {
            last = parseVerifier(JSON.stringify(stored));
        } catch (error) {
            output.warn(`Ignored the saved check command for ${cwd}: ${error.message}`);
        }
    }
    let suggestions = [];
    try {
        suggestions = await detectVerifiers(cwd);
    } catch (error) {
        output.warn(`Could not detect check commands in ${cwd}: ${error.message}`);
    }
    const seen = new Set();
    /** @type {(vscode.QuickPickItem & {args?: string[], custom?: boolean, skipCheck?: boolean})[]} */
    const items = [];
    const add = (args, description) => {
        const text = JSON.stringify(args);
        if (seen.has(text)) return;
        seen.add(text);
        items.push({ label: args.join(' '), description, detail: text, args });
    };
    if (last) add(last, 'Last used');
    const skipItem = { label: 'Skip check (review the result yourself)', description: lastSkipped ? 'Last used' : 'One attempt. No local verification.', args: ['true'], skipCheck: true };
    if (lastSkipped) items.unshift(skipItem);
    for (const args of suggestions) add(args, 'Detected');
    if (!lastSkipped) items.push(skipItem);
    items.push({ label: '$(edit) Enter a command…', alwaysShow: true, custom: true });
    const choice = await vscode.window.showQuickPick(items, {
        title: 'Local check command',
        placeHolder: 'The runner runs this check after the worker. A failed check starts a retry.',
    });
    if (!choice) return;
    let verify = choice.args;
    if (choice.custom) {
        const input = await vscode.window.showInputBox({
            title: 'Local check command',
            prompt: 'Enter a JSON array with the command and its arguments.',
            value: JSON.stringify(last ?? suggestions[0] ?? ['npm', 'test']),
            placeHolder: '["npm", "test"]',
            validateInput: validateVerifier,
        });
        if (input === undefined) return;
        verify = parseVerifier(input);
    }
    await context.workspaceState.update(key, choice.skipCheck ? { skipCheck: true } : verify);
    return { verify, skipCheck: choice.skipCheck === true };
}

/** @returns {Promise<string | undefined>} undefined when the user cancels the pick. */
async function pickTaskType(catalog, current) {
    const task = await vscode.window.showQuickPick(model.taskTypeItems(catalog, current), {
        title: 'Task type', placeHolder: 'The router uses the task type to select the model.', matchOnDescription: true,
    });
    return task?.id;
}

/** @returns {Promise<{ label: string, value: boolean | undefined } | undefined>} undefined when the user cancels the pick. */
async function pickSwitch(title, placeHolder) {
    return vscode.window.showQuickPick([
        { label: 'Runner default', value: undefined }, { label: 'On', value: true }, { label: 'Off', value: false },
    ], { title, placeHolder });
}

async function editOptions(options, catalog, runner, providers) {
    let current = { ...options };
    let models;
    const taskIds = catalog.map(task => task.id);
    for (;;) {
        const items = [
            { label: 'Task type', description: label(current.taskType), key: 'taskType' },
            { label: 'Workspace', description: current.worktree ? 'New worktree' : 'Current folder', key: 'worktree' },
            ...(current.skipCheck ? [] : [{ label: 'Max attempts', description: String(current.maxAttempts ?? 'runner default'), key: 'maxAttempts' }]),
            ...(!current.skipCheck && supportsFailureOptions(runner.version)
                ? [{ label: 'Check output in retries', description: model.choiceText(current.failureOutput), key: 'failureOutput' }] : []),
            ...(supportsFailureOptions(runner.version) && model.reviewPossible(current, providers)
                ? [{ label: 'Failure review', description: model.choiceText(current.diagnoseFailures), key: 'diagnoseFailures' }] : []),
            {
                label: 'Max job cost (USD)', key: 'maxCostUsd',
                description: current.maxCostUsd === undefined ? 'no limit' : `$${current.maxCostUsd}`,
            },
            {
                label: 'Attempt timeout (minutes)', key: 'attemptTimeoutMinutes',
                description: current.attemptTimeoutMinutes === undefined ? 'runner default' : `${current.attemptTimeoutMinutes} minutes`,
            },
            { label: 'Preferred model', description: current.preferredModel ?? 'router choice', key: 'preferredModel' },
            ...(current.preferredModel
                ? [{ label: 'Preferred effort', description: current.preferredEffort ?? 'model default', key: 'preferredEffort' }]
                : []),
            { label: '$(check) Done', key: 'done', alwaysShow: true },
        ];
        const choice = await vscode.window.showQuickPick(items, {
            title: 'Job options', placeHolder: 'Select an option to change it. These changes apply to this job only.',
        });
        if (!choice || choice.key === 'done') return current;
        if (choice.key === 'taskType') {
            const taskType = await pickTaskType(catalog, current.taskType);
            if (taskType) current.taskType = taskType;
        } else if (choice.key === 'worktree') {
            const item = await vscode.window.showQuickPick([
                { label: 'Current folder', value: false }, { label: 'New Git worktree', value: true },
            ], { title: 'Workspace' });
            if (item) current.worktree = item.value;
        } else if (choice.key === 'maxAttempts') {
            const attempts = await vscode.window.showQuickPick([
                { label: 'Runner default', value: undefined },
                ...[1, 2, 3].map(value => ({ label: String(value), value })),
            ], { title: 'Max attempts' });
            if (attempts) current.maxAttempts = attempts.value;
        } else if (choice.key === 'failureOutput') {
            const picked = await pickSwitch('Check output in retries',
                'A retry gets a redacted part of the failed check output. Select Off if your check prints private data.');
            if (picked) current.failureOutput = picked.value;
        } else if (choice.key === 'diagnoseFailures') {
            const picked = await pickSwitch('Failure review',
                'After two failed attempts, a different provider looks for the cause. This adds one paid run.');
            if (picked) current.diagnoseFailures = picked.value;
        } else if (choice.key === 'maxCostUsd') {
            const cost = await vscode.window.showInputBox({
                title: 'Max job cost (USD)',
                prompt: 'Leave empty for no limit.',
                value: current.maxCostUsd === undefined ? '' : String(current.maxCostUsd),
                validateInput: value => !value.trim() || (Number.isFinite(Number(value)) && Number(value) > 0)
                    ? undefined : 'Enter a positive number, or leave it empty.',
            });
            if (cost !== undefined) current.maxCostUsd = cost.trim() ? Number(cost) : undefined;
        } else if (choice.key === 'attemptTimeoutMinutes') {
            const minutes = await vscode.window.showInputBox({
                title: 'Attempt timeout (minutes)',
                prompt: 'The time limit for each try. Leave empty to use the dashboard setting or the runner default of 120 minutes.',
                value: current.attemptTimeoutMinutes === undefined ? '' : String(current.attemptTimeoutMinutes),
                validateInput: value => !value.trim() || (Number.isInteger(Number(value)) && Number(value) >= 1)
                    ? undefined : 'Enter a whole number of 1 or more, or leave it empty.',
            });
            if (minutes !== undefined) current.attemptTimeoutMinutes = minutes.trim() ? Number(minutes) : undefined;
        } else if (choice.key === 'preferredModel') {
            models ??= await modelCatalog(runner);
            const picked = await vscode.window.showQuickPick([
                { label: 'Router choice', id: undefined },
                ...models.filter(item => providers.includes(item.provider))
                    .map(item => ({ label: item.id, description: `${item.name} · ${PROVIDER_LABELS[item.provider]}`, id: item.id })),
            ], { title: 'Preferred model', placeHolder: 'The router tries this model first when it passes the routing checks.' });
            if (picked) {
                current.preferredModel = picked.id;
                const efforts = models.find(item => item.id === picked.id)?.efforts ?? [];
                if (!picked.id || !efforts.includes(current.preferredEffort)) current.preferredEffort = undefined;
            }
        } else if (choice.key === 'preferredEffort') {
            models ??= await modelCatalog(runner);
            const efforts = models.find(item => item.id === current.preferredModel)?.efforts ?? model.EFFORTS;
            const effort = await vscode.window.showQuickPick(
                [{ label: 'Model default', value: undefined }, ...efforts.map(value => ({ label: value, value }))],
                { title: 'Preferred effort' },
            );
            if (effort) current.preferredEffort = effort.value;
        }
        current = model.normalizeOptions(current, taskIds);
    }
}

function folderOf(uri) {
    if (uri?.scheme !== 'file') throw new Error('Open a file from a local workspace folder.');
    const folder = vscode.workspace.getWorkspaceFolder(uri);
    if (!folder) throw new Error('Open a file from a workspace folder.');
    return folder;
}

async function askInstruction(title) {
    return vscode.window.showInputBox({
        title,
        prompt: 'Describe what the agent must do. The file path and selection are added to the task.',
        validateInput: value => value.trim() ? undefined : 'Enter a task.',
    });
}

function startDashboard(runner) {
    const child = start(runner, ['dashboard', '--live'], { stdio: ['ignore', 'pipe', 'ignore'] });
    const ready = new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
            child.kill();
            reject(new Error('The dashboard did not start in time.'));
        }, 10_000);
        child.once('error', () => {
            clearTimeout(timer);
            reject(new Error('Could not start the dashboard. Check Relay: Python Path.'));
        });
        child.once('exit', () => {
            clearTimeout(timer);
            reject(new Error('The dashboard stopped. Check the runner with dashboard --live in the terminal.'));
        });
        let output = '';
        function read(chunk) {
            output += chunk;
            const port = /^Live dashboard: http:\/\/127\.0\.0\.1:(\d{1,5})\/  \(Ctrl\+C to stop\)\r?\n/.exec(output)?.[1];
            if (port) {
                clearTimeout(timer);
                child.stdout.off('data', read);
                child.stdout.resume();
                resolve(vscode.Uri.parse(`http://127.0.0.1:${port}/`));
            } else if (output.length > 1024) {
                clearTimeout(timer);
                child.kill();
                reject(new Error('The runner returned an invalid dashboard address.'));
            }
        }
        child.stdout.setEncoding('utf8').on('data', read);
    });
    return { child, ready };
}

function buildElements(jobs) {
    return jobs.map(job => {
        const element = { kind: 'job', id: job.job_id, job, children: [] };
        const attempts = Array.isArray(job.attempts) ? job.attempts : [];
        attempts.forEach((attempt, index) => {
            if (attempt && typeof attempt === 'object') {
                element.children.push({ kind: 'attempt', id: `${job.job_id}/attempt/${index}`, job, attempt, index, parent: element });
            }
        });
        const changes = model.changeEntries(job);
        if (changes.length) {
            const group = { kind: 'changes', id: `${job.job_id}/changes`, job, parent: element, children: [] };
            group.children = changes.map(change => ({
                kind: 'file', id: `${job.job_id}/file/${change.entry}`, job, change, parent: group,
            }));
            element.children.push(group);
        }
        return element;
    });
}

function buildTree(jobs) {
    return model.groupByOrchestrator(jobs).flatMap(group => {
        const children = buildElements(group.jobs);
        if (!group.provider) return children;
        const element = { kind: 'orchestrator', id: group.id, provider: group.provider, children };
        for (const child of children) child.parent = element;
        return [element];
    });
}

/** @param {{icon: string, color?: string}} appearance */
function themeIcon({ icon, color }) {
    return new vscode.ThemeIcon(icon, color ? new vscode.ThemeColor(color) : undefined);
}

function treeItem(element) {
    const collapsed = vscode.TreeItemCollapsibleState.Collapsed;
    if (element.kind === 'orchestrator') {
        const item = new vscode.TreeItem(`Orchestrator · ${element.provider}`, vscode.TreeItemCollapsibleState.Expanded);
        const active = element.children.filter(child => ACTIVE.has(child.job.status)).length;
        item.id = element.id;
        item.description = `${element.children.length} job${element.children.length === 1 ? '' : 's'}${active ? ` · ${active} active` : ''}`;
        item.tooltip = `The ${element.provider} chat that started these jobs.`;
        item.iconPath = new vscode.ThemeIcon('comment-discussion');
        item.contextValue = 'orchestrator';
        return item;
    }
    if (element.kind === 'job') {
        const { job } = element;
        const item = new vscode.TreeItem(jobTitle(job), element.children.length ? collapsed : vscode.TreeItemCollapsibleState.None);
        item.id = element.id;
        const totals = model.totalsText(job);
        // The icon shows the status, so a narrow side bar can cut the status text and not the cost.
        item.description = [totals.short, element.attention ? model.attentionText(job.attention, new Date()) : label(job.status),
            element.attention ? job.model : ''].filter(Boolean).join(' · ');
        item.tooltip = [
            `${label(job.status)} · ${verification(job)}`,
            [job.model, job.effort].filter(Boolean).join(' · '),
            [totals.short, totals.tokens].filter(Boolean).join(' · '),
            job.status === 'skipped' ? '' : label(job.stop_reason),
            ...model.workflowFacts(job),
            job.cwd,
            job.started_at ? `Started ${job.started_at}` : '',
        ].filter(Boolean).join('\n');
        item.iconPath = themeIcon(model.statusIcon(job));
        item.contextValue = job.status === AWAITING_STEP_APPROVAL ? 'job.active.approval'
            : ACTIVE.has(job.status) ? 'job.active' : job.status === 'awaiting_acceptance' ? 'job.awaiting' : 'job.finished';
        if (isWorktreeJob(job) && job.base_commit && ['awaiting_acceptance', 'completed'].includes(job.status)) {
            item.contextValue += '.worktree';
        }
        if (element.attention) {
            item.command = { command: `${SETTINGS}.details`, title: 'Show Job Details', arguments: [element] };
        }
        return item;
    }
    if (element.kind === 'attempt') {
        const { attempt, index } = element;
        const item = new vscode.TreeItem(`Attempt ${index + 1}`);
        item.id = element.id;
        item.description = [attempt.model, attempt.effort && `(${attempt.effort})`].filter(Boolean).join(' ');
        item.tooltip = model.formatAttempt(attempt, index);
        item.iconPath = attempt.verified === true ? themeIcon({ icon: 'pass', color: 'testing.iconPassed' })
            : Number.isInteger(attempt.check_exit) || attempt.failure
                ? themeIcon({ icon: 'error', color: 'testing.iconFailed' }) : new vscode.ThemeIcon('circle-outline');
        item.contextValue = 'attempt';
        return item;
    }
    if (element.kind === 'changes') {
        const item = new vscode.TreeItem('Changed files', collapsed);
        item.id = element.id;
        item.description = String(element.children.length);
        item.iconPath = new vscode.ThemeIcon('diff');
        item.contextValue = 'changes';
        return item;
    }
    const item = new vscode.TreeItem(element.change.file);
    item.id = element.id;
    item.description = element.change.code;
    item.tooltip = `${element.change.entry}\nSelect to see the diff against HEAD.`;
    item.iconPath = new vscode.ThemeIcon('file');
    item.contextValue = isWorktreeJob(element.job) ? 'changedFile.worktree' : 'changedFile';
    item.command = { command: `${SETTINGS}.openChange`, title: 'Open Change', arguments: [element] };
    return item;
}

function activate(context) {
    const output = vscode.window.createOutputChannel('Relay', { log: true });
    const catalog = taskCatalog(context);
    const changes = new vscode.EventEmitter();
    /** @type {Map<string, string>} */
    const diffDocuments = new Map();
    context.subscriptions.push(vscode.workspace.registerTextDocumentContentProvider('relay-worktree', {
        provideTextDocumentContent: uri => diffDocuments.get(uri.toString()) ?? '',
    }), vscode.workspace.onDidCloseTextDocument(document => {
        if (document.uri.scheme === 'relay-worktree') diffDocuments.delete(document.uri.toString());
    }));
    /** The worker activity documents: address to text and job. @type {Map<string, {text: string, id: string}>} */
    const traces = new Map();
    const traceChanges = new vscode.EventEmitter();
    context.subscriptions.push(traceChanges, vscode.workspace.registerTextDocumentContentProvider('relay-activity', {
        onDidChange: traceChanges.event,
        provideTextDocumentContent: uri => traces.get(uri.toString())?.text ?? '',
    }), vscode.workspace.onDidCloseTextDocument(document => {
        if (document.uri.scheme === 'relay-activity') traces.delete(document.uri.toString());
    }));
    /** Files that a job changed and that wait for a review. @type {Map<string, string>} */
    let decorated = new Map();
    let decorationKey = '';
    const decorationChanges = new vscode.EventEmitter();
    context.subscriptions.push(decorationChanges, vscode.window.registerFileDecorationProvider({
        onDidChangeFileDecorations: decorationChanges.event,
        provideFileDecoration(uri) {
            const title = uri.scheme === 'file' && decorated.get(uri.fsPath);
            return title ? new vscode.FileDecoration('R', `Relay: ${title} changed this file and waits for your review`,
                new vscode.ThemeColor('charts.yellow')) : undefined;
        },
    }));
    const followers = new Map();
    const status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
    let jobs = [];
    let elements = [];
    let statuses;
    let refreshing;
    let again = false;
    let pollTimer;
    let debounce;
    let watcher;
    let watchedDirectory;
    let watchWarning;
    let lastError;
    let dashboard;
    let disposed = false;
    /** @type {any} */
    let usageReport;

    const attentionChanges = new vscode.EventEmitter();
    /** @type {{kind: 'job', id: string, job: any, attention: true, children: any[]}[]} */
    let attentionElements = [];
    const attentionView = vscode.window.createTreeView(`${SETTINGS}.attention`, {
        treeDataProvider: {
            onDidChangeTreeData: attentionChanges.event,
            getChildren: element => element ? [] : attentionElements,
            getTreeItem: treeItem,
        },
    });
    const view = vscode.window.createTreeView(`${SETTINGS}.jobs`, {
        treeDataProvider: {
            onDidChangeTreeData: changes.event,
            getChildren: element => element ? element.children ?? [] : elements,
            getParent: element => element.parent,
            getTreeItem: treeItem,
        },
    });

    function report(error) {
        const message = error instanceof Error ? error.message : String(error);
        output.error(message);
        void vscode.window.showErrorMessage(message, 'Show Logs').then(choice => {
            if (choice) output.show(true);
        });
    }

    const bundledRunner = path.join(context.extensionPath, 'bundled-runner', 'orchestrator_job.py');
    let announcedRunner;
    const warnedInstalls = new Set();

    async function runnerConfig() {
        if (!vscode.workspace.isTrusted || vscode.env.remoteName || process.platform === 'win32') {
            throw new Error('Open a trusted local workspace in VS Code on macOS or Linux.');
        }
        const settings = vscode.workspace.getConfiguration(SETTINGS);
        const runner = await locateRunner(settings.get('pythonPath'), settings.get('runnerPath'), bundledRunner);
        const version = runner.version ?? 'unknown version';
        const label = `${runner.script} (${version}, ${runner.source})`;
        if (label !== announcedRunner) {
            announcedRunner = label;
            output.info(`Runner: ${label}`);
        }
        for (const install of runner.olderInstalls) {
            const key = `${install.script}\0${install.version}`;
            if (warnedInstalls.has(key)) continue;
            warnedInstalls.add(key);
            const message = `The Relay skill at ${path.dirname(install.script)} is ${install.version ?? 'an older version'}. ` +
                `The extension uses ${version}. Run install.sh again to update the skill for the terminal.`;
            output.warn(message);
            void vscode.window.showWarningMessage(message);
        }
        return runner;
    }

    function spendSettings() {
        const settings = vscode.workspace.getConfiguration(SETTINGS);
        return { limit: settings.get('dailySpendAlertUsd'), withChats: settings.get('dailySpendAlertIncludesChats') === true };
    }

    function updateStatus() {
        const active = jobs.filter(job => ACTIVE.has(job.status)).length;
        const waiting = attentionElements.length;
        const text = model.statusText({ active, waiting, today: usageReport?.today.cost_usd });
        if (!text || !vscode.workspace.getConfiguration(SETTINGS).get('showStatusBar', true)) {
            status.hide();
            return;
        }
        status.text = text;
        status.tooltip = [
            `${active} active and ${waiting} waiting in this workspace`,
            ...(usageReport ? model.spendLines(usageReport) : []),
            ...(usageReport && !usageReport.chats && spendSettings().limit && spendSettings().withChats ? [model.CHATS_MISSING] : []),
        ].join('\n');
        status.command = waiting ? `${SETTINGS}.attention.focus` : active ? `${SETTINGS}.jobs.focus` : `${SETTINGS}.usage`;
        status.show();
    }

    function updateAttention() {
        attentionElements = model.attentionJobs(jobs).map(job => ({ kind: 'job', id: `attention/${job.job_id}`, job, attention: true, children: [] }));
        attentionView.badge = attentionElements.length
            ? { value: attentionElements.length, tooltip: `${attentionElements.length} Relay jobs need your decision` } : undefined;
        attentionChanges.fire();
    }

    /** Warn once for each day when the spend of all projects passes the limit of the user. */
    async function checkSpend() {
        const { limit, withChats } = spendSettings();
        const alert = model.spendAlert(usageReport, limit, withChats);
        if (!alert || context.globalState.get('spendAlert') === alert.mark) return;
        await context.globalState.update('spendAlert', alert.mark);
        const choice = await vscode.window.showWarningMessage(alert.message, 'Show Usage');
        if (choice) await usage.open();
    }

    async function updateDecorations(roots) {
        const recent = !vscode.workspace.getConfiguration(SETTINGS).get('markChangedFiles', true) ? []
            : jobs.filter(job => job.status === 'awaiting_acceptance' && !isWorktreeJob(job) &&
                Date.now() - new Date(job.updated_at ?? 0).getTime() < DECORATION_AGE);
        // Each path needs a Git call, so do the work only when the jobs changed.
        const key = JSON.stringify([roots, recent.map(job => [job.job_id, job.updated_at])]);
        if (key === decorationKey) return;
        decorationKey = key;
        const found = new Map();
        for (const job of recent) {
            for (const change of model.changeEntries(job)) {
                try {
                    const target = await resolveChangedFile(job.cwd, change.entry, roots);
                    if (!found.has(target.path)) found.set(target.path, jobTitle(job));
                } catch (error) {
                    output.debug(`No mark for a file of ${jobTitle(job)}: ${error.message}`);
                }
            }
        }
        if (key !== decorationKey) return;
        const changed = [...new Set([...found.keys(), ...decorated.keys()])].filter(file => found.get(file) !== decorated.get(file));
        decorated = found;
        if (changed.length) decorationChanges.fire(changed.map(file => vscode.Uri.file(file)));
    }

    async function updateTraces(runner) {
        for (const [address, { id }] of traces) {
            const job = jobs.find(item => item.job_id === id);
            if (!job || !(ACTIVE.has(job.status) || statuses?.get(id) !== job.status)) continue;
            try {
                await readTrace(runner, job, address);
            } catch (error) {
                output.warn(`Could not update the activity of ${jobTitle(job)}: ${error.message}`);
            }
        }
    }

    async function readTrace(runner, job, address) {
        const { code, data } = await run(runner, ['trace', job.job_id]);
        if (code !== 0) throw new Error('The runner could not read the activity of this job.');
        const text = model.traceDocument(data, job);
        if (traces.get(address)?.text === text) return;
        traces.set(address, { text, id: job.job_id });
        traceChanges.fire(vscode.Uri.parse(address));
    }

    const usage = createUsage({
        context, runnerConfig, report, warn: message => output.warn(message),
        async openJob(id) {
            if (jobs.some(job => job.job_id === id)) await commands.details({ job_id: id });
            else await openDashboard(`job=${id}`);
        },
        async openJobs(ids, title) {
            const wanted = new Set(ids);
            const known = jobs.filter(job => wanted.has(job.job_id));
            const other = ids.length - known.length;
            const items = [
                ...known.map(job => ({ label: jobTitle(job), description: [label(job.status), model.totalsText(job).short].filter(Boolean).join(' · '), id: job.job_id })),
                ...(other ? [{ label: `$(dashboard) ${other} more in other projects`, description: 'Open the dashboard', id: '' }] : []),
            ];
            const choice = await vscode.window.showQuickPick(items, { title });
            if (choice?.id) await commands.details({ job_id: choice.id });
            else if (choice) await openDashboard('usage');
        },
        review: async () => { await vscode.commands.executeCommand(`${SETTINGS}.attention.focus`); },
        changed(next) {
            usageReport = next;
            updateStatus();
            checkSpend().catch(report);
        },
    });

    function announce(finished) {
        const notify = vscode.workspace.getConfiguration(SETTINGS).get('notifyOnFinish', true);
        for (const job of finished) {
            const summary = [`${jobTitle(job)}: ${label(job.status)}`, verification(job), model.totalsText(job).short].filter(Boolean).join(' · ');
            output.info(`Finished ${summary}`);
            if (!notify) continue;
            const good = job.status === 'completed' || (job.status === 'awaiting_acceptance' && model.passed(job));
            const actions = [...(good && job.status === 'awaiting_acceptance' ? ['Accept'] : []), 'Show Logs', ...(model.changeEntries(job).length ? ['Show Changes'] : [])];
            const show = good ? vscode.window.showInformationMessage : vscode.window.showWarningMessage;
            void show.call(vscode.window, summary, ...actions).then(async choice => {
                if (choice === 'Accept') await decideJob({ job_id: job.job_id }, 'accept');
                if (choice === 'Show Logs') await showLogs({ job_id: job.job_id });
                if (choice === 'Show Changes') {
                    const element = elements.flatMap(item => item.kind === 'orchestrator' ? item.children : [item])
                        .find(item => item.id === job.job_id);
                    if (element) await view.reveal(element, { expand: 2, focus: true, select: true });
                }
            }).then(undefined, report);
        }
    }

    function ensureWatcher() {
        const directory = jobsDirectory();
        if (watcher && watchedDirectory === directory) return;
        watcher?.close();
        watcher = undefined;
        try {
            const current = fs.watch(directory, () => {
                clearTimeout(debounce);
                debounce = setTimeout(() => void refresh(), 1000);
            });
            current.on('error', error => {
                output.warn(`Stopped watching ${directory}: ${error.message}. Polling continues.`);
                current.close();
                if (watcher === current) watcher = undefined;
            });
            watcher = current;
            watchedDirectory = directory;
        } catch (error) {
            // The folder appears with the first job. Until then, polling finds new jobs.
            if (error.code !== 'ENOENT' && watchWarning !== error.message) {
                watchWarning = error.message;
                output.warn(`Could not watch ${directory}: ${error.message}. Polling continues.`);
            }
        }
    }

    function schedule() {
        clearTimeout(pollTimer);
        if (disposed) return;
        const active = jobs.some(job => ACTIVE.has(job.status));
        pollTimer = setTimeout(() => void refresh(), model.pollDelay(active, view.visible || attentionView.visible));
    }

    function refresh() {
        if (refreshing) {
            again = true;
            return refreshing;
        }
        refreshing = (async () => {
            try {
                const roots = await workspacePaths();
                if (roots.length) {
                    const runner = await runnerConfig();
                    const { code, data } = await run(runner, ['jobs']);
                    if (code !== 0 || !Array.isArray(data)) throw new Error('The runner returned an invalid job list.');
                    jobs = data.filter(job => model.validJob(job) && inWorkspace(job, roots));
                    attentionView.message = supportsUsage(runner.version) ? undefined : 'This view needs Relay runner 1.18.0 or later.';
                    await updateTraces(runner);
                    updateDecorations(roots).catch(report);
                    view.message = jobs.length ? undefined : 'No jobs in this workspace.';
                    const finished = model.finishedSince(statuses, jobs);
                    statuses = new Map(jobs.map(job => [job.job_id, job.status]));
                    announce(finished);
                } else {
                    jobs = [];
                    view.message = 'Open a local folder to see jobs.';
                }
                lastError = undefined;
            } catch (error) {
                // Keep the known statuses, so a short runner failure does not replay old results later.
                jobs = [];
                view.message = error.message;
                if (lastError !== error.message) output.warn(`Could not refresh jobs: ${error.message}`);
                lastError = error.message;
            } finally {
                if (!disposed) {
                    elements = buildTree(jobs);
                    changes.fire();
                    updateAttention();
                    updateStatus();
                    void usage.refresh();
                    ensureWatcher();
                }
                refreshing = undefined;
                schedule();
            }
        })();
        refreshing.then(() => {
            if (again && !disposed) {
                again = false;
                void refresh();
            }
        });
        return refreshing;
    }

    async function showLogs(item) {
        const id = await selectJob(jobs, item);
        if (!id) return;
        const runner = await runnerConfig();
        const roots = await workspacePaths();
        const job = await readJob(runner, id, roots);
        const title = jobTitle(job);
        output.show(true);
        output.info(`── ${title} · ${job.cwd}`);
        let printedActivity = 0;
        let printedAttempts = 0;
        let previousFacts = [];
        const print = record => {
            const facts = model.workflowFacts(record);
            for (const fact of facts) {
                if (!previousFacts.includes(fact)) output.info(`${title}  ${fact}`);
            }
            previousFacts = facts;
            const activity = Array.isArray(record.activity) ? record.activity : [];
            for (const entry of activity.slice(printedActivity)) {
                if (entry && typeof entry === 'object') output.info(`${title}  ${model.formatActivity(entry)}`);
            }
            printedActivity = Math.max(printedActivity, activity.length);
            const attempts = Array.isArray(record.attempts) ? record.attempts : [];
            attempts.slice(printedAttempts).forEach((attempt, offset) => {
                if (attempt && typeof attempt === 'object') {
                    output.info(`${title}  ${model.formatAttempt(attempt, printedAttempts + offset)}`);
                }
            });
            printedAttempts = Math.max(printedAttempts, attempts.length);
        };
        print(job);
        if (!ACTIVE.has(job.status)) {
            output.info(`${title}  ${label(job.status)} · ${verification(job)}`);
            return;
        }
        if (followers.has(id)) return;
        let latest = job;
        const follower = follow(runner, ['watch', id], record => {
            if (!model.validJob(record) || record.job_id !== id) {
                throw new Error('The runner returned a record for another job.');
            }
            if (!inWorkspace(record, roots)) {
                throw new Error('The job is unavailable in this workspace. Refresh the Jobs view.');
            }
            latest = record;
            print(record);
        });
        followers.set(id, follower);
        output.info(`${title}  Following the job. New activity appears here.`);
        follower.done.then(({ code, signal }) => {
            if (disposed) return;
            if (code === 0) output.info(`${title}  ${label(latest.status)} · ${verification(latest)}`);
            else output.warn(`${title}  Stopped following the job (${signal ? `signal ${signal}` : `exit code ${code}`}).`);
        }, error => {
            if (!disposed) output.error(`${title}  Stopped following the job: ${error.message}`);
        }).finally(() => followers.delete(id));
    }

    async function cancelStartedJob(runner, cwd, known) {
        const roots = await workspacePaths();
        for (let attempt = 0; attempt < 20; attempt++) {
            const { code, data } = await run(runner, ['jobs']);
            if (code !== 0 || !Array.isArray(data)) throw new Error('The runner returned an invalid job list.');
            const job = data.find(item => model.validJob(item) && model.jobWorkspace(item) === cwd &&
                !known.has(item.job_id) && inWorkspace(item, roots));
            if (job && !ACTIVE.has(job.status)) {
                void vscode.window.showInformationMessage(`${jobTitle(job)} already ended: ${label(job.status)}.`);
                return;
            }
            if (job) {
                const result = await run(runner, ['cancel', job.job_id]);
                if (result.code !== 0 || result.data?.cancel_requested !== true) {
                    throw new Error('Check the current job status.');
                }
                void vscode.window.showInformationMessage(`Cancellation requested for ${jobTitle(job)}.`);
                await refresh();
                return;
            }
            await delay(500);
        }
        throw new Error('Could not find the new job to cancel it. Cancel it in the Jobs view.');
    }

    async function dispatch(runner, cwd, providers, verify, options, prompt) {
        await refresh();
        const known = new Set(jobs.map(job => job.job_id));
        const pending = run(runner, dispatchArgs('dispatch', cwd, providers, verify, options, runner.version), { input: prompt, detached: true });
        pending.then(({ data }) => {
            if (typeof data?.status !== 'string') throw new Error('The job ended without a result. Check the job in the dashboard.');
        }).catch(report).finally(() => void refresh());
        void vscode.window.withProgress({
            location: vscode.ProgressLocation.Notification, title: 'Running Relay job', cancellable: true,
        }, (progress, token) => new Promise(resolve => {
            pending.then(resolve, resolve);
            token.onCancellationRequested(() => {
                resolve(undefined);
                cancelStartedJob(runner, cwd, known).catch(report);
            });
        }));
    }

    /** @param {{folder?: vscode.WorkspaceFolder, prompt?: string}} request */
    async function startJob({ folder, prompt } = {}) {
        const runner = await runnerConfig();
        const target = folder ?? await vscode.window.showWorkspaceFolderPick({ placeHolder: 'Select the job folder' });
        if (!target || target.uri.scheme !== 'file') return;
        const cwd = await fsp.realpath(target.uri.fsPath);
        const defaults = vscode.workspace.getConfiguration(SETTINGS).get('providers');
        const preset = new Set(Array.isArray(defaults) && defaults.length ? defaults : ['claude', 'codex']);
        const selected = await vscode.window.showQuickPick(model.PROVIDERS.map(provider => ({
            label: PROVIDER_LABELS[provider], provider, picked: preset.has(provider),
        })), { canPickMany: true, placeHolder: 'Select the providers that can receive the task' });
        if (!selected?.length) return;
        const providers = selected.map(item => item.provider);
        let options = settingsOptions(catalog, runner);
        const taskType = await pickTaskType(catalog, options.taskType);
        if (!taskType) return;
        options = { ...options, taskType };
        const task = prompt ?? await vscode.window.showInputBox({
            title: 'Task',
            prompt: 'For a long task, write it in an editor and run "Relay: Run Job from Editor Text".',
            validateInput: value => value.trim() ? undefined : 'Enter a task.',
        });
        if (!task) return;
        const check = await pickVerifier(context, output, cwd);
        if (!check) return;
        const { verify, skipCheck } = check;
        if (skipCheck) options = { ...options, skipCheck: true, maxAttempts: 1 };
        if (options.preferredModel && !(await modelCatalog(runner)).some(item => item.id === options.preferredModel)) {
            throw new Error(`The runner does not know the model ${options.preferredModel}. Change Relay: Preferred Model.`);
        }
        for (;;) {
            if (options.skipCheck || options.worktree) requireWorktreeFeatures(runner.version);
            const { code, data } = await vscode.window.withProgress({
                location: vscode.ProgressLocation.Notification, title: 'Planning Relay job',
            }, () => run(runner, dispatchArgs('plan', cwd, providers, verify, options, runner.version), { input: task }));
            if (code !== 0 || !model.validPlan(data, providers)) {
                const reason = typeof data?.error === 'string' ? ` ${data.error}` : '';
                throw new Error(`The runner did not return a valid plan.${reason} Check the provider setup and runner version.`);
            }
            const preview = task.length > 300 ? `${task.slice(0, 300)}…` : task;
            const detail = [
                cwd,
                `Providers: ${providers.join(', ')}`,
                ...model.describeOptions(options),
                ...model.planRetries(data, options, providers),
                model.planHost(data, options),
                ...data.plan.map(([provider, name, effort], index) => {
                    const forecast = model.forecastText(data, index);
                    return `${provider} / ${name} / ${effort}${forecast ? `: ${forecast}` : ''}`;
                }),
                skipCheck ? 'Check: skipped. Review the result yourself.' : `Check: ${JSON.stringify(verify)}`,
                `Task: ${preview}`,
                'Live quota may change the model. The selected providers can receive the task and work on this folder.',
            ].join('\n');
            const choice = await vscode.window.showInformationMessage('Run this Relay job?', {
                modal: true, detail,
            }, 'Run Job', 'Change Options');
            if (choice === 'Change Options') {
                options = await editOptions(options, catalog, runner, providers);
                continue;
            }
            if (choice !== 'Run Job') return;
            break;
        }
        await dispatch(runner, cwd, providers, verify, options, task);
    }

    async function openWorktreeDiff(item, change) {
        const runner = await runnerConfig();
        const roots = await workspacePaths();
        const job = await readJob(runner, item.job_id, roots);
        await worktreeDestination(job, roots);
        requireWorktreeFeatures(runner.version);
        const file = model.changePath(change.entry);
        const { code, data } = await vscode.window.withProgress({
            location: vscode.ProgressLocation.Notification, title: 'Reading Relay worktree diff',
        }, () => run(runner, ['worktree-file', job.job_id, '--file', file], { timeoutMs: 0 }));
        if (code !== 0 || typeof data?.before !== 'string' || typeof data?.after !== 'string') {
            throw new Error(typeof data?.error === 'string' ? data.error : 'Cannot open the worktree diff.');
        }
        const id = randomUUID();
        const before = vscode.Uri.from({ scheme: 'relay-worktree', path: `/base/${id}/${file}` });
        const after = vscode.Uri.from({ scheme: 'relay-worktree', path: `/changed/${id}/${file}` });
        diffDocuments.set(before.toString(), data.before);
        diffDocuments.set(after.toString(), data.after);
        try {
            await vscode.commands.executeCommand('vscode.diff', before, after, `${path.basename(file)} (Relay base ↔ Worktree)`);
        } catch (error) {
            diffDocuments.delete(before.toString());
            diffDocuments.delete(after.toString());
            throw error;
        }
    }

    const commands = {
        refresh,
        preview: () => startJob(),
        async runWithSelection() {
            const editor = vscode.window.activeTextEditor;
            if (!editor || editor.selection.isEmpty) throw new Error('Select code in an editor first.');
            const folder = folderOf(editor.document.uri);
            const instruction = await askInstruction('Task for the selected code');
            if (!instruction) return;
            const { start: first, end } = editor.selection;
            const last = end.character === 0 && end.line > first.line ? end.line : end.line + 1;
            await startJob({
                folder,
                prompt: model.contextPrompt({
                    instruction,
                    file: vscode.workspace.asRelativePath(editor.document.uri, false),
                    startLine: first.line + 1,
                    endLine: last,
                    text: editor.document.getText(editor.selection),
                }),
            });
        },
        async runForFile(uri) {
            const target = uri instanceof vscode.Uri ? uri : vscode.window.activeTextEditor?.document.uri;
            const folder = folderOf(target);
            const instruction = await askInstruction('Task for this file');
            if (!instruction) return;
            await startJob({
                folder,
                prompt: model.contextPrompt({ instruction, file: vscode.workspace.asRelativePath(target, false) }),
            });
        },
        async runFromEditor() {
            const editor = vscode.window.activeTextEditor;
            if (!editor) throw new Error('Open an editor with the task text first.');
            const prompt = model.editorPrompt(editor.document.getText());
            const folder = editor.document.uri.scheme === 'file'
                ? vscode.workspace.getWorkspaceFolder(editor.document.uri) : undefined;
            await startJob({ folder, prompt });
        },
        async details(item) {
            const id = await selectJob(jobs, item);
            if (id) await showDetails(await readJob(await runnerConfig(), id), openWorktreeDiff);
        },
        logs: showLogs,
        usage: () => usage.open(),
        async activity(item) {
            const id = await selectJob(jobs, item);
            if (!id) return;
            const runner = await runnerConfig();
            if (!supportsUsage(runner.version)) throw new Error('Worker activity needs Relay runner 1.18.0 or later.');
            const job = await readJob(runner, id);
            const uri = vscode.Uri.from({ scheme: 'relay-activity', path: `/${id}/Relay ${id.slice(0, 8)}.md` });
            await readTrace(runner, jobs.find(row => row.job_id === id) ?? job, uri.toString());
            await vscode.window.showTextDocument(uri, { preview: true });
        },
        reviewJobs,
        async openChange(element) {
            await openChange(element?.job, element?.change, openWorktreeDiff);
        },
        async openWorktree(item) {
            const id = await selectJob(jobs, item);
            if (!id) return;
            const roots = await workspacePaths();
            const job = await readJob(await runnerConfig(), id, roots);
            const worktree = await relayWorktree(job, path.dirname(jobsDirectory()), roots);
            if (!worktree) throw new Error('Relay cannot open this worktree.');
            await vscode.commands.executeCommand('vscode.openFolder', vscode.Uri.file(worktree), { forceNewWindow: true });
        },
        async applyWorktree(item) {
            const id = await selectJob(jobs, item);
            if (!id) return;
            const runner = await runnerConfig();
            const roots = await workspacePaths();
            const job = await readJob(runner, id, roots);
            const destination = await worktreeDestination(job, roots);
            requireWorktreeFeatures(runner.version);
            const choice = await vscode.window.showWarningMessage(`Apply changes from ${jobTitle(job)}?`, {
                modal: true, detail: `Transfer the full changes since the recorded base to ${destination}. Review them in Source Control.`,
            }, 'Apply Changes');
            if (choice !== 'Apply Changes') return;
            const { code, data } = await vscode.window.withProgress({
                location: vscode.ProgressLocation.Notification, title: 'Applying Relay worktree changes',
            }, () => run(runner, ['apply-worktree', id, '--cwd', destination], { timeoutMs: 0 }));
            if (code !== 0 || typeof data?.applied !== 'boolean') {
                throw new Error(typeof data?.error === 'string' ? data.error : 'Cannot apply the worktree changes.');
            }
            void vscode.window.showInformationMessage(data.applied ? 'Worktree changes applied.' : 'The worktree has no changes.');
            await refresh();
        },
        async showChanges() {
            await vscode.commands.executeCommand('workbench.view.scm');
        },
        async cancel(item) {
            const id = await selectJob(jobs, item, true);
            if (!id) return;
            const runner = await runnerConfig();
            const job = await readJob(runner, id);
            if (!ACTIVE.has(job.status)) {
                await refresh();
                throw new Error('The job is no longer active.');
            }
            const { code, data } = await run(runner, ['cancel', id]);
            if (code !== 0 || data?.cancel_requested !== true) throw new Error('Check the current job status.');
            await refresh();
            void vscode.window.showInformationMessage(`Cancellation requested for ${jobTitle(job)}.`);
        },
        async acceptJob(item) {
            await decideJob(item, 'accept');
        },
        async rejectJob(item) {
            await decideJob(item, 'reject');
        },
        async approveStep(item) {
            await decideStep(item, 'approve-step');
        },
        async rejectStep(item) {
            await decideStep(item, 'reject-step');
        },
        async orchestratorActivity(item) {
            const job = item?.children?.[0]?.job;
            if (job) await openDashboard(`orchestrator=${job.job_id}`);
        },
        async dashboard() {
            await openDashboard();
        },
    };
    async function openDashboard(fragment = '') {
        const runner = await runnerConfig();
        if (!dashboard) {
            const current = startDashboard(runner);
            dashboard = current;
            const reset = () => { if (dashboard === current) dashboard = undefined; };
            current.child.once('error', reset).once('exit', reset);
        }
        if (!await vscode.env.openExternal((await dashboard.ready).with({ fragment }))) {
            throw new Error('Could not open the dashboard in the browser.');
        }
    }
    /** Accept or reject several finished jobs together. */
    async function reviewJobs() {
        await refresh();
        const waiting = jobs.filter(job => job.status === 'awaiting_acceptance');
        if (!waiting.length) {
            await vscode.window.showInformationMessage('No job waits for acceptance.');
            return;
        }
        const selected = await vscode.window.showQuickPick(waiting.map(job => ({
            label: jobTitle(job), description: [verification(job), model.totalsText(job).short].filter(Boolean).join(' · '),
            detail: [job.model, model.changeCountText(job)].filter(Boolean).join(' · '), job,
        })), { canPickMany: true, title: 'Jobs that wait for your review', placeHolder: 'Select the jobs to accept or to reject', matchOnDetail: true });
        if (!selected?.length) return;
        const unchecked = selected.filter(item => !model.passed(item.job)).length;
        const choice = await vscode.window.showWarningMessage(`Decide on ${selected.length} job${selected.length === 1 ? '' : 's'}?`, {
            modal: true, detail: [unchecked ? `${unchecked} of them did not pass a local check.` : 'All of them passed their local check.',
                'This records your decision. It does not change files.'].join('\n'),
        }, 'Accept All', 'Reject All');
        if (!choice) return;
        const [action, expected] = choice === 'Accept All' ? ['accept', 'completed'] : ['reject', 'rejected'];
        const runner = await runnerConfig();
        const failed = [];
        for (const { job } of selected) {
            try {
                await readJob(runner, job.job_id);
                const { data } = await run(runner, [action, job.job_id]);
                if (data?.status !== expected) throw new Error('Check the current job status.');
            } catch (error) {
                failed.push(jobTitle(job));
                output.warn(`Could not ${action} ${jobTitle(job)}: ${error.message}`);
            }
        }
        await refresh();
        const done = selected.length - failed.length;
        if (failed.length) throw new Error(`${done} of ${selected.length} decisions recorded. Not recorded: ${failed.join(', ')}.`);
        void vscode.window.showInformationMessage(`${label(expected)}: ${done} job${done === 1 ? '' : 's'}.`);
    }

    async function decideJob(item, action) {
        let id = selectedJobId(item);
        if (!id) {
            const choices = jobs.filter(job => job.status === 'awaiting_acceptance')
                .map(job => ({ label: jobTitle(job), description: label(job.status), id: job.job_id }));
            if (!choices.length) {
                await vscode.window.showInformationMessage('No job waits for acceptance.');
                return;
            }
            id = (await vscode.window.showQuickPick(choices, { placeHolder: 'Select a job that waits for acceptance' }))?.id;
        }
        if (!id) return;
        const runner = await runnerConfig();
        const job = await readJob(runner, id);
        if (job.status !== 'awaiting_acceptance') {
            await refresh();
            throw new Error('This job no longer waits for acceptance.');
        }
        if (action === 'reject') {
            const choice = await vscode.window.showWarningMessage(`Reject ${jobTitle(job)}?`, {
                modal: true, detail: 'This records your decision. It does not undo changes to files.',
            }, 'Reject Job');
            if (choice !== 'Reject Job') return;
        }
        const { code, data } = await run(runner, [action, id]);
        const expected = action === 'accept' ? 'completed' : 'rejected';
        if (code !== 0 || !model.validJob(data) || data.job_id !== id || data.status !== expected) {
            throw new Error('Check the current job status.');
        }
        await refresh();
        void vscode.window.showInformationMessage(`${label(expected)}: ${jobTitle(job)}.`);
    }

    /** Approve or reject a workflow step that waits. The runner, not the extension, starts or skips it. */
    async function decideStep(item, action) {
        let id = selectedJobId(item);
        if (!id) {
            const choices = jobs.filter(job => job.status === AWAITING_STEP_APPROVAL)
                .map(job => ({ label: jobTitle(job), description: label(job.status), id: job.job_id }));
            if (!choices.length) {
                await vscode.window.showInformationMessage('No workflow step waits for approval.');
                return;
            }
            id = (await vscode.window.showQuickPick(choices, { placeHolder: 'Select a step that waits for approval' }))?.id;
        }
        if (!id) return;
        const runner = await runnerConfig();
        const job = await readJob(runner, id);
        if (job.status !== AWAITING_STEP_APPROVAL) {
            await refresh();
            throw new Error('This step no longer waits for approval.');
        }
        const args = [action, id];
        if (action === 'reject-step') {
            const reason = await vscode.window.showInputBox({
                title: `Reject ${jobTitle(job)}`, prompt: 'Why must this step not start? The reason goes into its record.',
                validateInput: value => value.trim() && value.length <= 500 ? undefined : 'Give one line with 1 to 500 characters.',
            });
            if (!reason) return;
            args.push('--reason', reason);
        } else {
            const checks = model.workflowFacts(job).filter(fact => fact.startsWith('Check before approval'));
            const detail = checks.length ? `Relay does not run these checks:\n${checks.join('\n')}`
                : 'The runner starts the step with the results of its prerequisites. To read them first, open the dashboard.';
            const approve = 'Approve Step';
            if (await vscode.window.showWarningMessage(`Approve ${jobTitle(job)}?`, { modal: true, detail }, approve) !== approve) return;
        }
        const { code, data } = await run(runner, args);
        if (code !== 0 || !data?.step_decision) throw new Error('Check the current job status.');
        await refresh();
        void vscode.window.showInformationMessage(`${label(data.step_decision)} recorded for ${jobTitle(job)}.`);
    }

    for (const [id, handler] of Object.entries(commands)) {
        context.subscriptions.push(vscode.commands.registerCommand(`${SETTINGS}.${id}`, async (...args) => {
            try {
                await handler(...args);
            } catch (error) {
                report(error);
            }
        }));
    }
    context.subscriptions.push(
        output, changes, view, status, attentionChanges, attentionView, usage,
        view.onDidChangeVisibility(({ visible }) => { if (visible) void refresh(); }),
        attentionView.onDidChangeVisibility(({ visible }) => { if (visible) void refresh(); }),
        vscode.workspace.onDidChangeWorkspaceFolders(() => {
            // Jobs from a newly added folder are not new results.
            statuses = undefined;
            void refresh();
        }),
        vscode.workspace.onDidChangeConfiguration(event => {
            if (['runnerPath', 'pythonPath', 'showStatusBar', 'markChangedFiles', 'dailySpendAlertUsd', 'dailySpendAlertIncludesChats']
                .some(name => event.affectsConfiguration(`${SETTINGS}.${name}`))) void refresh();
            if (event.affectsConfiguration(`${SETTINGS}.quotaCheckMinutes`)) void usage.refresh(true);
        }),
        {
            dispose() {
                disposed = true;
                clearTimeout(pollTimer);
                clearTimeout(debounce);
                watcher?.close();
                for (const follower of followers.values()) follower.stop();
                dashboard?.child.kill();
            },
        },
    );
    void refresh();
}

module.exports = { activate };
