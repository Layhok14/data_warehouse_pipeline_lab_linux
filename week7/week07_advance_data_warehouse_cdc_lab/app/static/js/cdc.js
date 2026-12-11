/*
 * CDC Control Room: pipeline health, captured events and the live demo.
 * Loaded after analytics.js; uses apiRequest, portalDialog, drawChart and column.
 */

const CDC_OPERATIONS = { c: ['Insert', 'bi-plus-lg', 'ok'], u: ['Update', 'bi-pencil', 'info'], d: ['Delete', 'bi-trash3', 'bad'],
    r: ['Snapshot', 'bi-camera', 'flat'], tombstone: ['Tombstone', 'bi-x', 'flat'] };
const CDC_STATES = { ok: ['Working', 'bi-check-circle-fill'], warning: ['Attention', 'bi-exclamation-triangle-fill'], error: ['Problem', 'bi-x-octagon-fill'] };
const CDC_STAGE_ICONS = { postgres: 'bi-database', debezium: 'bi-arrow-repeat', kafka: 'bi-diagram-3', consumer: 'bi-cpu', clickhouse: 'bi-bar-chart' };
const CDC_REFRESH_MS = 5000;

let cdcBusy = false;
let cdcTimelineKey = '';
let cdcEventsOffset = 0;
let cdcEventsRequest = 0;
let cdcSearchTimer;
let cdcDemoRows = [];
let cdcTraceRun = 0;

const cdcIsAdmin = () => ['ADMIN', 'SUPERADMIN'].includes(currentUser?.role);
const cdcVisible = () => $('cdc').classList.contains('active') && !document.hidden && Boolean(accessToken);
const tableName = name => ({ cdc_demo_events: 'Live demo', customers: 'Customers', loan_products: 'Loan products',
    loan_applications: 'Loan applications', loan_status_history: 'Status history' })[name] || name;
const clock = value => value ? new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—';
const milliseconds = value => value === null || value === undefined || value < 0 ? '—'
    : value < 1000 ? `${Math.round(value)} ms` : value < 60000 ? `${(value / 1000).toFixed(1)} s` : `${Math.round(value / 60000)} min`;
const bytes = value => value === null || value === undefined ? '—' : value < 1048576 ? `${Math.max(0, Math.round(value / 1024))} KB`
    : value < 1073741824 ? `${(value / 1048576).toFixed(1)} MB` : `${(value / 1073741824).toFixed(1)} GB`;
const ago = value => {
    if (!value) return 'Never';
    const seconds = Math.max(0, Math.round((Date.now() - new Date(value)) / 1000));
    return seconds < 60 ? `${seconds} s ago` : seconds < 3600 ? `${Math.floor(seconds / 60)} min ago`
        : seconds < 86400 ? `${Math.floor(seconds / 3600)} h ago` : `${Math.floor(seconds / 86400)} d ago`;
};
const operationBadge = code => {
    const [label, icon, tone] = CDC_OPERATIONS[code] || [code, 'bi-dot', 'flat'];
    return `<span class="cdc-op is-${tone}"><i class="bi ${icon}" aria-hidden="true"></i>${escapeHTML(label)}</span>`;
};

// =========================================================
// OVERVIEW
// =========================================================

async function loadCdc() {
    document.querySelectorAll('[data-cdc-admin]').forEach(node => { node.hidden = !cdcIsAdmin(); });
    await refreshCdc();
    if ($('cdc-events-tab').classList.contains('active')) loadCdcEvents();
    if ($('cdc-demo-tab').classList.contains('active')) loadCdcDemo();
}

async function refreshCdc() {
    if (cdcBusy) return;
    cdcBusy = true;
    try {
        const [status, activity] = await Promise.all([
            apiRequest('/api/cdc/status'), apiRequest('/api/cdc/activity?minutes=' + $('cdcWindow').value)]
            .map(call => call.catch(error => { if (error.status === 401) throw error; return { failed: error.message }; })));
        if (status.failed) renderCdcBanner('error', status.failed);
        else renderCdcStatus(status);
        if (!activity.failed) renderCdcActivity(activity, status);
        $('cdcChecked').textContent = `Checked ${clock(new Date())}`;
    } catch (_) { /* An expired session is handled by apiRequest. */ } finally {
        cdcBusy = false;
    }
}

function renderCdcBanner(state, text) {
    const banner = $('cdcBanner');
    const tone = { ok: 'success', warning: 'warning', error: 'danger' }[state];
    const html = `<i class="bi ${CDC_STATES[state][1]}" aria-hidden="true"></i><div>${escapeHTML(text)}</div>`;
    if (banner.dataset.text === state + text) return; // Announce changes only.
    banner.dataset.text = state + text;
    banner.className = `ui-note tone-${tone} cdc-banner`;
    banner.innerHTML = html;
}

function renderCdcStatus(status) {
    const problems = status.stages.filter(item => item.state !== 'ok');
    renderCdcBanner(status.state, problems.length
        ? problems.map(item => `${item.name}: ${item.detail}`).join('. ') + '.'
        : 'Pipeline is working. Changes in PostgreSQL are reaching the warehouse.');
    const value = item => item.value === null || item.value === undefined || item.value === '' ? '—'
        : item.key === 'postgres' ? bytes(item.value) : typeof item.value === 'number' ? wholeNumber(item.value) : escapeHTML(item.value);
    $('cdcStages').innerHTML = status.stages.map((item, index) => `
        <li class="cdc-stage is-${item.state}">
            <div class="cdc-stage-top"><i class="bi ${CDC_STAGE_ICONS[item.key]}" aria-hidden="true"></i>
                <span class="cdc-state"><i class="bi ${CDC_STATES[item.state][1]}" aria-hidden="true"></i>${CDC_STATES[item.state][0]}</span></div>
            <h3>${escapeHTML(item.name)}</h3><p>${escapeHTML(item.detail)}</p>
            <dl><dt>${escapeHTML(item.metric)}</dt><dd>${value(item)}</dd></dl>
            ${index < status.stages.length - 1 ? '<i class="bi bi-chevron-right cdc-arrow" aria-hidden="true"></i>' : ''}
        </li>`).join('');
    $('cdcRestart').hidden = currentUser?.role !== 'SUPERADMIN'
        || status.stages.find(item => item.key === 'debezium').state !== 'error';
}

function renderCdcActivity(activity, status) {
    const sum = key => activity.tables.reduce((total, item) => total + item[key], 0);
    const changes = sum('c') + sum('u') + sum('d');
    const waiting = status.stages?.find(item => item.key === 'consumer')?.value;
    $('cdcKpis').innerHTML = [
        ['Changes captured', wholeNumber(changes), `${wholeNumber(sum('c'))} inserts, ${wholeNumber(sum('u'))} updates, ${wholeNumber(sum('d'))} deletes`],
        ['Typical delay', activity.latency_ms ? milliseconds(activity.latency_ms.median) : '—', activity.latency_ms ? 'PostgreSQL to warehouse (median)' : 'No changes in this window'],
        ['Slowest 5%', activity.latency_ms ? `Over ${milliseconds(activity.latency_ms.p95)}` : '—', 'PostgreSQL to warehouse'],
        ['Events waiting', waiting === null || waiting === undefined ? '—' : wholeNumber(waiting), waiting ? 'Not yet in the warehouse' : 'Consumer is up to date'],
        ['Last event', ago(status.last_event_at), status.last_event_at ? new Date(status.last_event_at).toLocaleString() : 'None yet']
    ].map(([label, figure, note]) => `<div class="card ana-kpi"><span>${label}</span><strong>${figure}</strong><small>${escapeHTML(note)}</small></div>`).join('');

    $('cdcTables').innerHTML = activity.tables.map(item => `<tr>
        <td data-label="Table"><strong>${escapeHTML(tableName(item.table))}</strong></td>
        <td data-label="Inserts" class="num">${wholeNumber(item.c)}</td><td data-label="Updates" class="num">${wholeNumber(item.u)}</td>
        <td data-label="Deletes" class="num">${wholeNumber(item.d)}</td><td data-label="Snapshot" class="num">${wholeNumber(item.r)}</td>
        <td data-label="Waiting" class="num">${wholeNumber(status.lag_by_table?.[item.table] || 0)}</td>
        <td data-label="Last event" class="num">${ago(item.last_at)}</td></tr>`).join('');

    const key = JSON.stringify([activity.minutes, activity.timeline]);
    if (key !== cdcTimelineKey) { // Redraw only when the data changed.
        cdcTimelineKey = key;
        drawCdcTimeline(activity);
    }
}

let cdcActivity = null;

function drawCdcTimeline(activity = cdcActivity) {
    if (!activity || !window.Chart) return;
    cdcActivity = activity;
    const total = activity.timeline.reduce((n, item) => n + item.c + item.u + item.d + item.r, 0);
    $('cdcTimeline').parentElement.hidden = !total;
    $('cdcTimelineEmpty').hidden = Boolean(total);
    $('cdcTimelineTable').hidden = !total;
    $('cdcTimelineUnit').textContent = `Per ${activity.step_minutes === 1 ? 'minute' : activity.step_minutes < 60 ? activity.step_minutes + ' minutes' : activity.step_minutes / 60 + ' hours'}`;
    if (!total) return;
    const css = getComputedStyle(document.documentElement);
    const series = [['c', 'Inserts', 1], ['u', 'Updates', 2], ['d', 'Deletes', 3], ['r', 'Snapshot', 4]];
    const label = value => new Date(value).toLocaleString([], activity.minutes > 1440
        ? { month: 'short', day: 'numeric', hour: '2-digit' } : { hour: '2-digit', minute: '2-digit' });
    const labels = activity.timeline.map(item => label(item.at));
    drawChart('cdcTimeline', 'bar', labels, series.map(([key, name, slot]) => ({
        ...column(name, activity.timeline.map(item => item[key]), css.getPropertyValue(`--p-series-${slot}`).trim()),
        stack: 'events', borderColor: css.getPropertyValue('--p-surface').trim(), borderWidth: { top: 1 }, categoryPercentage: .85
    })), { stacked: true, tooltip: item => ` ${wholeNumber(item.parsed.y)} ${item.dataset.label.toLowerCase()}` });
    const open = $('cdcTimelineTable').querySelector('details')?.open;
    dataTable('cdcTimelineTable', ['Time', 'Inserts', 'Updates', 'Deletes', 'Snapshot'],
        activity.timeline.map((item, i) => [labels[i], item.c, item.u, item.d, item.r].map((v, j) => j ? wholeNumber(v) : v))
            .filter(row => row.slice(1).some(v => v !== '0')).reverse());
    if (open) $('cdcTimelineTable').querySelector('details').open = true;
}

async function restartCdcConnector() {
    const result = await portalDialog({
        icon: 'bi-arrow-clockwise', title: 'Restart connector', confirmText: 'Restart',
        body: dialogNote('primary', 'bi-info-circle', 'Restarts only the failed parts of the Debezium connector. No data is deleted.'),
        preConfirm: () => apiRequest('/api/cdc/connector/restart', { method: 'POST' })
    });
    if (!result.isConfirmed) return;
    Toast.fire({ icon: 'info', title: 'Restart requested' });
    setTimeout(refreshCdc, 3500);
}

// =========================================================
// EVENTS
// =========================================================

async function loadCdcEvents({ more = false } = {}) {
    const request = ++cdcEventsRequest;
    if (!more) cdcEventsOffset = 0;
    const params = new URLSearchParams({ table: cdcIsAdmin() ? $('cdcEventTable').value : '', operation: $('cdcEventOperation').value,
        search: $('cdcEventSearch').value.trim(), offset: cdcEventsOffset });
    try {
        const data = await apiRequest('/api/cdc/events?' + params);
        if (request !== cdcEventsRequest) return;
        const rows = data.events.map(item => `<tr>
            <td data-label="Landed" class="text-nowrap">${new Date(item.landed_at).toLocaleString()}</td>
            <td data-label="Change">${operationBadge(item.operation)}</td>
            <td data-label="Table">${escapeHTML(tableName(item.table))}</td>
            <td data-label="Record">${escapeHTML(item.key)}</td>
            <td data-label="Delay" class="num">${item.operation === 'r' || !item.committed_at ? '—' : milliseconds(new Date(item.landed_at) - new Date(item.committed_at))}</td>
            <td class="num"><button type="button" class="btn btn-sm btn-outline-primary" data-event="${escapeHTML(item.table)}/${item.partition}/${item.offset}"
                aria-label="View ${escapeHTML(tableName(item.table))} record ${escapeHTML(item.key)}">View</button></td></tr>`).join('');
        if (more) $('cdcEventRows').insertAdjacentHTML('beforeend', rows);
        else $('cdcEventRows').innerHTML = rows || `<tr><td colspan="6">${emptyState('bi-inbox', 'No events found', 'Change the search or filters.')}</td></tr>`;
        cdcEventsOffset += data.events.length;
        $('cdcEventsMore').hidden = !data.more;
    } catch (error) {
        if (request === cdcEventsRequest && error.status !== 401) {
            $('cdcEventRows').innerHTML = `<tr><td colspan="6">${dialogNote('danger', 'bi-exclamation-triangle', escapeHTML(error.message))}</td></tr>`;
        }
    }
}

const cdcValue = value => value === null || value === undefined ? '<em>empty</em>'
    : escapeHTML(typeof value === 'object' ? JSON.stringify(value) : value);

function cdcComparison(before, after) {
    const names = [...new Set([...Object.keys(before || {}), ...Object.keys(after || {})])];
    if (!names.length) return '<p class="adm-hint">This event carries no record. It tells Kafka that the key was deleted.</p>';
    return `<div class="table-responsive mb-3"><table class="table cdc-compare"><thead><tr><th>Field</th><th>Before</th><th>After</th></tr></thead><tbody>${
        names.map(name => {
            const changed = before && after && JSON.stringify(before[name]) !== JSON.stringify(after[name]);
            return `<tr class="${changed ? 'is-changed' : ''}"><td>${escapeHTML(name)}${changed ? ' <span class="badge text-bg-warning">Changed</span>' : ''}</td>
                <td>${before ? cdcValue(before[name]) : '—'}</td><td>${after ? cdcValue(after[name]) : '—'}</td></tr>`;
        }).join('')}</tbody></table></div>`;
}

async function viewCdcEvent(path) {
    let event;
    try {
        event = await apiRequest(`/api/cdc/events/${path.split('/').map(encodeURIComponent).join('/')}`);
    } catch (error) {
        if (error.status !== 401) errorAlert('Event not available', error.message);
        return;
    }
    const note = event.operation === 'u' && !event.before
        ? 'PostgreSQL sends only the new values for updates on this table.'
        : event.operation === 'r' ? 'Existing record copied when the connector took a snapshot.'
            : event.operation === 'd' && event.before ? 'PostgreSQL sends only the key of a deleted record; other fields are empty.' : '';
    portalDialog({
        icon: 'bi-lightning-charge', title: `${escapeHTML(tableName(event.table))} ${escapeHTML(event.key)}`,
        subtitle: operationBadge(event.operation), width: 720, showConfirm: false, cancelText: 'Close',
        body: `${cdcSteps(event)}${note ? dialogNote('neutral', 'bi-info-circle', note) : ''}
            ${cdcComparison(event.before, event.after)}
            ${dialogFacts([['Partition', event.partition], ['Offset', wholeNumber(event.offset)], ['Transaction', escapeHTML(event.source?.txId ?? '—')], ['WAL position', escapeHTML(event.source?.lsn ?? '—')]])}
            <details class="ana-table mb-3"><summary>Full Debezium message</summary><pre class="cdc-json">${escapeHTML(JSON.stringify(event.envelope, null, 2))}</pre></details>`
    });
}

/** Where a change is on its way from PostgreSQL to ClickHouse. */
function cdcSteps(event, waiting = false) {
    const between = (from, to) => from && to ? `+${milliseconds(Math.max(0, new Date(to) - new Date(from)))}` : '';
    const snapshot = event?.operation === 'r';
    const steps = [['PostgreSQL', event?.committed_at, ''],
        ['Kafka', event?.kafka_at, snapshot ? '' : between(event?.committed_at, event?.kafka_at)],
        ['ClickHouse', event?.landed_at, between(event?.kafka_at, event?.landed_at)]];
    return `<ol class="ui-stages cdc-steps" aria-label="Path of this change">${steps.map(([name, at, delta], index) => {
        const done = event ? Boolean(at) : waiting && index === 0;
        return `<li class="is-${done ? 'done' : waiting && index === 1 ? 'current' : 'off'}"><span>${done ? '<i class="bi bi-check-lg"></i>' : index + 1}</span>
            <div>${name}<small>${at ? `${clock(at)} ${delta}` : done ? 'Saved' : waiting ? 'Waiting…' : '—'}</small></div></li>`;
    }).join('')}</ol>`;
}

// =========================================================
// LIVE DEMO
// =========================================================

async function loadCdcDemo() {
    try {
        cdcDemoRows = await apiRequest('/api/cdc/demo');
        $('cdcDemoRows').innerHTML = cdcDemoRows.map(row => `<tr>
            <td data-label="ID">${Number(row.demo_id)}</td><td data-label="Name"><strong>${escapeHTML(row.name)}</strong></td>
            <td data-label="City">${escapeHTML(row.city)}</td><td data-label="Status"><span class="badge text-bg-light">${escapeHTML(readable(row.status))}</span></td>
            <td data-label="Updated">${new Date(row.updated_at).toLocaleString()}</td>
            <td class="num"><div class="loan-row-actions"><button type="button" class="btn btn-sm btn-outline-secondary" onclick="editCdcRow(${Number(row.demo_id)})">Update</button>
                <button type="button" class="btn btn-sm btn-outline-danger" onclick="deleteCdcRow(${Number(row.demo_id)})">Delete</button></div></td></tr>`).join('')
            || `<tr><td colspan="6">${emptyState('bi-inbox', 'No records yet', 'Select Insert record to start.')}</td></tr>`;
    } catch (error) {
        if (error.status !== 401) $('cdcDemoRows').innerHTML = `<tr><td colspan="6">${dialogNote('danger', 'bi-exclamation-triangle', escapeHTML(error.message))}</td></tr>`;
    }
}

async function editCdcRow(id = null) {
    const row = cdcDemoRows.find(item => item.demo_id === id);
    const result = await portalDialog({
        icon: row ? 'bi-pencil-square' : 'bi-plus-lg', title: row ? `Update record ${id}` : 'Insert record',
        subtitle: 'Demo data only', confirmText: row ? 'Update' : 'Insert', focus: '#demoName',
        body: `${dialogField({ id: 'demoName', label: 'Name', value: row?.name || '', attrs: 'maxlength="120"' })}
            ${dialogField({ id: 'demoCity', label: 'City', value: row?.city || 'Phnom Penh', attrs: 'maxlength="100"' })}
            ${dialogField({ id: 'demoStatus', label: 'Status', value: row?.status || 'NEW', options: ['NEW', 'IN_PROGRESS', 'COMPLETED'].map(code => [code, readable(code)]) })}`,
        preConfirm: () => {
            const body = JSON.stringify({ name: fieldValue('demoName', 1, 'Enter a name.'), city: fieldValue('demoCity', 1, 'Enter a city.'), status: $('demoStatus').value });
            return apiRequest('/api/cdc/demo' + (row ? `/${id}` : ''), { method: row ? 'PUT' : 'POST', body });
        }
    });
    if (result.isConfirmed) followCdcChange(result.value);
}

async function deleteCdcRow(id) {
    const row = cdcDemoRows.find(item => item.demo_id === id);
    const result = await portalDialog({
        icon: 'bi-trash3', tone: 'danger', title: `Delete record ${id}`, subtitle: escapeHTML(row?.name || ''), confirmText: 'Delete',
        body: dialogNote('neutral', 'bi-info-circle', 'Removes this demo record from PostgreSQL.'),
        preConfirm: () => apiRequest(`/api/cdc/demo/${id}`, { method: 'DELETE' })
    });
    if (result.isConfirmed) followCdcChange(result.value);
}

/** Polls until the change lands, so its journey can be watched. */
async function followCdcChange(change) {
    const run = ++cdcTraceRun;
    const host = $('cdcTrace');
    const label = `${CDC_OPERATIONS[change.operation][0]} of record ${change.demo_id}`;
    const draw = (event, note) => {
        host.innerHTML = `<div class="card info-card mb-3"><h3 class="section-title mb-3">${label}</h3>${cdcSteps(event, !event)}${note}</div>`;
    };
    draw(null, '');
    loadCdcDemo();
    for (let attempt = 0; attempt < 30; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (run !== cdcTraceRun || !accessToken) return;
        let event;
        try {
            event = await apiRequest(`/api/cdc/demo/${change.demo_id}/trace?` + new URLSearchParams({ since: change.at, operation: change.operation }));
        } catch (_) { continue; }
        if (event.landed_at) {
            draw(event, `<div class="ui-note tone-success mb-0"><i class="bi bi-check-circle-fill" aria-hidden="true"></i><div>Reached the warehouse in ${milliseconds(new Date(event.landed_at) - new Date(event.committed_at))}.</div>
                <button type="button" class="btn btn-sm btn-outline-secondary ms-auto" data-event="${event.table}/${event.partition}/${event.offset}">View event</button></div>`);
            refreshCdc();
            return;
        }
    }
    draw(null, dialogNote('warning', 'bi-exclamation-triangle', 'Saved in PostgreSQL but not in the warehouse after 30 seconds. Check the pipeline status above.'));
}

// =========================================================
// EVENTS AND REFRESH
// =========================================================

$('cdcWindow').addEventListener('change', refreshCdc);
$('cdcRestart').addEventListener('click', restartCdcConnector);
['cdcEventTable', 'cdcEventOperation'].forEach(id => $(id).addEventListener('change', () => loadCdcEvents()));
$('cdcEventSearch').addEventListener('input', () => {
    clearTimeout(cdcSearchTimer);
    cdcSearchTimer = setTimeout(loadCdcEvents, 300);
});
$('cdcEventsMore').addEventListener('click', () => loadCdcEvents({ more: true }));
$('cdc-events-tab').addEventListener('shown.bs.tab', () => loadCdcEvents());
$('cdc-demo-tab').addEventListener('shown.bs.tab', loadCdcDemo);
$('cdc').addEventListener('click', event => {
    const button = event.target.closest('[data-event]');
    if (button) viewCdcEvent(button.dataset.event);
});
setInterval(() => { if (cdcVisible() && $('cdcLive').checked && !Swal.isVisible()) refreshCdc(); }, CDC_REFRESH_MS);
new MutationObserver(() => drawCdcTimeline()).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
