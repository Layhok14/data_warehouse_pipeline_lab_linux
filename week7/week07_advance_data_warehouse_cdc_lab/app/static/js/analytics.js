/*
 * Portfolio analytics: filters, KPIs and charts.
 * Loaded after the page script; uses apiRequest, escapeHTML, money, Toast.
 * Ranked lists are HTML bars; time series and distributions use Chart.js.
 */

let analyticsData = null;
let analyticsRequestId = 0;
const analyticsCharts = {};

const compactMoney = value => {
    const amount = Number(value || 0);
    return amount < 10000 ? '$' + Math.round(amount).toLocaleString()
        : '$' + new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(amount);
};
const wholeNumber = value => Number(value || 0).toLocaleString();
const percent = value => value === null || value === undefined ? '—' : `${Math.round(value * 100)}%`;
const duration = hours => hours === null || hours === undefined ? '—'
    : hours < 1 ? `${Math.max(1, Math.round(hours * 60))} min` : hours < 48 ? `${hours.toFixed(1)} h` : `${(hours / 24).toFixed(1)} d`;
const plural = (count, noun) => `${wholeNumber(count)} ${noun}${Number(count) === 1 ? '' : 's'}`;

// Both themes validated for colour-vision deficiency and contrast.
function chartTheme() {
    const css = getComputedStyle(document.documentElement);
    const token = name => css.getPropertyValue(name).trim();
    return { one: token('--p-series-1'), two: token('--p-series-2'), text: token('--p-text'), muted: token('--p-muted'),
        line: token('--p-line'), surface: token('--p-surface') };
}

// =========================================================
// KPI TILES
// =========================================================

function changeNote(current, previous, days, { percentPoints = false } = {}) {
    if (!days || previous === null || previous === undefined || current === null || current === undefined) return '';
    if (percentPoints) {
        const points = Math.round((current - previous) * 100);
        return `${points > 0 ? '+' : ''}${points} pts vs previous ${days} days`;
    }
    if (!previous) return current ? `None in previous ${days} days` : '';
    const change = Math.round((current - previous) / previous * 100);
    return `${change > 0 ? '+' : ''}${change}% vs previous ${days} days`;
}

function renderKpis(data) {
    const before = data.previous || {};
    const tiles = [
        ['Applications', wholeNumber(data.total_applications), changeNote(data.total_applications, before.total_applications, data.days)],
        ['Requested', compactMoney(data.total_requested), changeNote(data.total_requested, before.total_requested, data.days)],
        ['Approved value', compactMoney(data.approved_amount), changeNote(data.approved_amount, before.approved_amount, data.days)],
        ['Approval rate', percent(data.approval_rate), changeNote(data.approval_rate, before.approval_rate, data.days, { percentPoints: true })
            || (data.approval_rate === null ? 'No decisions yet' : 'Of decided applications')],
        ['Average loan', data.average_amount === null ? '—' : compactMoney(data.average_amount), changeNote(data.average_amount, before.average_amount, data.days)],
        ['Average decision time', duration(data.decision_hours), data.decision_hours === null ? 'No decisions yet' : 'Submission to first decision']
    ];
    $('analyticsKpis').innerHTML = tiles.map(([label, value, note]) =>
        `<div class="card ana-kpi"><span>${label}</span><strong>${value}</strong><small>${note || '&nbsp;'}</small></div>`).join('');
}

// =========================================================
// HTML BARS
// =========================================================

function barRows(items, { value, text, note = () => '', tone = () => '', icon = () => '' }) {
    const top = Math.max(...items.map(value), 0);
    return `<ul class="ana-bars">${items.map(item => {
        const width = top ? value(item) / top * 100 : 0;
        return `<li title="${escapeHTML(`${item.label}: ${text(item)}${note(item) ? ', ' + note(item) : ''}`)}">
            <div class="ana-bar-head"><span>${icon(item) ? `<i class="bi ${icon(item)}" aria-hidden="true"></i>` : ''}${escapeHTML(item.label)}</span>
                <span><strong>${escapeHTML(text(item))}</strong>${note(item) ? ` <small>${escapeHTML(note(item))}</small>` : ''}</span></div>
            <div class="ana-bar-track"><div class="ana-bar-fill ${tone(item)}" style="width:${value(item) ? Math.max(width, 1) : 0}%"></div></div></li>`;
    }).join('')}</ul>`;
}

const chartEmpty = text => `<div class="ana-empty">${text}</div>`;

function renderBars(data) {
    const total = data.total_applications;
    const share = count => total ? `${Math.round(count / total * 100)}%` : '';

    $('anaPipeline').innerHTML = total ? barRows([
        { label: 'Submitted', count: total, amount: data.total_requested },
        { label: 'Approved', count: data.approved_total, amount: data.approved_amount },
        { label: 'Disbursed', count: data.disbursed, amount: data.disbursed_amount }
    ], { value: item => item.count, text: item => wholeNumber(item.count), note: item => `${share(item.count)} · ${compactMoney(item.amount)}` })
        : chartEmpty('No applications in this period.');

    $('anaStatus').innerHTML = total ? barRows([
        { label: 'Pending', count: data.pending, tone: 'is-warning', icon: 'bi-hourglass-split' },
        { label: 'Approved', count: data.approved, tone: 'is-good', icon: 'bi-check-circle' },
        { label: 'Disbursed', count: data.disbursed, tone: 'is-info', icon: 'bi-cash-coin' },
        { label: 'Rejected', count: data.rejected, tone: 'is-critical', icon: 'bi-x-circle' },
        { label: 'Cancelled', count: data.cancelled, tone: 'is-neutral', icon: 'bi-slash-circle' }
    ], { value: item => item.count, text: item => wholeNumber(item.count), note: item => share(item.count), tone: item => item.tone, icon: item => item.icon })
        : chartEmpty('No applications in this period.');

    $('anaProducts').innerHTML = data.products.length ? barRows(data.products, {
        value: item => item.amount, text: item => compactMoney(item.amount),
        note: item => `${plural(item.applications, 'application')}${item.approval_rate === null ? '' : ` · ${percent(item.approval_rate)} approved`}`
    }) : chartEmpty('No applications in this period.');

    $('anaCities').innerHTML = data.cities.length ? barRows(data.cities, {
        value: item => item.amount, text: item => compactMoney(item.amount), note: item => plural(item.applications, 'application'),
        tone: item => item.label.startsWith('Other (') ? 'is-neutral' : ''
    }) : chartEmpty('No applications in this period.');
}

// =========================================================
// CHART.JS
// =========================================================

// Values above columns, only when every label fits.
const columnLabels = {
    id: 'columnLabels',
    afterDatasetsDraw(chart, _args, options) {
        if (!options.enabled) return;
        const { ctx } = chart;
        ctx.save();
        ctx.font = "600 12px 'DM Sans', sans-serif";
        ctx.fillStyle = options.color;
        ctx.textAlign = 'center';
        chart.getDatasetMeta(0).data.forEach((bar, index) => {
            const value = chart.data.datasets[0].data[index];
            if (value) ctx.fillText(wholeNumber(value), bar.x, bar.y - 6);
        });
        ctx.restore();
    }
};

const crosshair = {
    id: 'crosshair',
    afterDraw(chart, _args, options) {
        const active = chart.tooltip?.getActiveElements?.();
        if (!options.enabled || !active?.length) return;
        const { ctx, chartArea } = chart;
        ctx.save();
        ctx.strokeStyle = options.color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(active[0].element.x, chartArea.top);
        ctx.lineTo(active[0].element.x, chartArea.bottom);
        ctx.stroke();
        ctx.restore();
    }
};

function drawChart(id, type, labels, datasets, { format = wholeNumber, tooltip, labelColumns = false, line = false, categories = false, stacked = false } = {}) {
    analyticsCharts[id]?.destroy();
    const theme = chartTheme();
    const tick = { color: theme.muted, font: { size: 12, family: "'DM Sans', sans-serif" } };
    analyticsCharts[id] = new Chart($(id), {
        type,
        data: { labels, datasets },
        plugins: [columnLabels, crosshair],
        options: {
            responsive: true, maintainAspectRatio: false, animation: false,
            interaction: { mode: 'index', intersect: false },
            layout: { padding: { top: labelColumns ? 18 : 6 } },
            plugins: {
                columnLabels: { enabled: labelColumns, color: theme.text },
                crosshair: { enabled: line, color: theme.muted },
                legend: { display: false }, // Two-series charts carry an HTML legend in the card.
                tooltip: { backgroundColor: theme.surface, titleColor: theme.muted, bodyColor: theme.text, borderColor: theme.line, borderWidth: 1,
                    padding: 10, titleFont: { family: "'DM Sans', sans-serif" }, bodyFont: { weight: '600', family: "'DM Sans', sans-serif" }, boxWidth: 10, boxHeight: 3, callbacks: { label: tooltip || (item => ` ${format(item.parsed.y)} ${item.dataset.label}`) } }
            },
            scales: {
                x: { stacked, grid: { display: false }, border: { color: theme.line }, ticks: { ...tick, ...(categories ? { font: { ...tick.font, size: 11 } } : {}), maxRotation: 0, autoSkip: !categories, autoSkipPadding: 14 } },
                y: { stacked, beginAtZero: true, suggestedMax: 4, border: { display: false }, grid: { color: theme.line },
                    ticks: { ...tick, precision: 0, maxTicksLimit: 5, callback: format } }
            }
        }
    });
}

const column = (label, data, color) => ({ label, data, backgroundColor: color, hoverBackgroundColor: color, borderRadius: { topLeft: 4, topRight: 4 },
    borderSkipped: 'bottom', maxBarThickness: 24, categoryPercentage: .72, barPercentage: .92 });

const periodLabel = (value, unit) => new Date(`${value}T00:00:00`).toLocaleDateString([], unit === 'month'
    ? { month: 'short', year: 'numeric' } : { month: 'short', day: 'numeric' });

function dataTable(target, header, rows) {
    $(target).innerHTML = `<details class="ana-table"><summary>View as table</summary><div class="table-responsive"><table class="table"><thead><tr>${
        header.map((name, i) => `<th${i ? ' class="num"' : ''}>${name}</th>`).join('')}</tr></thead><tbody>${
        rows.map(row => `<tr>${row.map((cell, i) => `<td${i ? ' class="num"' : ''}>${escapeHTML(cell)}</td>`).join('')}</tr>`).join('')}</tbody></table></div></details>`;
}

function renderCharts(data) {
    if (!window.Chart) return;
    const theme = chartTheme();
    const unit = data.trend_unit;
    const labels = data.trend.map(item => periodLabel(item.period, unit));
    document.querySelectorAll('[data-trend-unit]').forEach(node => { node.textContent = `Per ${unit}`; });

    drawChart('anaTrend', 'line', labels, [{
        label: 'applications', data: data.trend.map(item => item.applications), borderColor: theme.one, backgroundColor: theme.one + '1a', fill: true,
        borderWidth: 2, borderJoinStyle: 'round', borderCapStyle: 'round', tension: 0, pointRadius: data.trend.length > 16 ? 0 : 4, pointHoverRadius: 5, pointHitRadius: 14,
        pointBackgroundColor: theme.one, pointBorderColor: theme.surface, pointBorderWidth: 2
    }], { line: true });
    drawChart('anaValue', 'bar', labels, [
        column('Requested', data.trend.map(item => item.amount), theme.one),
        column('Approved', data.trend.map(item => item.approved_amount), theme.two)
    ], { format: compactMoney, tooltip: item => ` ${money(item.parsed.y)} ${item.dataset.label.toLowerCase()}` });
    const header = [readableUnit(unit), 'Applications', 'Requested', 'Approved'];
    const rows = data.trend.map((item, i) => [labels[i], wholeNumber(item.applications), money(item.amount), money(item.approved_amount)]).reverse();
    dataTable('anaTrendTable', header.slice(0, 2), rows.map(row => row.slice(0, 2)));
    dataTable('anaValueTable', [header[0], header[2], header[3]], rows.map(row => [row[0], row[2], row[3]]));

    [['anaSizes', data.sizes, 'Loan size'], ['anaTenors', data.tenors, 'Tenor'], ['anaAges', data.pending_age, 'Waiting']].forEach(([id, items, name]) => {
        const any = items.some(item => item.applications);
        $(id).parentElement.hidden = !any;
        $(id + 'Empty').hidden = any;
        $(id + 'Table').hidden = !any;
        if (!any) return;
        drawChart(id, 'bar', items.map(item => item.label), [column('applications', items.map(item => item.applications), theme.one)], {
            labelColumns: items.length <= 8, categories: items.length <= 8,
            tooltip: item => ` ${plural(item.parsed.y, 'application')} · ${money(items[item.dataIndex].amount)}`
        });
        dataTable(id + 'Table', [name, 'Applications', 'Amount'], items.map(item => [item.label, wholeNumber(item.applications), money(item.amount)]));
    });
}

const readableUnit = unit => unit.charAt(0).toUpperCase() + unit.slice(1);

// =========================================================
// LOAD
// =========================================================

async function loadAnalytics() {
    const request = ++analyticsRequestId;
    const body = $('analyticsBody');
    body.classList.add('is-loading'); // Keeps the previous figures in place while loading.
    body.setAttribute('aria-busy', 'true');
    try {
        const params = new URLSearchParams({ days: $('anaPeriod').value, product: $('anaProduct').value });
        const data = await apiRequest('/api/analytics/summary?' + params);
        if (request !== analyticsRequestId) return;
        analyticsData = data;
        $('analyticsError').innerHTML = '';
        body.hidden = false;
        const select = $('anaProduct');
        const selected = select.value;
        select.innerHTML = '<option value="">All products</option>' + data.product_options.map(item =>
            `<option value="${escapeHTML(item.code)}">${escapeHTML(item.name)}</option>`).join('');
        select.value = selected;
        $('anaUpdated').textContent = data.updated_at ? `Reporting data updated ${new Date(data.updated_at).toLocaleString([], {
            year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}` : 'Reporting data has not been loaded yet';
        renderKpis(data);
        renderBars(data);
        renderCharts(data);
        // Canvas text needs the web font; redraw once it has arrived.
        document.fonts?.ready.then(() => Object.values(analyticsCharts).forEach(chart => chart.update('none')));
    } catch (error) {
        if (request !== analyticsRequestId || error.status === 401) return;
        body.hidden = !analyticsData;
        $('analyticsError').innerHTML = `<div class="ui-note tone-danger"><i class="bi bi-exclamation-triangle" aria-hidden="true"></i><div>${escapeHTML(error.message)}</div></div>`;
    } finally {
        if (request === analyticsRequestId) {
            body.classList.remove('is-loading');
            body.setAttribute('aria-busy', 'false');
        }
    }
}

function exportAnalytics() {
    if (!analyticsData) return Toast.fire({ icon: 'info', title: 'Nothing to export' });
    const data = analyticsData;
    const section = (name, items) => items.map(item => [name, item.label, item.applications, item.amount]);
    downloadCsv('portfolio-analytics', ['Section', 'Item', 'Applications', 'Amount (USD)'], [
        ['Filter', data.days ? `Last ${data.days} days` : 'All time', '', ''],
        ['Filter', $('anaProduct').selectedOptions[0].textContent, '', ''],
        ['Total', 'All applications', data.total_applications, data.total_requested],
        ['Total', 'Approved and disbursed', data.approved_total, data.approved_amount],
        ['Total', 'Pending', data.pending, data.pending_amount],
        ['Total', 'Disbursed', data.disbursed, data.disbursed_amount],
        ['Total', 'Rejected', data.rejected, ''], ['Total', 'Cancelled', data.cancelled, ''],
        ...data.trend.map(item => [`By ${data.trend_unit}`, item.period, item.applications, item.amount]),
        ...section('Product', data.products), ...section('City', data.cities), ...section('Loan size', data.sizes),
        ...section('Tenor', data.tenors), ...section('Pending age', data.pending_age)
    ]);
}

['anaPeriod', 'anaProduct'].forEach(id => $(id).addEventListener('change', loadAnalytics));
// Chart colours come from theme tokens, so redraw when the theme changes.
new MutationObserver(() => { if (analyticsData) renderCharts(analyticsData); })
    .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
