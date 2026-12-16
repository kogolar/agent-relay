// @ts-check
'use strict';

// Copy the runner into the extension package. The copy exists only at build time, so the
// repository keeps one source for the runner. See docs/adr/0015-bundle-runner-in-extension.md.

const fs = require('node:fs');
const path = require('node:path');

const SOURCE = path.resolve(__dirname, '../../skills/model-orchestrator/scripts');
const TARGET = path.resolve(__dirname, '../bundled-runner');

/** @param {string} name */
function isRunnerFile(name) {
    if (name.startsWith('test_')) return false;
    return name.endsWith('.py') || name.endsWith('.json') || name.endsWith('.html');
}

function runnerFiles() {
    return fs.readdirSync(SOURCE, { withFileTypes: true })
        .filter(entry => entry.isFile() && isRunnerFile(entry.name))
        .map(entry => entry.name)
        .sort();
}

function bundle() {
    const files = runnerFiles();
    if (!files.includes('orchestrator_job.py')) {
        throw new Error(`No runner in ${SOURCE}. Build the extension from a full repository checkout.`);
    }
    fs.rmSync(TARGET, { recursive: true, force: true });
    fs.mkdirSync(TARGET);
    for (const name of files) fs.copyFileSync(path.join(SOURCE, name), path.join(TARGET, name));
    return files;
}

module.exports = { SOURCE, TARGET, bundle, runnerFiles };

if (require.main === module) {
    const files = bundle();
    console.log(`Copied ${files.length} runner files to ${path.relative(process.cwd(), TARGET) || TARGET}.`);
}
