// @ts-check
'use strict';

// Pure job logic for the extension. This module must not require 'vscode', so Node tests can load it.

const path = require('node:path');

const AWAITING_STEP_APPROVAL = 'awaiting_step_approval';
const ACTIVE = new Set(['planned', 'running', 'verifying', 'retry_pending', AWAITING_STEP_APPROVAL]);
const JOB_ID = /^[a-f0-9]{32}$/;
const PROVIDERS = ['claude', 'codex', 'gemini'];
const EFFORTS = ['medium', 'high', 'xhigh', 'max'];
const CHANGE_ENTRY = /^[ MADRCU?!T]{2} ./;
const SELECTION_LIMIT = 20_000;
const EDITOR_PROMPT_LIMIT = 100_000;

/**
 * @typedef {{ status?: string, phase?: string | null, provider?: string | null, model?: string | null,
 *   attempts?: number, at?: string }} Activity
 * @typedef {{ provider?: string, model?: string, effort?: string, verified?: boolean, verification_skipped?: boolean, check_exit?: number | null,
 *   seconds?: number, cost_usd?: number | null, input_tokens?: number | null, output_tokens?: number | null,
 *   failure?: string | null }} Attempt
 * @typedef {{ job_id: string, cwd: string, status: string, task?: string, role?: unknown, model?: string, effort?: string,
 *   verified?: boolean, verification_skipped?: boolean, stop_reason?: string | null, attempts?: Attempt[], activity?: Activity[],
 *   changed_files?: unknown[], started_at?: string, workflow_id?: string, step_id?: string,
 *   depends_on?: string[], results_from?: string[], origin_cwd?: string,
 *   blocked_by?: string[], result_status?: string | null, upstream_sources?: string[],
 *   upstream_chars?: number, upstream_estimated_tokens?: number, base_from?: string, base_commit?: string,
 *   input_commit?: string, snapshot_commit?: string, host_provider?: unknown, host_session_id?: unknown, upstream_checks?: unknown, manual_checks?: unknown,
 *   approval?: unknown, diagnosis?: unknown, workflow_budget_usd?: number, workflow_budget_reservation_usd?: number,
 *   workflow_budget_charge_usd?: number, updated_at?: string, attention?: any, totals?: any }} Job
 * @typedef {{ kind: 'approve_step' | 'review' | 'recover', order: number, since: string, expires_at?: string, waiting_steps?: string[] }} Attention
 * @typedef {{ days?: string, provider?: string, task?: string, project?: string, host?: string }} UsageQuery
 * @typedef {{ taskType: string, maxAttempts?: number, maxCostUsd?: number, attemptTimeoutMinutes?: number,
 *   preferredModel?: string,
 *   preferredEffort?: string, hostProvider?: string, hostReservePercent?: number,
 *   failureOutput?: boolean, diagnoseFailures?: boolean,
 *   allowUnknownHostQuota?: boolean, outsideAntigravity?: boolean, skipCheck?: boolean, worktree?: boolean }} JobOptions
 */

/** @param {any} job @returns {job is Job} */
function validJob(job) {
    return Boolean(job) && typeof job.job_id === 'string' && JOB_ID.test(job.job_id) &&
        typeof job.cwd === 'string' && path.isAbsolute(job.cwd) && typeof job.status === 'string';
}

/** @param {unknown} value */
function label(value) {
    return typeof value === 'string' ? value.replaceAll('_', ' ') : '';
}

/** @param {Job} job */
function jobTitle(job) {
    const step = typeof job.step_id === 'string' ? job.step_id : '';
    return [step, label(job.role) || label(job.task) || 'Job', job.job_id.slice(0, 8)].filter(Boolean).join(' · ');
}

/**
 * Keep the jobs of one chat together, at the place of its first job in the list.
 * @param {Job[]} jobs
 * @returns {{ id: string, provider: string, jobs: Job[] }[]} An empty provider means a job without a chat.
 */
function groupByOrchestrator(jobs) {
    const groups = new Map();
    for (const job of jobs) {
        const provider = typeof job.host_provider === 'string' && PROVIDERS.includes(job.host_provider) &&
            typeof job.host_session_id === 'string' && job.host_session_id ? job.host_provider : '';
        const id = provider ? `orchestrator/${provider}/${job.host_session_id}` : job.job_id;
        if (!groups.has(id)) groups.set(id, { id, provider, jobs: [] });
        groups.get(id).jobs.push(job);
    }
    return [...groups.values()];
}

/** @param {{origin_cwd?: string, cwd?: string}} job @returns {string | undefined} */
function jobWorkspace(job) {
    if (typeof job.origin_cwd === 'string' && job.origin_cwd) return job.origin_cwd;
    return typeof job.cwd === 'string' ? job.cwd : undefined;
}

const COMMIT_ID = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
/** @type {readonly (readonly ['base_commit' | 'input_commit' | 'snapshot_commit', string])[]} */
const COMMIT_FACTS = [['base_commit', 'Base commit'], ['input_commit', 'Input commit'], ['snapshot_commit', 'Snapshot commit']];

/** @param {string[] | undefined} steps */
function workflowSteps(steps) {
    return Array.isArray(steps) && steps.every(step => typeof step === 'string' && step)
        ? steps.join(', ') : '';
}

/** @param {unknown} value @returns {value is number} */
function isCount(value) {
    return Number.isSafeInteger(value) && /** @type {number} */ (value) >= 0;
}

/**
 * The earlier checks that recheck_upstream ran. Entries of the wrong type give no line.
 * @param {unknown} checks @returns {string[]}
 */
function upstreamCheckFacts(checks) {
    if (!Array.isArray(checks)) return [];
    return checks.flatMap(check => {
        if (!check || typeof check.step !== 'string' || !check.step || typeof check.passed !== 'boolean') return [];
        const details = [Number.isSafeInteger(check.exit_code) ? `exit ${check.exit_code}` : '',
            Number.isFinite(check.check_seconds) && check.check_seconds >= 0 ? `${check.check_seconds} s` : '']
            .filter(Boolean).join(', ');
        return [`Earlier check ${check.step}: ${check.passed ? 'passed' : 'failed'}${details ? ` (${details})` : ''}`];
    });
}

/** @param {unknown} value @returns {string[]} */
function textList(value) {
    return Array.isArray(value) ? value.filter(item => typeof item === 'string' && item) : [];
}

/**
 * The approval wait of a workflow step and its checklist. Fields of the wrong type give no line.
 * @param {any} approval @returns {string[]}
 */
function approvalFacts(approval) {
    if (!approval || typeof approval !== 'object' || Array.isArray(approval)) return [];
    const decision = typeof approval.decision === 'string' && approval.decision ? label(approval.decision) : 'needed';
    const by = typeof approval.source === 'string' && approval.source ? ` by ${approval.source}` : '';
    const why = typeof approval.reason === 'string' && approval.reason ? `: ${approval.reason}` : '';
    const facts = [`Approval: ${decision}${by}${why}`];
    for (const item of Array.isArray(approval.checklist) ? approval.checklist : []) {
        if (!item || typeof item.step !== 'string' || !item.step) continue;
        for (const check of textList(item.manual_checks)) facts.push(`Check before approval (${item.step}): ${check}`);
    }
    return facts;
}

const REVIEW_VERDICTS = new Map([['code', 'the code is wrong'], ['test', 'the check is wrong for this task'],
    ['task', 'the task is not clear'], ['environment', 'a tool, a service or the setup is the cause']]);

/**
 * The verdict of the failure review. A review without a usable answer also gives a line, because it can cost money.
 * @param {any} review @returns {string[]}
 */
function reviewFacts(review) {
    if (!review || typeof review.status !== 'string') return [];
    const result = review.status === 'completed' ? REVIEW_VERDICTS.get(review.verdict) ?? 'unknown verdict'
        : review.status === 'unavailable' ? 'no independent reviewer was available' : 'the reviewer gave no usable answer';
    return [`Failure review: ${result}${typeof review.model === 'string' && review.model ? ` (${review.model})` : ''}`];
}

/** @param {Job} job @returns {string[]} */
function workflowFacts(job) {
    const facts = [];
    if (typeof job.workflow_id === 'string' && JOB_ID.test(job.workflow_id)) {
        facts.push(`Workflow: ${job.workflow_id.slice(0, 8)}`);
    }
    if (typeof job.step_id === 'string' && job.step_id) facts.push(`Step: ${job.step_id}`);
    const prerequisites = workflowSteps(job.depends_on);
    if (prerequisites) facts.push(`Waits for: ${prerequisites}`);
    const sources = workflowSteps(job.results_from) || workflowSteps(job.upstream_sources);
    if (sources) facts.push(`Takes results from: ${sources}`);
    if (typeof job.result_status === 'string' && job.result_status) facts.push(`Result: ${job.result_status}`);
    if (isCount(job.upstream_chars)) {
        const estimate = isCount(job.upstream_estimated_tokens)
            ? ` (about ${job.upstream_estimated_tokens} tokens, estimate)` : '';
        facts.push(`Upstream: ${job.upstream_chars} characters${estimate}`);
    }
    if (typeof job.base_from === 'string' && job.base_from) facts.push(`Base from: ${job.base_from}`);
    for (const [field, title] of COMMIT_FACTS) {
        const value = job[field];
        if (typeof value === 'string' && COMMIT_ID.test(value)) facts.push(`${title}: ${value}`);
    }
    facts.push(...upstreamCheckFacts(job.upstream_checks));
    facts.push(...reviewFacts(job.diagnosis));
    for (const check of textList(job.manual_checks)) facts.push(`Manual check (not run by Relay): ${check}`);
    facts.push(...approvalFacts(job.approval));
    for (const [title, value] of [
        ['Workflow budget (USD)', job.workflow_budget_usd],
        ['Step reservation (USD)', job.workflow_budget_reservation_usd],
        ['Step budget charge (USD)', job.workflow_budget_charge_usd],
    ]) {
        if (typeof value === 'number' && Number.isFinite(value) && value >= 0) facts.push(`${title}: ${value}`);
    }
    if (job.status === 'skipped' && typeof job.stop_reason === 'string' && job.stop_reason) {
        const blockers = workflowSteps(job.blocked_by);
        facts.push(`Skipped: ${job.stop_reason}${blockers ? ` (blocked by ${blockers})` : ''}`);
    }
    return facts;
}

/** @param {Job} job */
function lastAttempt(job) {
    return Array.isArray(job.attempts) ? job.attempts.at(-1) : undefined;
}

/** @param {Job} job */
function verification(job) {
    if (job.verification_skipped === true) return 'Check skipped';
    const last = lastAttempt(job);
    if (job.verified === true || last?.verified === true) return 'Checks passed';
    if (Number.isInteger(last?.check_exit)) return `Check exited with code ${last?.check_exit}`;
    return 'No check result';
}

/** @param {Job} job */
function passed(job) {
    return job.verification_skipped !== true && (job.verified === true || lastAttempt(job)?.verified === true);
}

/**
 * Accept only a plan of [provider, model, effort] steps inside the permitted providers.
 * @param {any} data @param {string[]} providers
 */
function validPlan(data, providers) {
    return Array.isArray(data?.plan) && data.plan.length > 0 &&
        data.plan.every(/** @param {unknown} step */ step => Array.isArray(step) && step.length === 3 &&
            providers.includes(step[0]) && step.every(value => typeof value === 'string'));
}

/**
 * The icon id and theme color id for a job status. The extension maps them to ThemeIcon objects.
 * @param {Job} job @returns {{ icon: string, color?: string }}
 */
function statusIcon(job) {
    if (job.status === AWAITING_STEP_APPROVAL) return { icon: 'question', color: 'testing.iconQueued' };
    if (ACTIVE.has(job.status)) return { icon: 'loading~spin' };
    switch (job.status) {
        case 'completed': return job.verification_skipped === true ? { icon: 'check' } : { icon: 'pass', color: 'testing.iconPassed' };
        case 'awaiting_acceptance':
            return passed(job) ? { icon: 'eye', color: 'testing.iconPassed' } : { icon: 'eye' };
        case 'cancelled': return { icon: 'circle-slash' };
        case 'skipped': return { icon: 'debug-step-over' };
        case 'rejected': return { icon: 'close' };
        case 'quota_blocked':
        case 'rate_limited': return { icon: 'warning', color: 'testing.iconQueued' };
        default: return { icon: 'error', color: 'testing.iconFailed' };
    }
}

/**
 * The path part of a Git porcelain entry. A rename "R  old -> new" gives the new path.
 * @param {string} entry
 */
function changePath(entry) {
    const file = entry.slice(3);
    const code = entry.slice(0, 2);
    if (/[RC]/.test(code) && file.includes(' -> ')) return file.slice(file.lastIndexOf(' -> ') + 4);
    return file;
}

/** @param {Job} job @returns {{ entry: string, file: string, code: string }[]} */
function changeEntries(job) {
    const files = Array.isArray(job.changed_files) ? job.changed_files : [];
    return files.filter(/** @returns {file is string} */ file => typeof file === 'string' && CHANGE_ENTRY.test(file))
        .map(entry => ({ entry, file: changePath(entry), code: entry.slice(0, 2).trim() }));
}

/** @param {Job} job */
function changeCountText(job) {
    const count = changeEntries(job).length;
    return `${count} changed file${count === 1 ? '' : 's'}`;
}

/** @param {string | undefined} at */
function shortTime(at) {
    if (typeof at !== 'string') return '';
    const time = new Date(at);
    return Number.isNaN(time.getTime()) ? '' : time.toISOString().slice(0, 19).replace('T', ' ');
}

/** @param {Activity} entry */
function formatActivity(entry) {
    const worker = [entry.provider, entry.model].filter(Boolean).join(' / ');
    const parts = [label(entry.status) || 'unknown', label(entry.phase), worker,
        Number.isInteger(entry.attempts) ? `attempts ${entry.attempts}` : ''];
    return [shortTime(entry.at), parts.filter(Boolean).join(' · ')].filter(Boolean).join('  ');
}

/** @param {number | null | undefined} count */
function tokens(count) {
    if (typeof count !== 'number' || !Number.isFinite(count)) return '';
    if (count >= 1_000_000) return `${(count / 1_000_000).toFixed(1)}M`;
    if (count >= 1_000) return `${Math.round(count / 1_000)}k`;
    return String(count);
}

/** @param {Attempt} attempt */
function attemptResult(attempt) {
    if (attempt.verification_skipped === true) return ['Check skipped', label(attempt.failure)].filter(Boolean).join(' · ');
    if (attempt.verified === true) return 'checks passed';
    if (Number.isInteger(attempt.check_exit)) return `check exit ${attempt.check_exit}`;
    if (typeof attempt.failure === 'string' && attempt.failure) return label(attempt.failure);
    return 'no check result';
}

/** @param {Attempt} attempt @param {number} index */
function formatAttempt(attempt, index) {
    const worker = `${attempt.model ?? 'unknown model'}${attempt.effort ? ` (${attempt.effort})` : ''}`;
    const usage = [tokens(attempt.input_tokens) && `${tokens(attempt.input_tokens)} in`,
        tokens(attempt.output_tokens) && `${tokens(attempt.output_tokens)} out`].filter(Boolean).join(' / ');
    const parts = [
        attemptResult(attempt),
        typeof attempt.seconds === 'number' && Number.isFinite(attempt.seconds) ? `${Math.round(attempt.seconds)} s` : '',
        typeof attempt.cost_usd === 'number' && Number.isFinite(attempt.cost_usd) ? `$${attempt.cost_usd.toFixed(2)}` : '',
        usage,
    ];
    return `Attempt ${index + 1}: ${worker} · ${parts.filter(Boolean).join(' · ')}`;
}

/**
 * Jobs that finished since the previous refresh. A job that is new and already finished also counts.
 * The first refresh (no previous map) reports nothing, so opening VS Code does not replay old results.
 * @param {Map<string, string> | undefined} previous job id to status @param {Job[]} jobs
 */
function finishedSince(previous, jobs) {
    if (!previous) return [];
    return jobs.filter(job => !ACTIVE.has(job.status) &&
        (!previous.has(job.job_id) || ACTIVE.has(/** @type {string} */ (previous.get(job.job_id)))));
}

/** @param {boolean} hasActive @param {boolean} visible */
function pollDelay(hasActive, visible) {
    if (hasActive) return visible ? 3_000 : 10_000;
    return 30_000;
}

const QUOTA_INTERVAL_LIMIT = 24 * 60;

/** Zero minutes means that only the user starts a quota check. @param {unknown} minutes @returns {minutes is number} */
function validQuotaInterval(minutes) {
    return typeof minutes === 'number' && Number.isInteger(minutes) && minutes >= 0 && minutes <= QUOTA_INTERVAL_LIMIT;
}

/**
 * The time until the next regular quota check, or undefined for no check. Other windows and the dashboard use
 * the same schedule, so `checkedAt` can be newer than the last try of this window. `triedAt` stops a fast
 * repeat after a try that failed.
 * @param {{ minutes?: unknown, checked_at?: unknown } | undefined} checks @param {number} triedAt @param {number} now
 */
function quotaDelay(checks, triedAt, now) {
    if (!validQuotaInterval(checks?.minutes) || checks.minutes === 0) return undefined;
    const checked = typeof checks.checked_at === 'string' ? Date.parse(checks.checked_at) : NaN;
    // A time in the future comes from a clock that went back.
    const last = Math.max(Number.isNaN(checked) || checked > now ? 0 : checked, triedAt > now ? 0 : triedAt);
    return Math.max(0, last + checks.minutes * 60_000 - now);
}

/**
 * Check commands that fit the files at the folder root, best first.
 * @param {string[]} names file names at the folder root
 * @param {Record<string, string>} contents text of package.json, Makefile and pubspec.yaml when present
 * @returns {string[][]}
 */
function suggestVerifiers(names, contents) {
    const has = new Set(names);
    /** @type {string[][]} */
    const result = [];
    if (contents['package.json'] !== undefined) {
        /** @type {Record<string, unknown>} */
        let scripts = {};
        try {
            scripts = JSON.parse(contents['package.json'])?.scripts ?? {};
        } catch (error) {
            if (!(error instanceof SyntaxError)) throw error;
        }
        const tool = has.has('pnpm-lock.yaml') ? 'pnpm' : has.has('yarn.lock') ? 'yarn'
            : has.has('bun.lock') || has.has('bun.lockb') ? 'bun' : 'npm';
        if (typeof scripts === 'object' && scripts) {
            if (typeof scripts.test === 'string') result.push([tool, 'test']);
            for (const name of ['typecheck', 'lint', 'check']) {
                if (typeof scripts[name] === 'string') result.push([tool, 'run', name]);
            }
        }
    }
    const makefile = contents.Makefile;
    if (makefile !== undefined && /^test\s*:/m.test(makefile)) result.push(['make', 'test']);
    if (['pyproject.toml', 'pytest.ini', 'setup.cfg', 'tox.ini'].some(name => has.has(name))) {
        result.push(['python3', '-m', 'pytest']);
    }
    if (has.has('Cargo.toml')) result.push(['cargo', 'test']);
    if (has.has('go.mod')) result.push(['go', 'test', './...']);
    const pubspec = contents['pubspec.yaml'];
    if (pubspec !== undefined) result.push(/sdk:\s*flutter/.test(pubspec) ? ['flutter', 'test'] : ['dart', 'test']);
    return result;
}

/**
 * The task text for a job started from a file or a selection.
 * @param {{ instruction: string, file: string, startLine?: number, endLine?: number, text?: string }} input
 */
function contextPrompt({ instruction, file, startLine, endLine, text }) {
    const lines = startLine === undefined ? '' : endLine === undefined || endLine === startLine
        ? `, line ${startLine}` : `, lines ${startLine}-${endLine}`;
    const parts = [instruction.trim(), '', `Context: ${file}${lines}`];
    if (text !== undefined) {
        if (text.length > SELECTION_LIMIT) {
            parts.push('The selection is too long to include here. Read these lines from the file.');
        } else {
            const fence = text.includes('```') ? '````' : '```';
            parts.push(fence, text, fence);
        }
    }
    return parts.join('\n');
}

/** @param {string} text */
function editorPrompt(text) {
    const prompt = text.trim();
    if (!prompt) throw new Error('Write the task in the editor first.');
    if (prompt.length > EDITOR_PROMPT_LIMIT) {
        throw new Error(`The task is longer than ${EDITOR_PROMPT_LIMIT} characters. Shorten it.`);
    }
    return prompt;
}

/**
 * Validate job options from settings or from the options picker.
 * @param {{ taskType?: unknown, maxAttempts?: unknown, maxCostUsd?: unknown, attemptTimeoutMinutes?: unknown,
 *   preferredModel?: unknown,
 *   preferredEffort?: unknown, hostProvider?: unknown, hostReservePercent?: unknown,
 *   failureOutput?: unknown, diagnoseFailures?: unknown,
 *   allowUnknownHostQuota?: unknown, outsideAntigravity?: unknown, skipCheck?: unknown, worktree?: unknown }} raw
 * @param {string[]} taskTypes
 * @returns {JobOptions}
 */
function normalizeOptions(raw, taskTypes) {
    const taskType = raw.taskType ?? 'coding';
    if (typeof taskType !== 'string' || !taskTypes.includes(taskType)) {
        throw new Error('Set Relay: Task Type to a task type from the list.');
    }
    /** @type {JobOptions} */
    const options = { taskType };
    if (raw.maxAttempts !== undefined && raw.maxAttempts !== null) {
        if (![1, 2, 3].includes(/** @type {number} */ (raw.maxAttempts))) {
            throw new Error('Set Relay: Max Attempts to 1, 2, or 3.');
        }
        options.maxAttempts = /** @type {number} */ (raw.maxAttempts);
    }
    // An empty value sends no flag, so the runner keeps the value saved in the dashboard settings.
    for (const [key, title] of /** @type {const} */ ([
        ['failureOutput', 'Failure Output'], ['diagnoseFailures', 'Diagnose Failures'],
    ])) {
        const value = raw[key];
        if (value === undefined || value === null) continue;
        if (typeof value !== 'boolean') throw new Error(`Set Relay: ${title} to true or false, or leave it empty.`);
        options[key] = value;
    }
    if (raw.maxCostUsd !== undefined && raw.maxCostUsd !== null) {
        if (typeof raw.maxCostUsd !== 'number' || !Number.isFinite(raw.maxCostUsd) || raw.maxCostUsd <= 0) {
            throw new Error('Set Relay: Max Job Cost Usd to a positive number.');
        }
        options.maxCostUsd = raw.maxCostUsd;
    }
    // An empty timeout sends no flag, so the runner keeps a timeout saved in the dashboard settings.
    if (raw.attemptTimeoutMinutes !== undefined && raw.attemptTimeoutMinutes !== null) {
        const minutes = raw.attemptTimeoutMinutes;
        if (!Number.isInteger(minutes) || /** @type {number} */ (minutes) < 1) {
            throw new Error('Set Relay: Attempt Timeout Minutes to a whole number of 1 or more, or leave it empty.');
        }
        options.attemptTimeoutMinutes = /** @type {number} */ (minutes);
    }
    if (typeof raw.preferredModel === 'string' && raw.preferredModel.trim()) {
        options.preferredModel = raw.preferredModel.trim();
        if (typeof raw.preferredEffort === 'string' && raw.preferredEffort) {
            if (!EFFORTS.includes(raw.preferredEffort)) {
                throw new Error(`Set Relay: Preferred Effort to ${EFFORTS.join(', ')}, or leave it empty.`);
            }
            options.preferredEffort = raw.preferredEffort;
        }
    }
    // The runner rejects the reserve flags without a host, so they apply only when a host is set.
    if (raw.hostProvider !== undefined && raw.hostProvider !== null && raw.hostProvider !== '') {
        if (typeof raw.hostProvider !== 'string' || !PROVIDERS.includes(raw.hostProvider)) {
            throw new Error(`Set Relay: Host Provider to ${PROVIDERS.join(', ')}, or leave it empty.`);
        }
        options.hostProvider = raw.hostProvider;
        // An empty reserve sends no flag, so the runner keeps a reserve saved in the dashboard settings.
        const percent = raw.hostReservePercent;
        if (percent !== undefined && percent !== null) {
            if (!Number.isInteger(percent) || /** @type {number} */ (percent) < 0 || /** @type {number} */ (percent) > 100) {
                throw new Error('Set Relay: Host Reserve Percent to a whole number from 0 to 100, or leave it empty.');
            }
            options.hostReservePercent = /** @type {number} */ (percent);
        }
        if (raw.allowUnknownHostQuota === true) options.allowUnknownHostQuota = true;
    }
    // The editor sets this, not the user. A host can also come from the dashboard settings or the environment,
    // so the flag does not depend on Host Provider.
    if (raw.outsideAntigravity === true) options.outsideAntigravity = true;
    // Keep explicit job choices when the options picker validates the edited options again.
    if (raw.worktree === true) options.worktree = true;
    if (raw.skipCheck === true) {
        options.skipCheck = true;
        options.maxAttempts = 1;
    }
    return options;
}

/**
 * The runner rejects a failure review with fewer attempts, or without a second provider for an independent reviewer.
 * @param {Partial<JobOptions>} options @param {string[]} providers
 */
function reviewPossible(options, providers) {
    return options.skipCheck !== true && options.maxAttempts === 3 && new Set(providers).size >= 2;
}

/**
 * The retry lines of the plan. The runner plan has priority, because the runner also applies the dashboard settings.
 * @param {{ failure_output?: unknown, diagnose_failures?: unknown }} plan @param {JobOptions} options @param {string[]} providers
 * @returns {string[]}
 */
function planRetries(plan, options, providers) {
    if (options.skipCheck) return [];
    if (typeof plan.diagnose_failures !== 'boolean') {
        return options.diagnoseFailures ? ['Failure review: off (needs Relay runner 1.14.0 or later)'] : [];
    }
    const output = typeof plan.failure_output === 'boolean' ? plan.failure_output : options.failureOutput;
    const review = plan.diagnose_failures ? 'on (adds one paid run after two failed attempts)'
        : options.diagnoseFailures && !reviewPossible(options, providers) ? 'off (needs Max attempts 3 and two providers)' : 'off';
    return [`Check output in retries: ${choiceText(output)}`, `Failure review: ${review}`];
}

/** @param {boolean | undefined} value */
function choiceText(value) {
    return value === undefined ? 'runner default' : value ? 'on' : 'off';
}

/**
 * Inside the Antigravity editor, a Gemini host delegates natively, so Relay must not start agy there.
 * @param {unknown} appName The editor name from vscode.env.appName.
 */
function isAntigravityEditor(appName) {
    return typeof appName === 'string' && /antigravity/i.test(appName);
}

/**
 * The host line of the plan. It comes from the runner plan, because the runner also applies a host saved in the
 * dashboard settings or set in AGY_ORCHESTRATOR_HOST_PROVIDER. The plan does not report the unknown-quota override.
 * @param {{ host_provider?: unknown, host_reserve_percent?: unknown }} plan @param {JobOptions} options
 */
function planHost(plan, options) {
    const host = plan.host_provider;
    if (typeof host !== 'string' || !PROVIDERS.includes(host)) return 'Host provider: none';
    const terms = [];
    if (Number.isInteger(plan.host_reserve_percent)) terms.push(`keep ${plan.host_reserve_percent}% of its quota`);
    if (options.allowUnknownHostQuota && options.hostProvider === host) terms.push('share an unknown quota');
    return terms.length ? `Host provider: ${host} (${terms.join(', ')})` : `Host provider: ${host}`;
}

/** @param {JobOptions} options */
function describeOptions(options) {
    return [
        `Workspace: ${options.worktree ? 'new worktree' : 'current folder'}`,
        `Task type: ${label(options.taskType)}`,
        `Max attempts: ${options.maxAttempts ?? 'runner default'}`,
        `Max job cost: ${options.maxCostUsd === undefined ? 'no limit' : `$${options.maxCostUsd}`}`,
        `Attempt timeout: ${options.attemptTimeoutMinutes === undefined ? 'runner default' : `${options.attemptTimeoutMinutes} minutes`}`,
        `Preferred model: ${options.preferredModel
            ? `${options.preferredModel}${options.preferredEffort ? ` (${options.preferredEffort})` : ''}`
            : 'router choice'}`,
    ];
}

const USAGE_FILTERS = /** @type {const} */ (['provider', 'task', 'project', 'host']);
const FILTER_LIMIT = 1024;
const CHATS_MISSING = 'The cost of your other chats is not available, so the alert counts only Relay jobs.';

/** @param {unknown} value @returns {value is number} */
function isAmount(value) {
    return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

/** @param {number} value */
function money(value) {
    return value > 0 && value < 0.01 ? '<$0.01' : `$${value.toFixed(2)}`;
}

/** @param {number} seconds */
function duration(seconds) {
    if (seconds < 90) return `${Math.round(seconds)} s`;
    return seconds < 5400 ? `${Math.round(seconds / 60)} min` : `${(seconds / 3600).toFixed(1)} h`;
}

/** The cost and the worker time of a job. The runner adds them up. @param {Job} job */
function totalsText(job) {
    const { cost_usd: cost, seconds, tokens: count } = job.totals ?? {};
    return {
        short: [isAmount(cost) ? money(cost) : '', isAmount(seconds) && seconds > 0 ? duration(seconds) : ''].filter(Boolean).join(' · '),
        tokens: isAmount(count) && count > 0 ? `${tokens(count)} tokens` : '',
    };
}

/** @param {any} value @returns {value is Attention} */
function validAttention(value) {
    return Boolean(value) && ['approve_step', 'review', 'recover'].includes(value.kind) && Number.isInteger(value.order);
}

/** The jobs that need a decision, in the order of the runner. @param {Job[]} jobs */
function attentionJobs(jobs) {
    return jobs.filter(job => validAttention(job.attention)).sort((left, right) => left.attention.order - right.attention.order);
}

/** @param {Attention} attention @param {Date} now */
function attentionText(attention, now) {
    const minutes = attention.expires_at ? Math.round((new Date(attention.expires_at).getTime() - now.getTime()) / 60_000) : NaN;
    const waiting = Array.isArray(attention.waiting_steps) ? attention.waiting_steps.length : 0;
    return [
        { approve_step: 'approve or reject', review: 'review', recover: 'recover or leave' }[attention.kind],
        Number.isNaN(minutes) ? '' : minutes < 1 ? 'the wait ends now' : `${minutes < 120 ? `${minutes} min` : `${Math.round(minutes / 60)} h`} left`,
        waiting ? `${waiting} step${waiting === 1 ? '' : 's'} wait${waiting === 1 ? 's' : ''}` : '',
    ].filter(Boolean).join(' · ');
}

/**
 * What earlier jobs with this model cost. The runner gives no number for a small sample.
 * @param {any} data the plan of the runner @param {number} index
 */
function forecastText(data, index) {
    const row = Array.isArray(data.forecast) ? data.forecast[index] : undefined;
    if (!row || !['task', 'model'].includes(row.basis) || !Number.isInteger(row.jobs)) return '';
    const cost = isAmount(row.median_cost_usd) && isAmount(row.p90_cost_usd)
        ? `usually ${money(row.median_cost_usd)}, 90% below ${money(row.p90_cost_usd)}` : 'cost not known';
    const time = isAmount(row.median_seconds) ? `, ${duration(row.median_seconds)}` : '';
    return `${cost}${time} (${row.jobs} earlier ${row.basis === 'task' ? 'jobs of this type' : 'jobs with this model'})`;
}

/**
 * Runner arguments for a usage query from a web view. The view is not trusted, so each value gets a check.
 * @param {any} query
 */
function usageArgs(query) {
    const { days = '30' } = query ?? {};
    if (days !== 'all' && !(typeof days === 'string' && /^[1-9]\d{0,2}$/.test(days))) throw new Error('Select a valid time range.');
    const args = ['usage', days === 'all' ? '--all' : `--days=${days}`];
    for (const name of USAGE_FILTERS) {
        const value = query?.[name];
        if (value === undefined || value === '') continue;
        if (typeof value !== 'string' || value.length > FILTER_LIMIT || value.includes('\0')) throw new Error('Select a valid filter.');
        // One attached value, so a value that starts with "-" cannot become an option.
        args.push(`--${name}=${value}`);
    }
    return args;
}

/**
 * Name what each amount covers. An older runner does not count the other chats.
 * @param {any} report
 */
function spendLines(report) {
    const relay = `Relay jobs in all projects: ${money(report.today.cost_usd)} today, ` +
        `${money(report.totals.cost_usd)} in ${report.days} days`;
    const chats = isAmount(report.chats?.today?.cost_usd) && isAmount(report.chats?.totals?.cost_usd)
        ? [`Other Claude and Codex chats: ${money(report.chats.today.cost_usd)} today, ` +
            `${money(report.chats.totals.cost_usd)} in ${report.days} days`] : [];
    return [relay, ...chats, 'At API prices. With a subscription, this is not the amount that you pay.'];
}

/**
 * The warning for the daily limit, or undefined while the cost is lower. `mark` is the same for the whole day,
 * so the warning shows one time for each day and setting.
 * @param {any} report @param {unknown} limit @param {boolean} withChats
 */
function spendAlert(report, limit, withChats) {
    if (!isAmount(limit) || limit === 0 || !isAmount(report?.today?.cost_usd)) return undefined;
    const jobs = report.today.cost_usd;
    const chats = withChats && isAmount(report.chats?.today?.cost_usd) ? report.chats.today.cost_usd : undefined;
    const today = jobs + (chats ?? 0);
    if (today < limit) return undefined;
    const cost = chats === undefined ? `Relay jobs cost ${money(today)} today.`
        : `Relay jobs and your other chats cost ${money(today)} today (${money(jobs)} and ${money(chats)}).`;
    return {
        mark: `${report.to}/${limit}${withChats ? '/chats' : ''}`,
        message: `${cost}${withChats && chats === undefined ? ` ${CHATS_MISSING}` : ''} Your alert is set to ${money(limit)}. ` +
            'Relay does not stop jobs at this limit.',
    };
}

/** @param {any} report */
function validUsage(report) {
    return isAmount(report?.today?.cost_usd) && isAmount(report?.totals?.cost_usd) && Array.isArray(report?.series?.points) &&
        Array.isArray(report?.quota) && Array.isArray(report?.insights) && Boolean(report?.groups && report?.attention);
}

/**
 * The status bar text. It is empty when there is nothing to show.
 * @param {{ active: number, waiting: number, today?: number }} state
 */
function statusText({ active, waiting, today }) {
    const parts = [active ? `$(loading~spin) ${active} active` : '', waiting ? `$(bell-dot) ${waiting}` : '',
        today === undefined ? '' : `${active || waiting ? '' : '$(graph) '}${money(today)} today`].filter(Boolean);
    return parts.length ? `Relay ${parts.join(' · ')}` : '';
}

/** @param {any} trace @param {Job} job */
function traceDocument(trace, job) {
    const lines = [`# ${jobTitle(job)}`, '', [label(job.status), job.model, totalsText(job).short].filter(Boolean).join(' · '), ''];
    if (trace?.available !== true || !Array.isArray(trace.steps)) {
        return [...lines, typeof trace?.reason === 'string' ? trace.reason : 'No activity.', ''].join('\n');
    }
    if (trace.truncated) lines.push(`Only the last ${trace.steps.length} steps are shown.`, '');
    // A fence that is longer than each fence in the text, so a worker cannot end the block early.
    const block = /** @param {string} text */ text => {
        const longest = Math.max(2, ...[...text.matchAll(/`+/g)].map(match => match[0].length));
        return ['`'.repeat(longest + 1), text, '`'.repeat(longest + 1), ''];
    };
    for (const step of trace.steps) {
        if (step?.kind === 'message') lines.push('## Message', '', ...block(String(step.text ?? '')));
        else if (step) {
            lines.push(`## ${label(step.name) || 'Tool'}${step.error ? ' (error)' : ''}`, '', ...block(String(step.input ?? '')));
            if (typeof step.output === 'string') lines.push(...block(step.output || '(no output)'));
        }
    }
    return lines.join('\n');
}

/**
 * Quick-pick items for the task types. The current type comes first because a single-select quick pick
 * highlights the first item, so Enter keeps the current type.
 * @param {{ id: string, description: string }[]} catalog @param {string | undefined} current
 */
function taskTypeItems(catalog, current) {
    const items = catalog.map(task => ({
        label: label(task.id),
        description: task.id === current ? ['current', task.description].filter(Boolean).join(' · ') : task.description,
        id: task.id,
    }));
    const index = items.findIndex(item => item.id === current);
    return index <= 0 ? items : [items[index], ...items.slice(0, index), ...items.slice(index + 1)];
}

module.exports = {
    ACTIVE, AWAITING_STEP_APPROVAL, EFFORTS, JOB_ID, PROVIDERS, SELECTION_LIMIT, attentionJobs, attentionText,
    changeCountText, changeEntries, changePath, choiceText, contextPrompt, describeOptions, editorPrompt, finishedSince, forecastText, formatActivity,
    formatAttempt, groupByOrchestrator, isAntigravityEditor, jobTitle, jobWorkspace, label, money, normalizeOptions, passed, planHost, planRetries, pollDelay, quotaDelay,
    reviewPossible, CHATS_MISSING, spendAlert, spendLines, statusIcon, statusText, suggestVerifiers, taskTypeItems, totalsText, traceDocument, usageArgs, validJob, validPlan, validQuotaInterval, validUsage,
    verification, workflowFacts,
};
