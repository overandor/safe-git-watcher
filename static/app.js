const api = async (path) => {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
};

function el(id) { return document.getElementById(id); }

function fmtTime(iso) {
  if (!iso) return '--';
  const d = new Date(iso);
  return d.toLocaleTimeString() + ' ' + d.toLocaleDateString();
}

function shortHash(h, n=8) { return h ? h.slice(0, n) : '--'; }

let directories = [];

async function loadStatus() {
  const data = await api('/api/status');
  const dirs = data.watched_directories || [];
  directories = dirs;

  el('stat-height').textContent = data.ledger.block_height ?? 0;
  el('stat-dirs').textContent = dirs.length;
  el('stat-latest').textContent = shortHash(data.ledger.latest_hash, 8);
  el('footer-file').textContent = data.ledger.ledger_file || '';

  // Dirs table
  let dirsHtml = '<table><thead><tr><th>Path</th><th>Branch</th><th>Uncommitted</th><th>Remote</th></tr></thead><tbody>';
  for (const d of dirs) {
    const changes = d.uncommitted_changes > 0 ? `<span style="color:var(--danger)">${d.uncommitted_changes}</span>` : '0';
    dirsHtml += `<tr><td>${d.path}</td><td>${d.branch}</td><td>${changes}</td><td>${d.remote_url || '-'}</td></tr>`;
  }
  dirsHtml += '</tbody></table>';
  el('dirs-table').innerHTML = dirsHtml;

  // Update repo select
  const sel = el('repo-select');
  const current = sel.value;
  sel.innerHTML = '<option value="">Select directory...</option>';
  for (const d of dirs) {
    const opt = document.createElement('option');
    opt.value = d.path;
    opt.textContent = d.path;
    sel.appendChild(opt);
  }
  if (current) sel.value = current;
}

async function loadEvents() {
  const data = await api('/api/events');
  const ev = data.events || [];
  el('stat-events').textContent = ev.length;

  let html = '<table><thead><tr><th>Time</th><th>Type</th><th>Directory</th><th>Files</th><th>Details</th></tr></thead><tbody>';
  for (const e of ev.slice().reverse()) {
    const type = e.type || 'file';
    const badge = `<span class="badge ${type}">${type}</span>`;
    const files = Array.isArray(e.files) ? e.files.length : (e.files ? 1 : 0);
    const detail = e.commit_hash ? `commit ${shortHash(e.commit_hash, 12)}` : (e.message || '');
    html += `<tr><td>${fmtTime(e.timestamp)}</td><td>${badge}</td><td>${e.directory || '-'}</td><td>${files}</td><td>${detail}</td></tr>`;
  }
  html += '</tbody></table>';
  if (ev.length === 0) html = '<p style="opacity:0.7;font-size:0.8rem">No events recorded yet.</p>';
  el('events-table').innerHTML = html;
}

async function loadLedger() {
  const data = await api('/api/ledger');
  const blocks = data.blocks || [];
  let html = '<table><thead><tr><th>Index</th><th>Timestamp</th><th>Hash</th><th>Type</th><th>Data</th></tr></thead><tbody>';
  for (const b of blocks.slice().reverse()) {
    const d = b.data || {};
    const type = d.type || '-';
    const badge = `<span class="badge ${type}">${type}</span>`;
    const preview = d.files ? `${d.files.length} files` : (d.message || '-');
    html += `<tr><td>#${b.index}</td><td>${fmtTime(b.timestamp)}</td><td class="hash">${shortHash(b.hash, 12)}</td><td>${badge}</td><td>${preview}</td></tr>`;
  }
  html += '</tbody></table>';
  if (blocks.length === 0) html = '<p style="opacity:0.7;font-size:0.8rem">Ledger is empty.</p>';
  el('ledger-table').innerHTML = html;
}

async function loadCommits() {
  const sel = el('repo-select');
  const repo = sel.value;
  if (!repo) {
    el('commits-table').innerHTML = 'Select a directory above.';
    return;
  }
  const data = await api('/api/commits?dir=' + encodeURIComponent(repo));
  const commits = data.commits || [];
  let html = '<table><thead><tr><th>Hash</th><th>Time</th><th>Message</th></tr></thead><tbody>';
  for (const c of commits) {
    html += `<tr><td class="hash">${c.hash}</td><td>${fmtTime(c.timestamp)}</td><td>${c.message}</td></tr>`;
  }
  html += '</tbody></table>';
  if (commits.length === 0) html = '<p style="opacity:0.7;font-size:0.8rem">No commits found.</p>';
  el('commits-table').innerHTML = html;
}

async function loadLog() {
  const data = await api('/api/log?n=100');
  el('log-pre').textContent = (data.lines || []).join('\n');
}

function updateClock() {
  const now = new Date();
  el('clock').textContent = now.toLocaleTimeString();
}

async function refreshAll() {
  try { await loadStatus(); } catch (e) { console.error(e); }
  try { await loadEvents(); } catch (e) { console.error(e); }
  try { await loadLedger(); } catch (e) { console.error(e); }
  try { await loadLog(); } catch (e) { console.error(e); }
  try { await loadCommits(); } catch (e) { console.error(e); }
}

el('repo-select').addEventListener('change', loadCommits);

setInterval(updateClock, 1000);
updateClock();
refreshAll();
setInterval(refreshAll, 5000);
