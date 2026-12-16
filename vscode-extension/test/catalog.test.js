const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const path = require('node:path');
const { test } = require('node:test');
const manifest = require('../package.json');
const model = require('../model');

// The settings copy the runner's choices. This test fails when the runner adds or renames one.
test('settings match the task types, efforts and providers of the runner', () => {
    const scripts = path.resolve(__dirname, '../../skills/model-orchestrator/scripts');
    const source = [
        'import json, sys',
        'sys.path.insert(0, sys.argv[1])',
        'import routing, orchestrator_settings',
        'print(json.dumps({"tasks": {k: v["description"] for k, v in routing.TASK_ROUTES.items()},',
        '    "efforts": list(routing.VALID_EFFORTS), "providers": list(orchestrator_settings.PROVIDERS)}))',
    ].join('\n');
    const runner = JSON.parse(execFileSync('python3', ['-I', '-c', source, scripts], { encoding: 'utf8' }));
    const properties = manifest.contributes.configuration.properties;
    const taskType = properties['modelOrchestrator.taskType'];
    assert.deepEqual(taskType.enum, Object.keys(runner.tasks));
    assert.deepEqual(taskType.enumDescriptions, Object.values(runner.tasks));
    assert.deepEqual(properties['modelOrchestrator.preferredEffort'].enum, ['', ...runner.efforts]);
    assert.deepEqual(model.EFFORTS, runner.efforts);
    assert.deepEqual(model.PROVIDERS, runner.providers);
    assert.deepEqual(properties['modelOrchestrator.providers'].items.enum, runner.providers);
});
