const vscode = require('vscode');
const fs = require('node:fs/promises');
const path = require('node:path');
const {
    ACTIVE, JOB_ID, containsPath, dispatchArgs, locateRunner, parseVerifier, resolveChangedFile, run, start,
} = require('./runner');

async function runnerConfig() {
    if (!vscode.workspace.isTrusted || vscode.env.remoteName || process.platform === 'win32') {
        throw new Error('Open a trusted local workspace in VS Code on macOS or Linux.');
    }
    const settings = vscode.workspace.getConfiguration('modelOrchestrator');
    return locateRunner(settings.get('pythonPath'), settings.get('runnerPath'));
}

async function workspacePaths() {
    const folders = (vscode.workspace.workspaceFolders ?? []).filter(folder => folder.uri.scheme === 'file');
    return Promise.all(folders.map(folder => fs.realpath(folder.uri.fsPath)));
}

function validJob(job) {
    return job && typeof job.job_id === 'string' && JOB_ID.test(job.job_id) &&
        typeof job.cwd === 'string' && path.isAbsolute(job.cwd) && typeof job.status === 'string';
}

function label(value) {
    return typeof value === 'string' ? value.replaceAll('_', ' ') : '';
}

function jobTitle(job) {
    return `${label(job.task) || 'Job'} · ${job.job_id.slice(0, 8)}`;
}

function verification(job) {
    const last = Array.isArray(job.attempts) ? job.attempts.at(-1) : undefined;
    if (job.verified === true || last?.verified === true) return 'Checks passed';
    if (Number.isInteger(last?.check_exit)) return `Check exited with code ${last.check_exit}`;
    return 'No check result';
}

async function selectJob(jobs, item, activeOnly = false) {
    if (item?.job_id) return item.job_id;
    const choices = jobs.filter(job => !activeOnly || ACTIVE.has(job.status))
        .map(job => ({ label: jobTitle(job), description: label(job.status), id: job.job_id }));
    if (!choices.length) {
        await vscode.window.showInformationMessage(activeOnly ? 'No active jobs.' : 'No jobs in this workspace.');
        return;
    }
    return (await vscode.window.showQuickPick(choices, { placeHolder: 'Select a job' }))?.id;
}

async function readJob(runner, id) {
    if (typeof id !== 'string' || !JOB_ID.test(id)) throw new Error('Select a valid job in the Jobs view.');
    const { code, data } = await run(runner, ['status', id]);
    const roots = await workspacePaths();
    if (code !== 0 || !validJob(data) || data.job_id !== id ||
        !roots.some(root => containsPath(root, data.cwd))) {
        throw new Error('The job is unavailable in this workspace. Refresh the Jobs view.');
    }
    return data;
}

async function showDetails(job) {
    const summary = {
        label: label(job.status),
        description: verification(job),
        detail: [job.model, label(job.stop_reason)].filter(Boolean).join(' · '),
    };
    const files = Array.isArray(job.changed_files) ? job.changed_files : [];
    const changes = files.filter(file => typeof file === 'string' && /^[ MADRCU?!T]{2} ./.test(file))
        .map(file => ({ label: file.slice(3), description: file.slice(0, 2).trim(), file }));
    const selected = await vscode.window.showQuickPick([summary, ...changes], {
        title: jobTitle(job),
        placeHolder: 'Select a changed file to open it',
    });
    if (!selected?.file) return;
    const target = await resolveChangedFile(job.cwd, selected.file, await workspacePaths());
    await vscode.window.showTextDocument(vscode.Uri.file(target));
}

async function previewJob(refresh) {
    const runner = await runnerConfig();
    const folder = await vscode.window.showWorkspaceFolderPick({ placeHolder: 'Select the job folder' });
    if (!folder || folder.uri.scheme !== 'file') return;
    const cwd = await fs.realpath(folder.uri.fsPath);
    const selected = await vscode.window.showQuickPick([
        { label: 'Claude', provider: 'claude', picked: true },
        { label: 'Codex', provider: 'codex', picked: true },
    ], { canPickMany: true, placeHolder: 'Select the providers that can receive the task' });
    if (!selected?.length) return;
    const providers = selected.map(item => item.provider);
    const prompt = await vscode.window.showInputBox({
        title: 'Coding task',
        validateInput: value => value.trim() ? undefined : 'Enter a task.',
    });
    if (!prompt) return;
    const input = await vscode.window.showInputBox({
        title: 'Local verification command',
        placeHolder: '["npm", "test"]',
        validateInput(value) {
            try {
                parseVerifier(value);
            } catch (error) {
                return error.message;
            }
        },
    });
    if (input === undefined) return;
    const verify = parseVerifier(input);
    const { code, data } = await vscode.window.withProgress({
        location: vscode.ProgressLocation.Notification, title: 'Planning orchestrator job',
    }, () => run(runner, dispatchArgs('plan', cwd, providers, verify), { input: prompt }));
    if (code !== 0 || !Array.isArray(data?.plan) || !data.plan.length ||
        !data.plan.every(step => Array.isArray(step) && step.length === 3 &&
            providers.includes(step[0]) && step.every(value => typeof value === 'string'))) {
        throw new Error('The runner did not return a valid plan. Check the provider setup and runner version.');
    }
    const detail = [
        cwd,
        `Providers: ${providers.join(', ')}`,
        ...data.plan.map(([provider, model, effort]) => `${provider} / ${model} / ${effort}`),
        `Check: ${JSON.stringify(verify)}`,
        'Live quota may change the model. The selected providers can receive the task and work on this folder.',
    ].join('\n');
    const confirmation = await vscode.window.showInformationMessage('Run this orchestrator job?', {
        modal: true, detail,
    }, 'Run Job');
    if (confirmation !== 'Run Job') return;
    const pending = run(runner, dispatchArgs('dispatch', cwd, providers, verify), { input: prompt, detached: true });
    await vscode.window.withProgress({
        location: vscode.ProgressLocation.Notification, title: 'Running orchestrator job',
    }, async () => {
        try {
            const { data: result } = await pending;
            if (typeof result?.status !== 'string') throw new Error('Check the job result in the dashboard.');
            void vscode.window.showInformationMessage(`Orchestrator job ${label(result.status)}.`);
        } finally {
            await refresh();
        }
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
            reject(new Error('Could not start the dashboard. Check Model Orchestrator: Python Path.'));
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

function activate(context) {
    const changes = new vscode.EventEmitter();
    let jobs = [];
    let refreshing;
    let dashboard;
    const view = vscode.window.createTreeView('modelOrchestrator.jobs', {
        treeDataProvider: {
            onDidChangeTreeData: changes.event,
            getChildren: () => jobs,
            getTreeItem(job) {
                const item = new vscode.TreeItem(jobTitle(job));
                item.id = job.job_id;
                item.description = label(job.status);
                item.tooltip = [label(job.status), job.model, verification(job)].filter(Boolean).join(' · ');
                item.contextValue = ACTIVE.has(job.status) ? 'activeJob' : 'finishedJob';
                item.command = {
                    command: 'modelOrchestrator.details', title: 'Show Job Details', arguments: [{ job_id: job.job_id }],
                };
                return item;
            },
        },
    });
    function refresh() {
        refreshing ??= (async () => {
            try {
                const roots = await workspacePaths();
                if (roots.length) {
                    const { code, data } = await run(await runnerConfig(), ['jobs']);
                    if (code !== 0 || !Array.isArray(data)) throw new Error('The runner returned an invalid job list.');
                    jobs = data.filter(job => validJob(job) && roots.some(root => containsPath(root, job.cwd)));
                    view.message = jobs.length ? undefined : 'No jobs in this workspace.';
                } else {
                    jobs = [];
                    view.message = 'Open a local folder to see jobs.';
                }
            } catch (error) {
                jobs = [];
                view.message = error.message;
            } finally {
                changes.fire();
                refreshing = undefined;
            }
        })();
        return refreshing;
    }

    const commands = {
        refresh,
        preview: () => previewJob(refresh),
        async details(item) {
            const id = await selectJob(jobs, item);
            if (id) await showDetails(await readJob(await runnerConfig(), id));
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
        async dashboard() {
            const runner = await runnerConfig();
            if (!dashboard) {
                const current = startDashboard(runner);
                dashboard = current;
                const reset = () => { if (dashboard === current) dashboard = undefined; };
                current.child.once('error', reset).once('exit', reset);
            }
            if (!await vscode.env.openExternal(await dashboard.ready)) {
                throw new Error('Could not open the dashboard in the browser.');
            }
        },
    };
    for (const [id, handler] of Object.entries(commands)) {
        context.subscriptions.push(vscode.commands.registerCommand(`modelOrchestrator.${id}`, async (...args) => {
            try {
                await handler(...args);
            } catch (error) {
                await vscode.window.showErrorMessage(error.message);
            }
        }));
    }
    const timer = setInterval(() => { if (view.visible) void refresh(); }, 3000);
    context.subscriptions.push(
        changes, view,
        view.onDidChangeVisibility(({ visible }) => { if (visible) void refresh(); }),
        vscode.workspace.onDidChangeWorkspaceFolders(refresh),
        { dispose() { clearInterval(timer); dashboard?.child.kill(); } },
    );
    if (view.visible) void refresh();
}

module.exports = { activate };
