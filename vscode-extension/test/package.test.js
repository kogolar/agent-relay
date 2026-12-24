const assert = require('node:assert/strict');
const { test } = require('node:test');

test('the bundled runner leaves out tests and caches but keeps its data files', () => {
    const { runnerFiles } = require('../scripts/bundle-runner');
    const files = runnerFiles();
    for (const name of [
        'orchestrator_job.py', 'runtime_state.py', 'workflow_results.py', 'models.json',
        'dashboard_live.html', 'dashboard_snapshot.html', 'guide_page.py', 'GUIDE.md',
        'usage_view.js', 'usage_view.css',
    ]) {
        assert.ok(files.includes(name), `${name} is missing`);
    }
    assert.ok(!files.some(name => name.startsWith('test_')), 'a test file is in the bundle');
    assert.ok(!files.some(name => name.includes('__pycache__') || name.endsWith('.pyc')), 'a cache file is in the bundle');
});

test('the package check finds extra and missing files', () => {
    const { compare, expectedFiles } = require('../scripts/check-package');
    const expected = expectedFiles();
    assert.ok(expected.includes('bundled-runner/orchestrator_job.py'));
    assert.deepEqual(compare(expected, expected), { extra: [], missing: [] });
    const actual = [...expected.filter(name => name !== 'extension.js'), 'test/runner.test.js'];
    assert.deepEqual(compare(expected, actual), { extra: ['test/runner.test.js'], missing: ['extension.js'] });
});
