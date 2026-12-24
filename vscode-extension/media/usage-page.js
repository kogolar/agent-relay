// Connects the shared usage charts to the extension. The extension checks each message again.
/* global acquireVsCodeApi, RelayUsage */
'use strict';

(() => {
    const vscode = acquireVsCodeApi();
    const message = document.getElementById('message');
    const root = document.getElementById('report');
    const send = (type, fields = {}) => vscode.postMessage({ type, ...fields });
    let query = {};
    const view = document.body.dataset.mode === 'brief'
        ? RelayUsage.brief(root, { open: () => send('open'), review: () => send('review') })
        : RelayUsage.full(root, {
            query: change => {
                query = { ...query, ...change };
                send('query', { query });
            },
            openJob: id => send('openJob', { id }),
            openJobs: (ids, title) => send('openJobs', { ids, title }),
            saveCsv: (content, name) => send('saveCsv', { content, name }),
            checkQuota: () => {
                view.set({ checking: true, problems: {} });
                send('checkQuota');
            },
            setQuotaInterval: minutes => send('setQuotaInterval', { minutes }),
        });
    window.addEventListener('message', ({ data }) => {
        if (data.type === 'report') {
            message.hidden = true;
            view.update(data.report);
        } else if (data.type === 'problem') {
            message.hidden = false;
            message.textContent = data.text;
        } else if (data.type === 'quota') {
            view.set({ checking: false, problems: data.problems });
        }
    });
    send('ready');
})();
