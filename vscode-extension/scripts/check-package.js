// @ts-check
'use strict';

// Fail when the extension package would hold other files than the permitted list. This stops
// tests, caches, build tools, or local files from reaching the Marketplace.

const { execFileSync } = require('node:child_process');
const path = require('node:path');
const { bundle, runnerFiles } = require('./bundle-runner');

const ROOT = path.resolve(__dirname, '..');
const EXTENSION_FILES = [
    'CHANGELOG.md', 'LICENSE', 'README.md', 'activity-bar.svg', 'extension.js', 'icon.png',
    'media/usage-light.svg', 'media/usage-page.css', 'media/usage-page.js', 'model.js', 'package.json', 'runner.js', 'usage.js',
];

function expectedFiles() {
    return [...EXTENSION_FILES, ...runnerFiles().map(name => `bundled-runner/${name}`)].sort();
}

function packagedFiles() {
    const output = execFileSync('npx', ['--yes', '@vscode/vsce', 'ls', '--no-dependencies'], {
        cwd: ROOT, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'],
    });
    return output.split('\n').map(line => line.trim()).filter(Boolean).sort();
}

/** @param {string[]} expected @param {string[]} actual */
function compare(expected, actual) {
    const extra = actual.filter(name => !expected.includes(name));
    const missing = expected.filter(name => !actual.includes(name));
    return { extra, missing };
}

module.exports = { compare, expectedFiles };

if (require.main === module) {
    bundle();
    const { extra, missing } = compare(expectedFiles(), packagedFiles());
    if (extra.length || missing.length) {
        if (extra.length) console.error(`Files that must not be in the package:\n  ${extra.join('\n  ')}`);
        if (missing.length) console.error(`Files that are missing from the package:\n  ${missing.join('\n  ')}`);
        console.error('Update .vscodeignore, or update the permitted list in scripts/check-package.js.');
        process.exit(1);
    }
    console.log(`The package holds the ${expectedFiles().length} permitted files.`);
}
