// Charts for the usage report (ADR-0044). The live dashboard and the VS Code extension both load this file.
// It sets styles only through the CSS object model, so a strict content security policy can stay in place.
// It writes all report values as text, never as HTML, because job records are local but not trusted.
const RelayUsage = (() => {
 'use strict';
 const PROVIDERS = ['gemini', 'claude', 'codex'];
 const MEASURES = {cost:'Cost', tokens:'Tokens'};
 const GROUPS = {model:'Model', task:'Task', project:'Project', provider:'Provider', effort:'Effort', host:'Host'};
 const RANGES = [['7', '7 days'], ['30', '30 days'], ['90', '90 days'], ['all', 'All']];
 const SPEND = {relay:'Relay jobs', claude:'Other Claude chats', codex:'Other Codex chats'};
 const TOKENS = [['fresh_input_tokens', 'New input', 'fresh'], ['cache_read_tokens', 'Cached input', 'cached'],
  ['output_tokens', 'Output', 'output']];
 const LEVELS = {save:['↓', 'Save'], warn:['!', 'Check'], info:['i', 'Note']};
 const STATUS = {completed:'Approved', awaiting_acceptance:'Needs review', awaiting_step_approval:'Waits for step approval',
  waiting_for_approval:'Waiting for approval', authentication_required:'Sign-in required'};
 const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
 const TICKS = 4;
 const CHECK_MINUTES = [1, 3, 5, 10, 15, 30, 60];

 const compact = new Intl.NumberFormat(undefined, {notation:'compact', maximumFractionDigits:1});
 const whole = new Intl.NumberFormat(undefined, {maximumFractionDigits:0});
 const cents = new Intl.NumberFormat(undefined, {style:'currency', currency:'USD'});
 const dollars = new Intl.NumberFormat(undefined, {style:'currency', currency:'USD', maximumFractionDigits:0});

 function money(value) {
  if (value === null || value === undefined) return 'Unknown';
  if (value > 0 && value < .01) return '<' + cents.format(.01);
  return (value >= 1000 ? dollars : cents).format(value);
 }
 // A sum leaves out unknown costs, so it is a minimum and never shows them as zero.
 function total(row) {
  if (!row.unknown_cost_attempts) return money(row.cost_usd);
  if (!row.cost_usd) return 'Unknown';
  return '≥\u00a0' + (row.cost_usd < .01 ? cents.format(0) : money(row.cost_usd));
 }
 function unknownCost(row) { return plural(row.unknown_cost_attempts, 'attempt') + ' without a known cost'; }
 function totalCell(row) {
  const result = el('span', '', total(row));
  if (row.unknown_cost_attempts) result.title = unknownCost(row);
  return result;
 }
 function tokens(value) { return compact.format(value); }
 function percent(value) { return value === null || value === undefined ? '—' : whole.format(100 * value) + '%'; }
 function duration(seconds) {
  if (seconds === null || seconds === undefined) return '—';
  if (seconds < 90) return Math.round(seconds) + ' s';
  if (seconds < 5400) return Math.round(seconds / 60) + ' min';
  return (seconds / 3600).toFixed(1) + ' h';
 }
 function plural(count, word) { return whole.format(count) + ' ' + word + (count === 1 ? '' : 's'); }
 function words(value) { return String(value ?? '').replaceAll('_', ' ').replace(/^./, first => first.toUpperCase()); }
 function statusName(status) { return STATUS[status] || words(status); }
 function day(value) {
  const [year, month, date] = value.split('-').map(Number);
  return new Date(year, month - 1, date).toLocaleDateString(undefined, {month:'short', day:'numeric'});
 }
 function moment(value) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? '—' :
   date.toLocaleString(undefined, {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'});
 }
 function ago(value, now) {
  const minutes = Math.max(0, Math.round((now - new Date(value)) / 60000));
  return minutes < 1 ? 'now' : minutes < 90 ? minutes + ' min ago' : minutes < 2880 ? Math.round(minutes / 60) + ' h ago' :
   Math.round(minutes / 1440) + ' days ago';
 }
 function until(value, now) {
  const minutes = Math.round((new Date(value) - now) / 60000);
  return minutes < 1 ? 'now' : minutes < 90 ? 'in ' + minutes + ' min' : minutes < 2880 ? 'in ' + Math.round(minutes / 60) + ' h' :
   'in ' + Math.round(minutes / 1440) + ' days';
 }
 function keyName(field, key) {
  if (field === 'project') return key.split('/').filter(Boolean).pop() || key;
  if (field === 'host' && key === 'none') return 'No host recorded';
  return ['task', 'provider', 'host', 'effort'].includes(field) ? words(key) : key;
 }

 function el(tag, className, ...content) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  result.append(...content.filter(item => item !== null && item !== undefined));
  return result;
 }
 function button(title, onClick, className) {
  const result = el('button', className, title);
  result.type = 'button';
  result.addEventListener('click', onClick);
  return result;
 }
 function swatch(series) {
  const result = el('i', 'u-swatch');
  result.dataset.series = series;
  return result;
 }
 function legend(items) {
  return el('ul', 'u-legend', ...items.map(([series, name, value]) =>
   el('li', '', swatch(series), name, value === undefined ? null : el('strong', '', value))));
 }
 function card(title, note, controls, ...content) {
  return el('section', 'u-card', el('header', 'u-card-head',
   el('div', '', el('h2', '', title), note ? el('p', 'u-note', note) : null), controls), ...content);
 }
 function segmented(name, options, current, choose) {
  const group = el('div', 'u-segmented');
  group.setAttribute('role', 'group');
  group.setAttribute('aria-label', name);
  for (const [value, title] of options) {
   const item = button(title, () => choose(value));
   item.setAttribute('aria-pressed', String(value === current));
   group.append(item);
  }
  return group;
 }
 // `columns` holds [title, cell text or node, numeric].
 function table(columns, rows, label) {
  const result = el('table', 'u-table');
  result.setAttribute('aria-label', label);
  const head = result.createTHead().insertRow();
  for (const [title, , numeric] of columns) {
   const cell = el('th', numeric ? 'u-number' : '', title);
   cell.scope = 'col';
   head.append(cell);
  }
  const body = result.createTBody();
  for (const row of rows) {
   const line = body.insertRow();
   for (const [, value, numeric] of columns) {
    const cell = line.insertCell();
    if (numeric) cell.className = 'u-number';
    cell.append(value(row));
   }
  }
  return el('div', 'u-scroll', result);
 }

 // One tooltip for all charts of a page. Marks also show it on keyboard focus.
 function tooltip(root) {
  const box = el('div', 'u-tip');
  box.hidden = true;
  box.setAttribute('role', 'tooltip');
  root.append(box);
  const hide = () => { box.hidden = true; };
  root.addEventListener('keydown', event => { if (event.key === 'Escape') hide(); });
  return (mark, lines) => {
   const show = () => {
    const [title, ...rest] = lines();
    box.replaceChildren(el('strong', '', title), ...rest.map(line => Array.isArray(line) ?
     el('div', 'u-tip-row', line[2] ? swatch(line[2]) : null, el('span', '', line[0]), el('b', '', line[1])) : el('div', '', line)));
    box.hidden = false;
    const target = mark.getBoundingClientRect(), page = root.getBoundingClientRect();
    const left = target.left - page.left + target.width / 2 - box.offsetWidth / 2;
    box.style.left = Math.max(0, Math.min(left, page.width - box.offsetWidth)) + 'px';
    const above = target.top - page.top - box.offsetHeight - 8;
    box.style.top = (target.top - box.offsetHeight - 8 < 0 ? target.bottom - page.top + 8 : above) + 'px';
   };
   mark.addEventListener('pointerenter', show);
   mark.addEventListener('pointerleave', hide);
   mark.addEventListener('focus', show);
   mark.addEventListener('blur', hide);
  };
 }

 function scale(largest) {
  if (!(largest > 0)) return {top:1, ticks:[0]};
  const rough = largest / TICKS, power = 10 ** Math.floor(Math.log10(rough));
  const step = power * ([1, 2, 2.5, 5, 10].find(factor => factor * power >= rough) ?? 10);
  const count = Math.ceil(largest / step - 1e-9);
  return {top:step * count, ticks:Array.from({length:count + 1}, (_, index) => index * step)};
 }
 // `parts` gives [series, value] from the baseline to the top. `lines` gives the tooltip of a point.
 function columns(points, parts, format, lines, tip, name, plain) {
  const totals = points.map(point => parts(point).reduce((sum, [, value]) => sum + value, 0));
  const {top, ticks} = scale(Math.max(0, ...totals));
  const plot = el('div', 'u-plot' + (plain ? ' u-plain' : ''));
  plot.setAttribute('role', 'group');
  plot.setAttribute('aria-label', name);
  if (!plain) for (const tick of ticks) {
   const line = el('div', 'u-grid', el('span', '', format(tick)));
   line.style.bottom = 100 * tick / top + '%';
   plot.append(line);
  }
  const every = Math.ceil(points.length / 8);
  const bars = el('div', 'u-columns');
  points.forEach((point, index) => {
   const bar = el('div', 'u-bar');
   bar.style.height = 100 * totals[index] / top + '%';
   for (const [series, value] of parts(point)) {
    if (!(value > 0)) continue;
    const part = el('i', 'u-part');
    part.dataset.series = series;
    part.style.flexGrow = value;
    bar.prepend(part);
   }
   const column = el('div', 'u-column', bar);
   if (!plain && index % every === 0) column.append(el('span', 'u-tick', day(point.start)));
   column.tabIndex = plain ? -1 : 0;
   column.setAttribute('role', 'img');
   column.setAttribute('aria-label', lines(point).map(line => Array.isArray(line) ? line[0] + ' ' + line[1] : line).join(', '));
   tip(column, () => lines(point));
   bars.append(column);
  });
  plot.append(bars);
  return plot;
 }
 function providerParts(measure) {
  return point => PROVIDERS.map(provider => {
   const part = point.providers[provider];
   return [provider, part ? (measure === 'cost' ? part.cost_usd : part.tokens) : 0];
  });
 }
 function dayTitle(report, point) { return (report.series.bucket === 'week' ? 'Week of ' : '') + day(point.start); }
 function pointLines(report, measure) {
  const format = measure === 'cost' ? money : tokens;
  return point => [dayTitle(report, point), ...providerParts(measure)(point).filter(([, value]) => value > 0)
   .map(([provider, value]) => [words(provider), format(value), provider]), [plural(point.jobs, 'job'), format(
    measure === 'cost' ? point.cost_usd : point.fresh_input_tokens + point.cache_read_tokens + point.output_tokens)],
   ...(point.unknown_cost_attempts ? [unknownCost(point)] : [])];
 }

 function delta(current, before, days) {
  if (typeof before !== 'number' || typeof current !== 'number' || !(before > 0)) return null;
  const change = current / before - 1;
  return (change > .005 ? '▲ ' : change < -.005 ? '▼ ' : '') + whole.format(Math.abs(100 * change)) + '% against the ' +
   days + ' days before';
 }
 function tile(title, value, ...notes) {
  return el('div', 'u-tile', el('span', 'u-tile-name', title), el('strong', '', value),
   ...notes.filter(Boolean).map(note => el('span', 'u-note', note)));
 }
 // An older report has no chats. A filter or the user can also turn them off.
 function allToday(report) { return report.today.cost_usd + (report.chats ? report.chats.today.cost_usd : 0); }
 function spendParts(report) {
  const chats = new Map((report.chats?.points || []).map(point => [point.start, point]));
  return point => Object.keys(SPEND).map(name => [name, name === 'relay' ? point.cost_usd : chats.get(point.start)?.providers[name] || 0]);
 }
 function spendLines(report) {
  const parts = spendParts(report);
  return point => {
   const used = parts(point).filter(([, value]) => value > 0);
   return [dayTitle(report, point), ...used.map(([name, value]) => [SPEND[name], money(value), name]),
    ['Total', money(used.reduce((sum, [, value]) => sum + value, 0))]];
  };
 }
 function chatNote(chats) {
  return [chats.totals.unpriced_requests ? plural(chats.totals.unpriced_requests, 'request') + ' without a known price ' +
    (chats.totals.unpriced_requests === 1 ? 'is' : 'are') + ' not in the cost.' : '',
   chats.unreadable_logs ? 'Relay could not read ' + plural(chats.unreadable_logs, 'log') + '.' : '',
   chats.not_counted.length ? chats.not_counted.map(words).join(', ') + ' chats are not included, because that CLI does not report their tokens.' : '',
  ].filter(Boolean).join(' ');
 }
 function spendCard(report, state, draw, tip) {
  const chats = report.chats;
  if (!chats) return null;
  const parts = spendParts(report), points = report.series.points;
  const sums = Object.keys(SPEND).map((name, index) => [name, points.reduce((sum, point) => sum + parts(point)[index][1], 0)]);
  const all = report.totals.cost_usd + chats.totals.cost_usd;
  const body = state.spendTable ? table([[words(report.series.bucket), point => day(point.start)],
   ...Object.keys(SPEND).map((name, index) => [SPEND[name], point => money(parts(point)[index][1]), true]),
   ['Total', point => money(parts(point).reduce((sum, [, value]) => sum + value, 0)), true]],
   points.filter(point => parts(point).some(([, value]) => value > 0)).reverse(), 'All spend over time') :
   columns(points, parts, money, spendLines(report), tip, 'All spend over time');
  return card('All spend for each ' + report.series.bucket,
   'Relay jobs and your other chats at API prices. With a subscription, this is not the amount that you pay.',
   button(state.spendTable ? 'Show chart' : 'Show table', () => draw({spendTable:!state.spendTable})),
   el('div', 'u-tiles', tile('Today', money(allToday(report)), 'Relay jobs ' + money(report.today.cost_usd) + ', other chats ' +
     money(chats.today.cost_usd)), tile(report.days === null ? 'All days' : report.days + ' days', money(all), 'Relay jobs ' +
     money(report.totals.cost_usd) + ', other chats ' + money(chats.totals.cost_usd))),
   state.spendTable ? null : legend(sums.filter(([, value]) => value > 0).map(([name, value]) => [name, SPEND[name], money(value)])), body,
   el('p', 'u-note', chatNote(chats)));
 }
 function tiles(report) {
  const now = report.totals, before = report.previous, all = now.input_tokens + now.output_tokens;
  const change = (value, old) => before ? delta(value, old, report.days) : null;
  return el('div', 'u-tiles',
   tile('Relay spend', money(now.cost_usd), change(now.cost_usd, before?.cost_usd),
    now.unknown_cost_attempts ? 'Without ' + plural(now.unknown_cost_attempts, 'attempt') + ' of unknown cost' : null),
   tile('Relay spend today', money(report.today.cost_usd), plural(report.today.jobs, 'job')),
   tile('Tokens', tokens(all), change(all, before && before.input_tokens + before.output_tokens)),
   tile('Cached input', percent(now.cache_share), now.cache_savings_usd > 0 ? 'Saved about ' + money(now.cache_savings_usd) : null),
   tile('Jobs', whole.format(now.jobs), change(now.jobs, before?.jobs), now.active ? plural(now.active, 'job') + ' active' : null),
   tile('First check passed', now.checked ? percent(now.first_pass / now.checked) : '—',
    whole.format(now.first_pass) + ' of ' + plural(now.checked, 'checked job')),
   tile('Cost of a job', money(now.median_cost_usd), 'Median. 90% cost less than ' + money(now.p90_cost_usd)),
   tile('Worker time', duration(now.seconds), 'Median job ' + duration(now.median_seconds)));
 }
 function adviceList(report, handlers, limit = Infinity) {
  return el('ul', 'u-advice', ...report.insights.slice(0, limit).map(advice => {
   const [icon, name] = LEVELS[advice.level];
   const item = el('li', '', el('span', 'u-level', el('b', '', icon), name), el('div', '',
    el('strong', '', advice.title), el('p', '', advice.detail), el('p', 'u-do', advice.action)));
   item.dataset.level = advice.level;
   if (advice.job_ids.length && handlers.openJobs) item.append(button('Show ' + plural(advice.job_ids.length, 'job'),
    () => handlers.openJobs(advice.job_ids, advice.title)));
   return item;
  }));
 }

 function quotaState(window) {
  if (window.outdated) return ['old', 'This window reset after the last check.'];
  if (window.runs_out_at) return [window.used_percent >= 90 ? 'bad' : 'warn',
   'Fast: at this rate it is used up on ' + moment(window.runs_out_at) + '.'];
  if (window.used_percent >= 90) return ['bad', 'Almost used up.'];
  return ['good', window.elapsed_percent === null ? 'Available.' : 'On pace: ' + whole.format(window.elapsed_percent) +
   '% of the time is gone.'];
 }
 function trend(history, name) {
  // The history has the part that is left. The page shows the part that is used.
  const values = history.filter(point => point.windows[name] !== undefined)
   .map(point => [new Date(point.at).valueOf(), 100 - point.windows[name]]);
  if (values.length < 2) return null;
  const space = 'http://www.w3.org/2000/svg', chart = document.createElementNS(space, 'svg');
  chart.setAttribute('viewBox', '0 0 100 24');
  chart.setAttribute('preserveAspectRatio', 'none');
  chart.setAttribute('class', 'u-trend');
  chart.setAttribute('role', 'img');
  chart.setAttribute('aria-label', 'Quota used in the last ' + values.length + ' checks');
  const start = values[0][0], span = values.at(-1)[0] - start || 1;
  const line = document.createElementNS(space, 'polyline');
  line.setAttribute('points', values.map(([at, value]) => (100 * (at - start) / span).toFixed(2) + ',' + (23 - .22 * value).toFixed(2)).join(' '));
  chart.append(line);
  return chart;
 }
 // A check can take 35 seconds, so wait before a missing reading counts as a failed one.
 function missedCheck(checks, entry, now) {
  const checked = checks?.checked_at ? new Date(checks.checked_at) : null;
  return checked !== null && new Date(entry.at) < checked && now - checked > 60000;
 }
 // Without a handler or a valid setting there is nothing to change, so the page shows no selector.
 function intervalSelect(checks, handlers) {
  if (!handlers.setQuotaInterval || typeof checks?.minutes !== 'number') return null;
  const select = el('select'), choices = [...new Set([...CHECK_MINUTES, checks.minutes])].filter(Boolean).sort((left, right) => left - right);
  select.append(new Option('Off, manual only', '0'), ...choices.map(minutes => new Option('Every ' + plural(minutes, 'minute'), String(minutes))));
  select.value = String(checks.minutes);
  select.addEventListener('change', () => handlers.setQuotaInterval(Number(select.value)));
  return el('label', '', el('span', '', 'Check automatically'), select);
 }
 function quotaList(report, now) {
  return el('div', 'u-quota', ...report.quota.flatMap(entry => entry.windows.map(window => {
   const [state, message] = quotaState(window);
   const fill = el('i'), meter = el('div', 'u-meter', fill);
   fill.style.width = (window.outdated ? 0 : window.used_percent) + '%';
   meter.setAttribute('role', 'meter');
   meter.setAttribute('aria-valuemin', '0');
   meter.setAttribute('aria-valuemax', '100');
   meter.setAttribute('aria-valuenow', String(window.used_percent));
   meter.setAttribute('aria-label', words(entry.provider) + ' ' + window.name + ', quota used');
   if (!window.outdated && window.elapsed_percent !== null) {
    const mark = el('b');
    mark.style.left = window.elapsed_percent + '%';
    mark.title = 'The part of the time that is gone';
    meter.append(mark);
   }
   const item = el('div', 'u-window', el('div', 'u-window-head', el('strong', '', words(entry.provider) + ' · ' + window.name),
     el('span', '', window.outdated ? 'No reading' : whole.format(window.used_percent) + '% used')), meter,
    el('p', 'u-note', message + (window.resets_at && !window.outdated ? ' Resets ' + until(window.resets_at, now) + '.' : '') +
     ' Checked ' + ago(entry.at, now) + '.' + (missedCheck(report.quota_checks, entry, now) ? ' The last check got no reading.' : '')),
    trend(entry.history, window.name));
   item.dataset.state = state;
   return item;
  })));
 }
 function quotaCard(report, state, handlers) {
  const check = button(state.checking ? 'Checking…' : 'Check quota now', handlers.checkQuota);
  check.disabled = state.checking;
  const problems = Object.entries(state.problems || {}).map(([provider, problem]) =>
   el('p', 'u-note', words(provider) + ': ' + problem));
  return card('Provider quota', 'The part of each quota window that is used. A check costs no tokens.',
   el('div', 'u-filters', intervalSelect(report.quota_checks, handlers), check), report.quota.length ? quotaList(report, new Date()) : el('p', 'u-empty', 'No quota reading yet. Select Check quota now.'),
   ...problems);
 }

 function trendCard(report, state, draw, tip) {
  const measure = state.measure, format = measure === 'cost' ? money : tokens;
  const used = PROVIDERS.filter(provider => report.series.points.some(point => point.providers[provider]));
  const controls = el('div', 'u-controls', segmented('Measure', Object.entries(MEASURES), measure, value => draw({measure:value})),
   button(state.seriesTable ? 'Show chart' : 'Show table', () => draw({seriesTable:!state.seriesTable})));
  const body = state.seriesTable ? table([[words(report.series.bucket), point => day(point.start)],
   ['Jobs', point => whole.format(point.jobs), true], ['Cost', point => money(point.cost_usd), true],
   ...TOKENS.map(([key, title]) => [title, point => tokens(point[key]), true])],
   report.series.points.filter(point => point.jobs).reverse(), 'Use over time') :
   columns(report.series.points, providerParts(measure), format, pointLines(report, measure), tip, MEASURES[measure] + ' over time');
  return card('Relay ' + MEASURES[measure].toLowerCase() + ' for each ' + report.series.bucket, report.scope || null, controls,
   state.seriesTable ? null : legend(used.map(provider => {
    const sum = report.groups.provider.find(row => row.key === provider);
    return [provider, words(provider), measure === 'cost' ? totalCell(sum) : tokens(sum.input_tokens + sum.output_tokens)];
   })), body);
 }
 function mixCard(report, tip) {
  const totals = report.totals, all = TOKENS.reduce((sum, [key]) => sum + totals[key], 0);
  const bar = el('div', 'u-mix');
  for (const [key, title, series] of TOKENS) {
   if (!totals[key]) continue;
   const part = el('i', 'u-part');
   part.dataset.series = series;
   part.style.flexGrow = totals[key];
   tip(part, () => [title, tokens(totals[key]) + ' tokens', percent(totals[key] / all) + ' of all tokens']);
   bar.append(part);
  }
  return card('Token mix', 'Cached input costs much less than new input.', null, bar,
   legend(TOKENS.map(([key, title, series]) => [series, title, tokens(totals[key]) + ' · ' + percent(all ? totals[key] / all : null)])),
   totals.thinking_tokens ? el('p', 'u-note', 'The output includes ' + tokens(totals.thinking_tokens) + ' reasoning tokens that providers reported.') : null);
 }
 function groupColumns(field, rows, handlers) {
  const most = Math.max(0, ...rows.map(row => row.cost_usd));
  return [
   [GROUPS[field], row => {
    const name = keyName(field, row.key);
    const canFilter = handlers.query && field in handlers.filters;
    const result = canFilter ? button(name, () => handlers.query({[field]:row.key}), 'u-link') : el('span', '', name);
    result.title = canFilter ? 'Show only ' + row.key : row.key;
    return el('span', 'u-name', row.provider || field === 'provider' ? swatch(row.provider || row.key) : null, result);
   }],
   ['Cost', row => {
    const bar = el('i');
    bar.style.width = (most ? 100 * row.cost_usd / most : 0) + '%';
    bar.dataset.series = row.provider || (field === 'provider' ? row.key : 'plain');
    return el('div', 'u-cost', el('div', 'u-cost-bar', bar), totalCell(row));
   }],
   ['Jobs', row => whole.format(row.jobs), true],
   ['Median cost', row => money(row.median_cost_usd), true],
   ['Tokens', row => tokens(row.input_tokens + row.output_tokens), true],
   ['Cached', row => percent(row.cache_share), true],
   ['First check passed', row => row.checked ? percent(row.first_pass / row.checked) + ' of ' + row.checked : '—', true],
   ['Approved', row => row.decided ? percent(row.approved / row.decided) + ' of ' + row.decided : '—', true],
   ['Median time', row => duration(row.median_seconds), true],
  ];
 }
 function groupCard(report, state, draw, handlers) {
  const rows = report.groups[state.group];
  const unknown = rows.some(row => row.unknown_cost_attempts);
  return card('Where the money goes', unknown ? '“≥” means that the real cost is at least this amount. Some attempts have no known cost.' : null, el('div', 'u-controls',
   segmented('Group by', Object.entries(GROUPS), state.group, value => draw({group:value})),
   handlers.saveCsv ? button('Export CSV', () => handlers.saveCsv(csv(state.group, rows), 'relay-usage-' + state.group + '.csv')) : null),
   table(groupColumns(state.group, rows, handlers), rows, 'Use by ' + GROUPS[state.group].toLowerCase()));
 }
 function csv(field, rows) {
  const keys = ['jobs', 'attempts', 'cost_usd', 'reported_cost_usd', 'estimated_cost_usd', 'unknown_cost_attempts', 'input_tokens',
   'cache_read_tokens', 'output_tokens', 'seconds', 'checked', 'first_pass', 'decided', 'approved', 'stopped', 'stopped_cost_usd'];
  // A spreadsheet runs text that starts with one of these characters as a formula.
  const cell = value => '"' + String(value ?? '').replace(/^[=+\-@\t\r]/, "'$&").replaceAll('"', '""') + '"';
  return [[field, ...keys].join(','), ...rows.map(row => [cell(row.key), ...keys.map(key => row[key])].join(','))].join('\r\n') + '\r\n';
 }
 function shade(cell, value, most) {
  // The limit keeps the text on the darkest cell readable in both themes.
  if (value > 0) cell.style.setProperty('--u-shade', 6 + 54 * value / most + '%');
 }
 function matrixCard(report, tip) {
  const most = Math.max(0, ...report.matrix.map(cell => cell.cost_usd));
  const models = report.groups.model.map(row => row.key), tasks = report.groups.task.map(row => row.key);
  const cells = new Map(report.matrix.map(cell => [cell.task + '\0' + cell.model, cell]));
  const grid = el('table', 'u-table u-matrix');
  grid.setAttribute('aria-label', 'Cost by task and model');
  const head = grid.createTHead().insertRow();
  head.append(el('th', '', 'Task'), ...models.map(model => el('th', 'u-number', model)));
  const body = grid.createTBody();
  for (const task of tasks) {
   const row = body.insertRow();
   const name = el('th', '', words(task));
   name.scope = 'row';
   row.append(name);
   for (const model of models) {
    const cell = row.insertCell(), found = cells.get(task + '\0' + model);
    cell.className = 'u-number';
    if (!found) continue;
    cell.textContent = total(found);
    shade(cell, found.cost_usd, most);
    tip(cell, () => [words(task), model, plural(found.jobs, 'job') + ' · ' + total(found),
     ...(found.unknown_cost_attempts ? [unknownCost(found)] : [])]);
   }
  }
  return card('Which model does which task', 'A stronger color means a higher cost.', null, el('div', 'u-scroll', grid));
 }
 function hoursCard(report, tip) {
  const counts = new Map(report.hours.map(cell => [cell.weekday * 24 + cell.hour, cell.jobs]));
  const most = Math.max(0, ...counts.values()), grid = el('div', 'u-hours');
  grid.append(el('span'), ...Array.from({length:24}, (_, hour) => el('span', 'u-hour', hour % 6 ? '' : String(hour).padStart(2, '0'))));
  WEEKDAYS.forEach((name, weekday) => {
   grid.append(el('span', 'u-weekday', name));
   for (let hour = 0; hour < 24; hour += 1) {
    const jobs = counts.get(weekday * 24 + hour) || 0, cell = el('i', 'u-hour-cell');
    shade(cell, jobs, most);
    tip(cell, () => [name + ' ' + String(hour).padStart(2, '0') + ':00', plural(jobs, 'job')]);
    grid.append(cell);
   }
  });
  grid.setAttribute('role', 'img');
  const busiest = [...report.hours].sort((left, right) => right.jobs - left.jobs)[0];
  const text = busiest ? 'Most jobs start on ' + WEEKDAYS[busiest.weekday] + ' at ' + String(busiest.hour).padStart(2, '0') + ':00.' : '';
  grid.setAttribute('aria-label', 'Jobs by weekday and hour. ' + text);
  return card('When jobs start', text, null, grid);
 }
 function outcomeCard(report) {
  const most = Math.max(0, ...report.outcomes.map(row => row.jobs));
  return card('How jobs end', 'The reason shows why a job stopped.', null, table([
   ['Result', row => el('span', '', statusName(row.status), row.reason && row.reason !== row.status ? el('span', 'u-sub', words(row.reason)) : null)],
   ['Jobs', row => {
    const bar = el('i');
    bar.dataset.series = 'plain';
    bar.style.width = (most ? 100 * row.jobs / most : 0) + '%';
    return el('div', 'u-cost', el('div', 'u-cost-bar', bar), el('span', '', whole.format(row.jobs)));
   }],
   ['Cost', totalCell, true], ['Worker time', row => duration(row.seconds), true]], report.outcomes, 'Job results'));
 }
 function jobLink(row, handlers, name) {
  return handlers.openJob ? button(name, () => handlers.openJob(row.job_id), 'u-link') : el('span', '', name);
 }
 function jobsCard(report, handlers) {
  return card('Most expensive jobs', null, null, table([
   ['Job', row => el('span', '', jobLink(row, handlers, words(row.task)), el('span', 'u-sub', [row.step_id, row.job_id.slice(0, 8)].filter(Boolean).join(' · ')))],
   ['Model', row => row.model || '—'], ['Project', row => keyName('project', row.project)], ['Result', row => statusName(row.status)],
   ['Cost', row => money(row.cost_usd), true], ['Tokens', row => tokens(row.tokens), true], ['Time', row => duration(row.seconds), true]],
   report.top_jobs, 'Most expensive jobs'));
 }
 function workflowCard(report, handlers) {
  return card('Latest workflows', 'Worker time can be longer than the elapsed time, because steps run in parallel.', null, table([
   ['Workflow', row => el('span', '', jobLink(row, handlers, row.workflow_id.slice(0, 8)), el('span', 'u-sub', moment(row.started_at)))],
   ['Project', row => keyName('project', row.project)],
   ['Steps', row => whole.format(row.steps) + (row.stopped + row.skipped ? ' (' + (row.stopped + row.skipped) + ' stopped or skipped)' : ''), true],
   ['Cost', row => money(row.cost_usd), true], ['Elapsed', row => duration(row.elapsed_seconds), true],
   ['Worker time', row => duration(row.worker_seconds), true]], report.workflows, 'Latest workflows'));
 }
 function filterBar(report, handlers) {
  const current = report.filters, bar = el('div', 'u-filters',
   segmented('Time range', RANGES, report.days === null ? 'all' : String(report.days), days => handlers.query({days})));
  for (const [name, title] of Object.entries({provider:'Provider', task:'Task', project:'Project', host:'Host'})) {
   const select = el('select');
   select.append(new Option('All ' + title.toLowerCase() + 's', ''));
   const options = current[name] && !report.options[name].includes(current[name]) ? [current[name], ...report.options[name]] : report.options[name];
   for (const value of options) select.append(new Option(keyName(name, value), value));
   select.value = current[name] || '';
   select.addEventListener('change', () => handlers.query({[name]:select.value}));
   bar.append(el('label', '', el('span', '', title), select));
  }
  if (Object.keys(current).length) bar.append(button('Clear filters', () => handlers.query({provider:'', task:'', project:'', host:''})));
  return bar;
 }

 // The full report. Handlers: query, openJob, openJobs, checkQuota, setQuotaInterval and saveCsv.
 function full(root, options) {
  const handlers = {...options, filters:{provider:1, task:1, project:1, host:1}};
  let report, state = {measure:'cost', group:'model', seriesTable:false, spendTable:false, checking:false, problems:{}};
  function draw(change) {
   state = {...state, ...change};
   if (!report) return;
   const focused = root.contains(document.activeElement) ? document.activeElement.textContent : null;
   root.className = 'u';
   root.replaceChildren();
   const tip = tooltip(root);
   root.append(filterBar(report, handlers));
   const spend = spendCard(report, state, draw, tip);
   if (!report.totals.jobs) {
    if (report.chats?.totals.requests) root.append(spend);
    root.append(quotaCard(report, state, handlers), el('p', 'u-empty', 'No jobs match this time range and these filters.'));
    return;
   }
   if (spend) root.append(spend);
   root.append(tiles(report));
   if (report.insights.length) root.append(card('Advice', 'Fixed rules read your local records. No model runs.', null, adviceList(report, handlers)));
   root.append(trendCard(report, state, draw, tip),
    groupCard(report, state, draw, handlers), quotaCard(report, state, handlers), matrixCard(report, tip),
    el('div', 'u-pair', outcomeCard(report), el('div', 'u-stack', mixCard(report, tip), hoursCard(report, tip))),
    jobsCard(report, handlers));
   if (report.workflows.length) root.append(workflowCard(report, handlers));
   root.append(el('p', 'u-note', 'From ' + day(report.from) + ' to ' + day(report.to) + '. ' + money(report.totals.estimated_cost_usd) +
    ' of the spend is an estimate from list prices. The rest comes from the providers.' +
    (report.excluded_jobs ? ' ' + plural(report.excluded_jobs, 'job') + ' without measurements are not in this report.' : '')));
   // A choice draws the page again. Keep the keyboard on the same control.
   if (focused) [...root.querySelectorAll('button')].find(item => item.textContent === focused)?.focus();
  }
  return {update(next) { report = next; draw({}); }, set:draw};
 }

 // A short view for a narrow side bar.
 function brief(root, handlers) {
  return {update(report) {
   root.className = 'u u-brief';
   root.replaceChildren();
   const tip = tooltip(root), recent = {...report, series:{...report.series, points:report.series.points.slice(-14)}};
   const waiting = report.attention.total;
   const chats = report.chats, note = (jobs, other) => [plural(jobs.jobs, 'Relay job') + ' ' + money(jobs.cost_usd),
    chats ? 'Other chats ' + money(other.cost_usd) : null];
   root.append(el('div', 'u-tiles', tile('Today', money(allToday(report)), ...note(report.today, chats?.today)),
     tile(report.days + ' days', money(report.totals.cost_usd + (chats ? chats.totals.cost_usd : 0)), ...note(report.totals, chats?.totals))),
    columns(recent.series.points, chats ? spendParts(report) : providerParts('cost'), money, chats ? spendLines(report) : pointLines(recent, 'cost'),
     tip, 'Cost in the last 14 days', true),
    chats ? legend(Object.entries(SPEND)) : legend(PROVIDERS.filter(provider => report.groups.provider.some(row => row.key === provider)).map(provider =>
     [provider, words(provider)])), el('p', 'u-note', 'At API prices. With a subscription, this is not the amount that you pay.'));
   if (report.quota.length) root.append(el('h2', '', 'Quota'), quotaList({quota_checks:report.quota_checks, quota:report.quota.map(entry => ({...entry, history:[]}))}, new Date()));
   if (waiting) root.append(button(plural(waiting, 'job') + ' need' + (waiting === 1 ? 's' : '') + ' your decision', handlers.review, 'u-wide'));
   if (report.insights.length) root.append(el('h2', '', 'Advice'), adviceList(report, {}, 1));
   root.append(button('Open usage insights', handlers.open, 'u-wide u-primary'));
  }};
 }
 return {full, brief, csv, scale, money, duration};
})();
