async function apiGet(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error(await r.text());
    return r.json();
}
async function apiPost(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
}
async function apiDelete(url) {
    const r = await fetch(url, { method: 'DELETE' });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
}
async function apiPatch(url, body) {
    const r = await fetch(url, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
}

let toastContainer;

function ensureToastContainer() {
    if (!toastContainer) {
        toastContainer = document.createElement('div');
        toastContainer.className = 'toast-container';
        document.body.appendChild(toastContainer);
    }
    return toastContainer;
}

function extractErrorMessage(raw) {
    if (!raw) return '未知错误';
    if (raw instanceof Error) return extractErrorMessage(raw.message || raw.toString());
    if (Array.isArray(raw)) {
        const joined = raw.map(item => extractErrorMessage(item)).join('\n');
        return joined.trim() || '未知错误';
    }
    if (typeof raw === 'object') {
        if (raw.error) return extractErrorMessage(raw.error);
        if (raw.message) return extractErrorMessage(raw.message);
        if (raw.errors) return extractErrorMessage(raw.errors);
        try {
            return JSON.stringify(raw);
        } catch {
            return '未知错误';
        }
    }
    const text = String(raw).trim();
    if (!text) return '未知错误';
    if ((text.startsWith('{') && text.endsWith('}')) || (text.startsWith('[') && text.endsWith(']'))) {
        try {
            return extractErrorMessage(JSON.parse(text));
        } catch {
            return text;
        }
    }
    return text;
}

function showMessage(message, options = {}) {
    const { type = 'info', duration = 3800 } = options;
    const container = ensureToastContainer();
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;

    const body = document.createElement('div');
    body.className = 'toast-body';
    body.textContent = extractErrorMessage(message);

    const closeBtn = document.createElement('button');
    closeBtn.className = 'toast-close';
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', '关闭提示');
    closeBtn.textContent = '×';

    let hidden = false;
    const hide = () => {
        if (hidden) return;
        hidden = true;
        toast.classList.remove('visible');
        toast.addEventListener('transitionend', () => toast.remove(), { once: true });
    };

    closeBtn.addEventListener('click', hide);

    toast.appendChild(body);
    toast.appendChild(closeBtn);
    container.appendChild(toast);

    requestAnimationFrame(() => toast.classList.add('visible'));

    if (duration && duration > 0 && duration !== Infinity) {
        let timer = setTimeout(hide, duration);
        toast.addEventListener('mouseenter', () => {
            if (timer) {
                clearTimeout(timer);
                timer = null;
            }
        });
        toast.addEventListener('mouseleave', () => {
            if (!hidden && !timer) {
                timer = setTimeout(hide, 1200);
            }
        });
    }

    return hide;
}

// ------- theme -------
function loadTheme() {
    const t = localStorage.getItem('theme'); // 'light' | 'dark' | null
    if (t) document.documentElement.setAttribute('data-theme', t);
    const chk = document.getElementById('themeToggle');
    if (chk) chk.checked = (document.documentElement.getAttribute('data-theme') === 'light') ? false :
        (document.documentElement.getAttribute('data-theme') === 'dark') ? true :
            (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
}
function bindThemeToggle() {
    const chk = document.getElementById('themeToggle');
    if (!chk) return;
    chk.addEventListener('change', () => {
        const nowDark = chk.checked;
        document.documentElement.setAttribute('data-theme', nowDark ? 'dark' : 'light');
        localStorage.setItem('theme', nowDark ? 'dark' : 'light');
    });
}

// ------- index.html -------
async function loadSettings() {
    const s = await apiGet('/api/settings');
    const remote = document.getElementById('remote');
    const remote_root = document.getElementById('remote_root');
    const rclone_user = document.getElementById('rclone_user');
    if (remote) remote.value = s.remote || 'gdrive';
    if (remote_root) remote_root.value = s.remote_root || 'backups';
    if (rclone_user) rclone_user.value = s.rclone_user || 'root';
}
async function saveSettings() {
    const remote = document.getElementById('remote').value.trim();
    const remote_root = document.getElementById('remote_root').value.trim();
    const rclone_user = document.getElementById('rclone_user').value.trim();
    await apiPost('/api/settings', { remote, remote_root, rclone_user });
    showMessage('已保存设置', { type: 'success' });
}
async function loadItems() {
    const list = await apiGet('/api/items');
    const tbody = document.querySelector('#itemsTbl tbody');
    if (!tbody) return;
    tbody.innerHTML = '';
    for (const it of list) {
        const tr = document.createElement('tr');
        tr.innerHTML = `
      <td><input type="checkbox" data-id="${it.id}"></td>
      <td>
        <label class="toggle">
          <input type="checkbox" data-enable="${it.id}" ${it.enabled ? 'checked' : ''}>
          <span class="knob"></span>
        </label>
      </td>
      <td>${it.name || '-'}</td>
      <td class="mono">${it.src_path}</td>
      <td class="mono">${it.additional_path}</td>
      <td>${it.ptype}</td>
      <td>${it.mode}</td>
      <td><button class="btn danger" data-del="${it.id}">删除</button></td>
    `;
        tbody.appendChild(tr);
    }
    tbody.onclick = async (e) => {
        const delId = e.target.getAttribute('data-del');
        const enId = e.target.closest('label')?.querySelector('input[data-enable]')?.getAttribute('data-enable')
            || (e.target.getAttribute && e.target.getAttribute('data-enable'));
        if (delId) {
            if (confirm('确认删除该项目？')) {
                await apiDelete(`/api/items/${delId}`);
                await loadItems();
            }
        } else if (e.target && e.target.matches('input[data-enable]')) {
            const id = e.target.getAttribute('data-enable');
            const enabled = e.target.checked;
            try {
                await apiPatch(`/api/items/${id}`, { enabled });
            } catch (err) {
                showMessage('修改启用状态失败：' + extractErrorMessage(err), { type: 'error', duration: 4800 });
                await loadItems();
            }
        }
    };
}
async function addItem() {
    const name = document.getElementById('name').value.trim();
    const src_path = document.getElementById('src_path').value.trim();
    const additional_path = document.getElementById('additional_path').value.trim();
    const mode = document.getElementById('mode').value;
    try {
        await apiPost('/api/items', { name, src_path, additional_path, mode });
        document.getElementById('name').value = '';
        document.getElementById('src_path').value = '';
        document.getElementById('additional_path').value = '';
        await loadItems();
    } catch (e) {
        showMessage('添加失败：' + extractErrorMessage(e), { type: 'error', duration: 4800 });
    }
}
async function loadRuns() {
    const runs = await apiGet('/api/runs');
    const tbody = document.querySelector('#runsTbl tbody');
    if (!tbody) return;
    tbody.innerHTML = '';
    for (const r of runs) {
        const statusClass = r.status === 'success' ? 'badge ok' :
            r.status === 'error' ? 'badge err' : 'badge mute';
        const tr = document.createElement('tr');
        tr.innerHTML = `
      <td>${r.id}</td>
      <td>${r.started_at || '-'}</td>
      <td>${r.ended_at || '-'}</td>
      <td><span class="${statusClass}">${r.status || '-'}</span></td>
      <td>${r.note || '-'}</td>
      <td><a class="btn secondary" href="./run.html" onclick="localStorage.setItem('lastRunId', '${r.id}')">详情</a></td>
    `;
        tbody.appendChild(tr);
    }
}
async function startRunSelected() {
    const ids = Array.from(document.querySelectorAll('#itemsTbl tbody input[type=checkbox][data-id]:checked'))
        .map(x => parseInt(x.getAttribute('data-id')));
    if (!ids.length) {
        showMessage('请至少选择一个项目', { type: 'warning' });
        return;
    }
    try {
        const res = await apiPost('/api/run', { ids });
        showMessage('已开始执行，Run ID = ' + res.run_id, { type: 'success' });
        localStorage.setItem('lastRunId', String(res.run_id));
        await loadRuns();
    } catch (e) {
        let msg;
        try {
            const j = JSON.parse(e.message);
            if (j.errors) {
                msg = '校验失败：\n' + extractErrorMessage(j.errors);
            } else {
                msg = '启动失败：' + extractErrorMessage(j);
            }
        } catch {
            msg = '启动失败：' + extractErrorMessage(e);
        }
        showMessage(msg, { type: 'error', duration: 6000 });
    }
}
async function startRunAllEnabled() {
    try {
        const res = await apiPost('/api/run/all_enabled', {});
        showMessage('已开始执行（所有启用项），Run ID = ' + res.run_id, { type: 'success' });
        localStorage.setItem('lastRunId', String(res.run_id));
        await loadRuns();
    } catch (e) {
        showMessage('启动失败：' + extractErrorMessage(e), { type: 'error', duration: 4800 });
    }
}
function bindIndex() {
    const saveBtn = document.getElementById('btnSaveSettings');
    if (!saveBtn) return;
    document.getElementById('refreshBtn').addEventListener('click', () => { loadItems(); loadRuns(); });
    document.getElementById('btnSaveSettings').addEventListener('click', saveSettings);
    document.getElementById('btnAdd').addEventListener('click', addItem);
    document.getElementById('btnRun').addEventListener('click', startRunSelected);
    document.getElementById('btnRunAll').addEventListener('click', startRunAllEnabled);

    loadSettings(); loadItems(); loadRuns();
}

// ------- run.html -------
let pollTimer = null;
let lastLen = 0;
async function loadRunDetail(id) {
    const data = await apiGet(`/api/run/${id}`);
    const run = data.run; const items = data.items;
    document.getElementById('runStatus').textContent = run.status || '-';
    document.getElementById('startedAt').textContent = run.started_at || '-';
    document.getElementById('endedAt').textContent = run.ended_at || '-';
    const tbody = document.querySelector('#runItemsTbl tbody'); tbody.innerHTML = '';
    for (const it of items) {
        const tr = document.createElement('tr');
        tr.innerHTML = `
      <td>${it.id}</td>
      <td class="mono">${it.src_path}</td>
      <td class="mono">${it.additional_path}</td>
      <td>${it.mode}</td>
      <td>${it.status}</td>
      <td><a class="btn secondary" href="/api/logs/${it.id}" target="_blank">打开</a></td>
    `;
        tbody.appendChild(tr);
    }
}
async function pollRun(id) {
    try {
        const st = await apiGet(`/api/run/${id}/status`);
        document.getElementById('runStatus').textContent = st.status || '-';
        document.getElementById('startedAt').textContent = st.started_at || '-';
        document.getElementById('endedAt').textContent = st.ended_at || '-';
        const mix = await fetch(`/api/run/${id}/log_mix?from=${lastLen}`); const text = await mix.text();
        if (text.length > 0) {
            const box = document.getElementById('logbox');
            box.textContent += text; lastLen += text.length; box.scrollTop = box.scrollHeight;
        }
        if (st.status === 'success' || st.status === 'error') stopFollow();
    } catch (e) { console.error(e); stopFollow(); }
}
function startFollow() {
    const id = document.getElementById('runId').value.trim();
    if (!id) {
        showMessage('请输入 Run ID', { type: 'warning' });
        return;
    }
    lastLen = 0; document.getElementById('logbox').textContent = '';
    stopFollow(); pollTimer = setInterval(() => pollRun(id), 1000);
}
function stopFollow() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }
function bindRun() {
    const btn = document.getElementById('btnLoad');
    if (!btn) return;
    const last = localStorage.getItem('lastRunId'); if (last) document.getElementById('runId').value = last;
    document.getElementById('btnLoad').addEventListener('click', () => {
        const id = document.getElementById('runId').value.trim();
        if (id) loadRunDetail(id);
    });
    document.getElementById('btnFollow').addEventListener('click', startFollow);
    document.getElementById('btnStop').addEventListener('click', stopFollow);
}

document.addEventListener('DOMContentLoaded', () => {
    loadTheme(); bindThemeToggle();
    bindIndex(); bindRun();
});
