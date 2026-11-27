const byId = (id) => document.getElementById(id);
const stageLinks = [...document.querySelectorAll('[data-stage]')];
let active;
let activeCapacity = null;
let selection = null;
let selectedRow = null;
const formatter = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 3});

function text(value) {
    if (value === null || value === undefined) return '—';
    if (typeof value === 'number') return formatter.format(value);
    if (typeof value === 'boolean') return value ? '是' : '否';
    if (Array.isArray(value)) return value.map(text).join('、');
    if (typeof value === 'object') return Object.entries(value).map(([key, item]) => `${key} ${text(item)}`).join(' · ');
    return String(value);
}

function named(tag, value, css) {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = text(value);
    if (css) element.className = css;
    return element;
}

function tableFor(records, keys, labels, select, caption) {
    const table = named('table');
    if (caption) table.createCaption().textContent = caption;
    const header = table.createTHead().insertRow();
    keys.forEach((key) => {
        const column = named('th', labels?.[key] ?? key);
        column.scope = 'col';
        header.append(column);
    });
    const rows = table.createTBody();
    records.forEach((record) => {
        const line = rows.insertRow();
        keys.forEach((key, index) => {
            const cell = line.insertCell();
            if (index === 0 && select) {
                const button = named('button', record[key], 'record-link');
                button.type = 'button';
                button.addEventListener('click', () => select(record));
                cell.append(button);
            } else {
                cell.textContent = text(record[key]);
            }
        });
    });
    return table;
}

function renderTable(target, records, labels, select) {
    target.replaceChildren();
    if (records.length === 0) {
        target.append(named('p', '当前条件下没有记录', 'empty'));
        return;
    }
    if (labels) {
        target.append(tableFor(records, Object.keys(labels), labels, select));
        return;
    }
    const groups = new Map();
    for (const record of records) {
        const fields = Object.keys(record);
        if (!fields.length) continue;
        const signature = JSON.stringify([...fields].sort());
        if (!groups.has(signature)) groups.set(signature, {fields, records: []});
        groups.get(signature).records.push(record);
    }
    for (const group of groups.values()) {
        const caption = groups.size > 1 ? `${group.records.length} 条证据` : null;
        target.append(tableFor(group.records, group.fields, null, select, caption));
    }
}

function renderMetrics(target, metrics) {
    const entries = Array.isArray(metrics) ? metrics.map((item) => [item.label, item.value]) : Object.entries(metrics);
    const items = entries.map(([label, value]) => {
        const item = named('div', undefined, 'kpi');
        item.append(named('dt', label), named('dd', value));
        return item;
    });
    target.replaceChildren(...items);
}

function renderRows() {
    const query = byId('row-filter').value.toLocaleLowerCase().trim();
    const visible = active.rows.filter((record) => Object.values(record).some((entry) => text(entry).toLocaleLowerCase().includes(query)) || !query);
    byId('row-count').textContent = `${visible.length} / ${active.rows.length} 条`;
    renderTable(byId('rows'), visible, active.columns, openRecord);
}

function openRecord(record) {
    selectedRow = record;
    selection = 'record';
    renderEvidence();
    byId('evidence-heading').focus({preventScroll:true});
    byId('evidence').scrollIntoView({block:'nearest'});
}

function renderEvidence() {
    const selected = typeof selection === 'number' ? active?.stages[selection] : null;
    stageLinks.forEach((link, index) => {
        link.setAttribute('aria-pressed', String(index === selection));
    });
    if (selection === 'record' && selectedRow) {
        byId('evidence-heading').textContent = '所选记录';
        byId('evidence-summary').textContent = '';
        const list = named('dl', undefined, 'record-details');
        Object.entries(selectedRow).forEach(([key, value]) => {
            list.append(named('dt', active.columns[key] ?? key), named('dd', value));
        });
        byId('stage-records').replaceChildren(list);
        return;
    }
    if (!selected) return;
    byId('evidence-heading').textContent = selected.title;
    byId('evidence-summary').textContent = selected.summary;
    renderTable(byId('stage-records'), selected.records || [], selected.columns);
    if (selected.errors?.length) {
        const issues = named('details');
        issues.append(named('summary', `隔离 ${selected.errors.length} 条记录`));
        const records = named('div');
        renderTable(records, selected.errors);
        issues.append(records);
        byId('stage-records').append(issues);
    }
}

function render(snapshot) {
    active = snapshot;
    selectedRow = null;
    if (typeof selection !== 'number') selection = snapshot.stages.length - 1;
    byId('run-id').textContent = snapshot.run_id;
    byId('export').disabled = false;
    byId('close-account').hidden = true;
    renderMetrics(byId('metrics'), snapshot.metrics);
    renderRows();
    renderEvidence();
    const chart = byId('chart');
    chart.replaceChildren();
    drawProjectChart(chart, snapshot.series.filter(({value}) => Number.isFinite(value)).slice(0, 14), snapshot.stages);
}

const CLOSE_COLUMNS = {'炉次': '炉次', '处置': '处置', '本班预留': '本班预留', '本班已用': '本班已用',
    '结转下班': '结转下班', '收班释放': '收班释放', '复验可用余量': '复验可用余量', '待验项目': '待验项目'};

function renderAccount(account) {
    const counts = account.counts || {};
    renderMetrics(byId('close-metrics'), [
        ['结转台架', account.carried_total],
        ['收班释放', account.released_total],
        ['本班已用', account.used_total],
        ['下班新炉可用', account.free_for_new],
        ['随炉结转炉次', counts['随炉结转'] ?? 0],
        ['裁决释放炉次', counts['裁决释放'] ?? 0],
    ]);
    byId('close-summary').textContent = `第 ${account.day} 班收班，第 ${account.next_day} 班额度 ${account.next_capacity}，结转占用 ${account.carried_total}`;
    renderTable(byId('close-rows'), account.heats, CLOSE_COLUMNS);
    byId('close-account').hidden = false;
    byId('close-account').scrollIntoView({block: 'nearest'});
    byId('close-heading').focus({preventScroll: true});
}

async function getResult(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) {
        const error = await response.json().catch(() => null);
        throw new Error(error?.message || `读取失败（${response.status}）`);
    }
    return response.json();
}

function announce(message, error = false) {
    byId('status').textContent = message;
    byId('status').classList.toggle('error', error);
}

stageLinks.forEach((link, index) => {
    link.addEventListener('click', () => {
        if (!active) return;
        selection = index;
        renderEvidence();
        byId('evidence').scrollIntoView({block:'nearest'});
        byId('evidence-heading').focus({preventScroll:true});
    });
});
byId('row-filter').addEventListener('input', () => { if (active) renderRows(); });
byId('scenario').addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = byId('submit');
    const capacity = byId('capacity').valueAsNumber;
    button.disabled = true;
    announce('正在计算');
    try {
        render(await getResult('/api/scenario', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({capacity})
        }));
        activeCapacity = capacity;
        announce('方案已更新');
    } catch (error) {
        announce(error.message, true);
    } finally {
        button.disabled = false;
    }
});
byId('close-shift').addEventListener('click', async () => {
    if (!active) return;
    const button = byId('close-shift');
    const following = byId('next-capacity').valueAsNumber;
    button.disabled = true;
    announce('正在收班结账');
    try {
        const account = await getResult('/api/shift_close', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({capacity: activeCapacity, next_capacity: Number.isFinite(following) ? following : null})
        });
        renderAccount(account);
        announce(`收班完成，开工账指纹 ${account.fingerprint.slice(0, 12)}`);
    } catch (error) {
        announce(error.message, true);
    } finally {
        button.disabled = false;
    }
});
byId('export').addEventListener('click', () => {
    if (!active) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(active, null, 2)], {type:'application/json'}));
    const link = named('a');
    link.href = url;
    link.download = `${document.body.dataset.project}-${active.run_id}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
});
byId('print')?.addEventListener('click', () => window.print());

(async () => {
    try {
        render(await getResult('/api/overview'));
        announce('样例已就绪');
        byId('submit').disabled = false;
        byId('close-shift').disabled = false;
    } catch (error) {
        announce(error.message, true);
    }
})();
