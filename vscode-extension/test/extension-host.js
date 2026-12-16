const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const vscode = require('vscode');
const { dispatchArgs, follow, run: invoke } = require('../runner');
const { validPlan } = require('../model');

const COMMANDS = ['preview', 'runWithSelection', 'runForFile', 'runFromEditor', 'refresh', 'details', 'logs',
    'openChange', 'showChanges', 'cancel', 'dashboard'];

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
    const extension = vscode.extensions.getExtension('model-orchestrator.model-orchestrator');
    if (phase === 'restricted') {
        assert.equal(vscode.workspace.isTrusted, false);
        assert.ok(!extension?.isActive, 'The orchestrator must stay inactive in Restricted Mode.');
        assert.ok(!(await vscode.commands.getCommands()).includes('modelOrchestrator.preview'));
        const cache = process.env.AGY_ORCHESTRATOR_CACHE_DIR;
        await fs.mkdir(cache, { recursive: true });
        await fs.writeFile(path.join(cache, 'restricted-ok'), '');
        console.log('Orchestrator smoke test: verified Restricted Mode.');
        return;
    }
    assert.equal(vscode.workspace.isTrusted, true, 'Open the isolated smoke test workspace as trusted.');
    const cwd = await fs.realpath(vscode.workspace.workspaceFolders[0].uri.fsPath);
    const config = vscode.workspace.getConfiguration('modelOrchestrator');
    const runner = { python: config.get('pythonPath'), script: config.get('runnerPath') };
    const sidebar = 'workbench.view.extension.modelOrchestrator';
    assert.ok((await vscode.commands.getCommands()).includes(sidebar), 'The Activity Bar must have a Model Orchestrator view.');
    await vscode.commands.executeCommand(sidebar);
    await extension.activate();
    await vscode.commands.executeCommand('modelOrchestrator.refresh');
    const registered = await vscode.commands.getCommands(true);
    for (const command of COMMANDS) {
        assert.ok(registered.includes(`modelOrchestrator.${command}`), `Register modelOrchestrator.${command}.`);
    }

    if (phase === 'start') {
        const verify = ['python3', '-c', 'from pathlib import Path; assert Path("changed.txt").is_file()'];
        const preview = await invoke(runner, dispatchArgs('plan', cwd, ['claude'], verify), { input: 'preview' });
        assert.equal(preview.data.plan[0][0], 'claude');
        // The runner must accept every option flag that the extension can send.
        const options = {
            taskType: 'tests_fast', maxAttempts: 1, maxCostUsd: 5,
            preferredModel: 'claude-sonnet-5-5', preferredEffort: 'high',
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
    await vscode.commands.executeCommand('modelOrchestrator.cancel', active);
    await waitForJob(runner, job => job.job_id === active.job_id && job.status === 'cancelled');
    assert.deepEqual(await watcher.done, { code: 0, signal: null });
    assert.equal(latest.job_id, active.job_id);
    assert.equal(latest.status, 'cancelled');
    assert.ok(latest.activity.some(entry => entry.status === 'running'));
    console.log('Orchestrator smoke test: recovered the active job and confirmed cancellation.');
    await fs.writeFile(path.join(process.env.AGY_ORCHESTRATOR_CACHE_DIR, 'cancel-ok'), '');
}

module.exports = { run };
