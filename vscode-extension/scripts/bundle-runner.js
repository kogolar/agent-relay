// @ts-check
'use strict';

// Copy the runner into the extension package. The copy exists only at build time, so the
// repository keeps one source for the runner. See docs/adr/0015-bundle-runner-in-extension.md.

const fs = require('node:fs');
const path = require('node:path');

const SOURCE = path.resolve(__dirname, '../../skills/agent-relay/scripts');
const TARGET = path.resolve(__dirname, '../bundled-runner');
// The dashboard Guide tab shows this file. In a skill install it is one folder above the scripts.
const GUIDE = path.resolve(SOURCE, '../GUIDE.md');

/** @param {string} name */
function isRunnerFile(name) {
    if (name.startsWith('test_')) return false;
    return name.endsWith('.py') || name.endsWith('.json') || name.endsWith('.html') ||
        name.endsWith('.js') || name.endsWith('.css');
}

function runnerFiles() {
    const files = fs.readdirSync(SOURCE, { withFileTypes: true })
        .filter(entry => entry.isFile() && isRunnerFile(entry.name))
        .map(entry => entry.name);
    return [...files, path.basename(GUIDE)].sort();
}

/** @param {string} name */
function sourceOf(name) {
    return name === path.basename(GUIDE) ? GUIDE : path.join(SOURCE, name);
}

function bundle() {
    const files = runnerFiles();
    if (!files.includes('orchestrator_job.py')) {
        throw new Error(`No runner in ${SOURCE}. Build the extension from a full repository checkout.`);
    }
    fs.rmSync(TARGET, { recursive: true, force: true });
    fs.mkdirSync(TARGET);
    for (const name of files) fs.copyFileSync(sourceOf(name), path.join(TARGET, name));
    return files;
}

module.exports = { SOURCE, TARGET, GUIDE, bundle, runnerFiles };

if (require.main === module) {
    const files = bundle();
    console.log(`Copied ${files.length} runner files to ${path.relative(process.cwd(), TARGET) || TARGET}.`);
}
