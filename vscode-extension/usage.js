// @ts-check
'use strict';

// The usage views: a short overview in the side bar and a full report in an editor tab.
// Both pages load the charts of the runner, so a report and its charts always have the same version.

const vscode = require('vscode');
const fsp = require('node:fs/promises');
const path = require('node:path');
const { randomBytes } = require('node:crypto');
const { run, supportsUsage } = require('./runner');
const model = require('./model');

const OVERVIEW_VIEW = 'agentRelay.overview';
const MINIMUM_AGE = 10_000;
const CSV_LIMIT = 1024 * 1024;
const JOB_LIMIT = 5000;
const OLD_RUNNER = 'Usage needs Relay runner 1.18.0 or later. Update Relay, or clear the older Relay: Runner Path setting.';

/** @typedef {Awaited<ReturnType<typeof import('./runner').locateRunner>>} Runner */

/**
 * @param {vscode.Webview} webview @param {vscode.Uri} media @param {string} runnerFolder @param {'full' | 'brief'} mode
 */
function pageHtml(webview, media, runnerFolder, mode) {
    const nonce = randomBytes(18).toString('base64');
    /** @param {vscode.Uri} uri */
    const source = uri => webview.asWebviewUri(uri).toString().replaceAll('"', '%22');
    const charts = vscode.Uri.file(runnerFolder);
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${webview.cspSource}; script-src 'nonce-${nonce}'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="${source(vscode.Uri.joinPath(charts, 'usage_view.css'))}">
<link rel="stylesheet" href="${source(vscode.Uri.joinPath(media, 'usage-page.css'))}">
<title>Relay usage</title>
</head>
<body data-mode="${mode}">
<p id="message" role="status">Loading usage…</p>
<div id="report"></div>
<script nonce="${nonce}" src="${source(vscode.Uri.joinPath(charts, 'usage_view.js'))}"></script>
<script nonce="${nonce}" src="${source(vscode.Uri.joinPath(media, 'usage-page.js'))}"></script>
</body>
</html>`;
}

/** @param {string} text */
function problemHtml(text) {
    const safe = text.replace(/[&<>"]/g, character => `&#${character.charCodeAt(0)};`);
    return `<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'"><p>${safe}</p>`;
}

/**
 * @param {{
 *   context: vscode.ExtensionContext,
 *   runnerConfig: () => Promise<Runner>,
 *   report: (error: unknown) => void,
 *   warn: (message: string) => void,
 *   openJob: (id: string) => Promise<void>,
 *   openJobs: (ids: string[], title: string) => Promise<void>,
 *   review: () => Promise<void>,
 *   changed: (report: any) => void,
 * }} host
 */
function createUsage({ context, runnerConfig, report, warn, openJob, openJobs, review, changed }) {
    const media = vscode.Uri.joinPath(vscode.Uri.file(context.extensionPath), 'media');
    /** @type {vscode.WebviewView | undefined} */
    let overview;
    let overviewLoaded = false;
    /** @type {vscode.WebviewPanel | undefined} */
    let panel;
    /** @type {any} */
    let latest;
    /** @type {any} */
    let query = {};
    let loadedAt = 0;
    /** @type {NodeJS.Timeout | undefined} */
    let quotaTimer;
    let quotaTriedAt = 0;
    let disposed = false;
    /** @type {Promise<void> | undefined} */
    let loading;

    async function usageRunner() {
        const runner = await runnerConfig();
        if (!supportsUsage(runner.version)) throw new Error(OLD_RUNNER);
        return runner;
    }

    /** @param {any} wanted */
    async function read(wanted) {
        const { code, data } = await run(await usageRunner(), model.usageArgs(wanted));
        if (code !== 0 || !model.validUsage(data)) throw new Error('The runner returned an invalid usage report.');
        const own = ownInterval();
        if (own !== undefined && data.quota_checks) data.quota_checks.minutes = own;
        return data;
    }

    /** The interval from the VS Code settings. Without it, the interval that the dashboard shares applies. */
    function ownInterval() {
        const minutes = vscode.workspace.getConfiguration('agentRelay').get('quotaCheckMinutes');
        return model.validQuotaInterval(minutes) ? minutes : undefined;
    }

    /** Plan the next regular quota check from the last report. An older runner reports no schedule. */
    function scheduleQuota() {
        clearTimeout(quotaTimer);
        const minutes = latest?.quota_checks?.minutes;
        const delay = model.quotaDelay(latest?.quota_checks, quotaTriedAt, Date.now());
        if (disposed || delay === undefined) return;
        quotaTimer = setTimeout(async () => {
            quotaTriedAt = Date.now();
            try {
                const { code } = await run(await usageRunner(), ['quota', '--if-due', `--interval=${minutes}`], { timeoutMs: 90_000 });
                if (code !== 0) throw new Error(`The runner stopped with exit code ${code}.`);
            } catch (error) {
                warn(`The regular quota check failed: ${error instanceof Error ? error.message : String(error)}`);
            }
            // The new report also plans the next check.
            if (!disposed) await refresh(true);
        }, delay);
    }

    /** @param {vscode.Webview | undefined} webview @param {unknown} error */
    function showProblem(webview, error) {
        void webview?.postMessage({ type: 'problem', text: error instanceof Error ? error.message : String(error) });
    }

    async function updatePanel() {
        const target = panel;
        if (!target?.visible) return;
        const wanted = query;
        try {
            const data = await read(wanted);
            // The user can select another filter while the runner works.
            if (panel === target && wanted === query) void target.webview.postMessage({ type: 'report', report: data });
        } catch (error) {
            if (panel === target) showProblem(target.webview, error);
        }
    }

    /**
     * Read the last 30 days for the overview and the status bar. `force` ignores the age of the last report.
     * @param {boolean} [force]
     */
    function refresh(force = false) {
        if (loading) return loading;
        if (!force && Date.now() - loadedAt < MINIMUM_AGE) return Promise.resolve();
        loading = (async () => {
            try {
                latest = await read({});
                changed(latest);
                if (overview && !overviewLoaded) await loadOverview(overview);
                else void overview?.webview.postMessage({ type: 'report', report: latest });
            } catch (error) {
                latest = undefined;
                changed(undefined);
                showProblem(overview?.webview, error);
            } finally {
                loadedAt = Date.now();
                loading = undefined;
                scheduleQuota();
            }
            await updatePanel();
        })();
        return loading;
    }

    /** @param {vscode.Webview} webview */
    async function checkQuota(webview) {
        /** @type {Record<string, string>} */
        let problems = {};
        try {
            const { data } = await run(await usageRunner(), ['quota'], { timeoutMs: 90_000 });
            problems = data?.problems ?? {};
        } catch (error) {
            problems = { relay: error instanceof Error ? error.message : String(error) };
        }
        void webview.postMessage({ type: 'quota', problems });
        await refresh(true);
    }

    /** Save the interval where the current one comes from. @param {unknown} minutes */
    async function setQuotaInterval(minutes) {
        if (!model.validQuotaInterval(minutes)) throw new Error('Select a valid quota check interval.');
        try {
            if (ownInterval() !== undefined) {
                await vscode.workspace.getConfiguration('agentRelay').update('quotaCheckMinutes', minutes, vscode.ConfigurationTarget.Global);
            } else {
                const { code } = await run(await usageRunner(), ['quota', `--save-interval=${minutes}`]);
                if (code !== 0) throw new Error('The runner could not save the quota check interval.');
            }
        } finally {
            // A report that started before the change has the old interval.
            await loading;
            await refresh(true);
        }
    }

    /** @param {any} message */
    async function saveCsv({ content, name }) {
        if (typeof content !== 'string' || content.length > CSV_LIMIT || typeof name !== 'string' || !/^[a-z-]{1,60}\.csv$/.test(name)) return;
        const folder = vscode.workspace.workspaceFolders?.[0]?.uri;
        const target = await vscode.window.showSaveDialog({
            defaultUri: folder && vscode.Uri.joinPath(folder, name), filters: { CSV: ['csv'] },
        });
        if (target) await fsp.writeFile(target.fsPath, content, 'utf8');
    }

    /** @param {vscode.Webview} webview @param {any} message */
    async function receive(webview, message) {
        const ids = Array.isArray(message?.ids) ? message.ids.slice(0, JOB_LIMIT) : [];
        switch (message?.type) {
            case 'ready':
                if (webview !== overview?.webview) await updatePanel();
                else if (latest) void webview.postMessage({ type: 'report', report: latest });
                else await refresh(true);
                return;
            case 'query':
                model.usageArgs(message.query);
                query = message.query;
                await updatePanel();
                return;
            case 'openJob':
                if (typeof message.id === 'string' && model.JOB_ID.test(message.id)) await openJob(message.id);
                return;
            case 'openJobs':
                if (ids.every(/** @param {unknown} id */ id => typeof id === 'string' && model.JOB_ID.test(id))) {
                    await openJobs(ids, String(message.title).slice(0, 200));
                }
                return;
            case 'checkQuota': await checkQuota(webview); return;
            case 'setQuotaInterval': await setQuotaInterval(message.minutes); return;
            case 'saveCsv': await saveCsv(message); return;
            case 'review': await review(); return;
            case 'open': await open(); return;
        }
    }

    /** @param {vscode.Webview} webview @param {'full' | 'brief'} mode */
    async function load(webview, mode) {
        const folder = path.dirname((await usageRunner()).script);
        webview.options = { enableScripts: true, localResourceRoots: [media, vscode.Uri.file(folder)] };
        webview.html = pageHtml(webview, media, folder, mode);
    }

    /** The page asks for its report when it is ready. @param {vscode.WebviewView} view */
    async function loadOverview(view) {
        try {
            await load(view.webview, 'brief');
            overviewLoaded = true;
        } catch (error) {
            view.webview.html = problemHtml(error instanceof Error ? error.message : String(error));
        }
    }

    /** @param {vscode.Webview} webview */
    function connect(webview) {
        return webview.onDidReceiveMessage(message => receive(webview, message).catch(report));
    }

    async function open() {
        if (panel) {
            panel.reveal();
            return;
        }
        await usageRunner();
        const created = vscode.window.createWebviewPanel('agentRelay.usage', 'Relay Usage', vscode.ViewColumn.Active, {
            enableScripts: true, retainContextWhenHidden: true,
        });
        panel = created;
        query = {};
        created.iconPath = {
            light: vscode.Uri.joinPath(media, 'usage-light.svg'),
            dark: vscode.Uri.joinPath(vscode.Uri.file(context.extensionPath), 'activity-bar.svg'),
        };
        const subscriptions = [connect(created.webview), created.onDidChangeViewState(() => void updatePanel())];
        created.onDidDispose(() => {
            for (const subscription of subscriptions) subscription.dispose();
            if (panel === created) panel = undefined;
        });
        await load(created.webview, 'full');
    }

    const provider = vscode.window.registerWebviewViewProvider(OVERVIEW_VIEW, {
        async resolveWebviewView(view) {
            overview = view;
            overviewLoaded = false;
            const subscription = connect(view.webview);
            view.onDidDispose(() => {
                subscription.dispose();
                if (overview === view) overview = undefined;
            });
            await loadOverview(view);
        },
    });

    return {
        open, refresh,
        dispose() {
            disposed = true;
            clearTimeout(quotaTimer);
            provider.dispose();
            panel?.dispose();
        },
    };
}

module.exports = { createUsage };
