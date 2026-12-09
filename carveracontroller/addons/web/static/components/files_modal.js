/**
 * Remote SD Card & Conditional Jailed Workstation Local File Manager Modal.
 */

import { apiGet, apiPost, escHtml, showToast, uploadMultipart } from '/static/api.js';

function formatFileDate(epochSeconds) {
  const sec = Number(epochSeconds || 0);
  if (!Number.isFinite(sec) || sec <= 0) return '—';
  const d = new Date(sec * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatFileSize(entry) {
  if (entry.is_dir) return 'Folder';
  const b = Number(entry.size || 0);
  if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(2)} MB`;
  if (b >= 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${b} B`;
}

function sortFileEntries(entries, sortState) {
  const dirSign = sortState.desc ? -1 : 1;
  return [...entries].sort((a, b) => {
    // Keep folders grouped ahead of files regardless of sort column
    if (Boolean(a.is_dir) !== Boolean(b.is_dir)) {
      return a.is_dir ? -1 : 1;
    }
    let cmp = 0;
    if (sortState.key === 'date') {
      cmp = Number(a.date || 0) - Number(b.date || 0);
    } else if (sortState.key === 'size') {
      cmp = Number(a.size || 0) - Number(b.size || 0);
    }
    if (cmp === 0) {
      cmp = String(a.name || '').localeCompare(String(b.name || ''), undefined, {
        numeric: true,
        sensitivity: 'base',
      });
    }
    return cmp * dirSign;
  });
}

function nextSortState(sortState, key) {
  if (sortState.key === key) {
    return { key, desc: !sortState.desc };
  }
  return { key, desc: key === 'date' };
}

function sortArrow(sortState, key) {
  if (sortState.key !== key) return '';
  return sortState.desc ? ' ▼' : ' ▲';
}

export function openFilesModal(ctx) {
  const modalRoot = document.getElementById('modal-root');
  if (!modalRoot) return;

  const localEnabled = Boolean(ctx.state?.web?.local_files_enabled);
  let activeTab = 'remote';
  let remoteDir = '/sd/gcodes';
  let selectedRemote = null;
  let remoteEntries = [];
  let remoteSort = { key: 'name', desc: false };

  let localRelDir = '';
  let localRootName = 'Workstation';
  let selectedLocal = null;
  let localEntries = [];
  let localSort = { key: 'name', desc: false };

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-dialog wide" role="dialog" aria-modal="true">
      <div class="modal-header">
        <span class="modal-title">File Manager</span>
        <div style="display:flex; gap:6px; align-items:center;">
          <button type="button" class="step-chip primary" id="fm-tab-remote">Machine SD</button>
          ${localEnabled ? '<button type="button" class="step-chip" id="fm-tab-local">Workstation Files</button>' : ''}
          <button type="button" id="fm-close">Close</button>
        </div>
      </div>

      <div class="modal-body" id="fm-remote-pane">
        <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
          <button type="button" id="fm-up">Up</button>
          <button type="button" id="fm-refresh">Refresh</button>
          <span id="fm-remote-path" class="badge">/sd/gcodes</span>
          <div style="flex:1"></div>
          <button type="button" id="fm-mkdir" data-requires-control="true">New Folder</button>
          <input type="file" id="fm-file-input" class="hidden" accept=".cnc,.nc,.gcode,.gc,.ngc,.tap,.lz" />
          <button type="button" id="fm-upload" data-requires-control="true">Upload to SD</button>
          <button type="button" class="primary" id="fm-upload-sel" data-requires-control="true">Upload &amp; Select</button>
        </div>
        <div id="fm-upload-prog" class="hidden" style="display:flex; align-items:center; gap:8px;">
          <span style="font-size:12px;">Uploading...</span>
          <div class="progress-track" style="flex:1"><div class="progress-fill" id="fm-upload-fill"></div></div>
        </div>
        <div class="file-table-shell">
          <div class="file-table-header" id="fm-remote-hdr"></div>
          <div class="row-list file-table-body" id="fm-remote-list"></div>
        </div>
      </div>

      ${
        localEnabled
          ? `<div class="modal-body hidden" id="fm-local-pane">
               <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
                 <button type="button" id="fm-local-up">Up</button>
                 <button type="button" id="fm-local-refresh">Refresh</button>
                 <span id="fm-local-path" class="badge">Workstation</span>
               </div>
               <div class="file-table-shell">
                 <div class="file-table-header" id="fm-local-hdr"></div>
                 <div class="row-list file-table-body" id="fm-local-list"></div>
               </div>
             </div>`
          : ''
      }

      <div class="modal-footer" id="fm-footer-remote">
        <span id="fm-sel-label" style="margin-right:auto; font-size:12px; color:var(--theme-text-muted)">No item selected</span>
        <button type="button" id="fm-download" disabled>Download</button>
        <button type="button" id="fm-rename" disabled data-requires-control="true">Rename</button>
        <button type="button" class="danger" id="fm-delete" disabled data-requires-control="true">Delete</button>
        <button type="button" class="primary" id="fm-select" disabled data-requires-control="true">Select Job</button>
      </div>

      ${
        localEnabled
          ? `<div class="modal-footer hidden" id="fm-footer-local">
               <span id="fm-local-sel-label" style="margin-right:auto; font-size:12px; color:var(--theme-text-muted)">No local file selected</span>
               <button type="button" id="fm-local-preview" disabled data-requires-control="true">Preview 3D</button>
               <button type="button" id="fm-local-upload" disabled data-requires-control="true">Upload to Current SD Dir</button>
               <button type="button" class="primary" id="fm-local-upload-sel" disabled data-requires-control="true">Upload &amp; Select</button>
             </div>`
          : ''
      }
    </div>
  `;

  modalRoot.appendChild(backdrop);
  const close = () => backdrop.remove();
  backdrop.querySelector('#fm-close').onclick = close;

  const setTab = (tab) => {
    activeTab = tab;
    backdrop.querySelector('#fm-remote-pane').classList.toggle('hidden', tab !== 'remote');
    backdrop.querySelector('#fm-footer-remote').classList.toggle('hidden', tab !== 'remote');
    backdrop.querySelector('#fm-tab-remote').classList.toggle('primary', tab === 'remote');
    if (localEnabled) {
      backdrop.querySelector('#fm-local-pane').classList.toggle('hidden', tab !== 'local');
      backdrop.querySelector('#fm-footer-local').classList.toggle('hidden', tab !== 'local');
      backdrop.querySelector('#fm-tab-local').classList.toggle('primary', tab === 'local');
    }
    if (tab === 'local') loadLocal(localRelDir);
    else loadRemote(remoteDir);
  };

  backdrop.querySelector('#fm-tab-remote').onclick = () => setTab('remote');
  if (localEnabled) {
    backdrop.querySelector('#fm-tab-local').onclick = () => setTab('local');
  }

  function renderSortHeader(headerEl, sortState, onSort) {
    if (!headerEl) return;
    const cols = [
      { key: 'name', label: 'Name', cls: 'file-col-name' },
      { key: 'date', label: 'Date Modified', cls: 'file-col-date' },
      { key: 'size', label: 'Size', cls: 'file-col-size' },
    ];
    headerEl.innerHTML = '';
    for (const c of cols) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `file-col-btn ${c.cls}${sortState.key === c.key ? ' active' : ''}`;
      btn.textContent = `${c.label}${sortArrow(sortState, c.key)}`;
      btn.onclick = () => onSort(c.key);
      headerEl.appendChild(btn);
    }
  }

  function renderRemote() {
    backdrop.querySelector('#fm-remote-path').textContent = remoteDir;
    renderSortHeader(backdrop.querySelector('#fm-remote-hdr'), remoteSort, (key) => {
      remoteSort = nextSortState(remoteSort, key);
      renderRemote();
    });
    const list = backdrop.querySelector('#fm-remote-list');
    list.innerHTML = '';
    if (!remoteEntries.length) {
      list.innerHTML = '<div style="padding:12px; color:var(--theme-text-muted)">Directory is empty (or machine not connected).</div>';
    }
    for (const entry of sortFileEntries(remoteEntries, remoteSort)) {
      const row = document.createElement('div');
      const isSel = selectedRemote && selectedRemote.path === entry.path;
      row.className = `file-row file-row-grid${isSel ? ' selected' : ''}`;
      row.innerHTML = `
        <div class="file-col-name">
          <img src="/assets/data/${entry.is_dir ? 'folder-32.png' : 'file-48.png'}" style="width:18px; height:18px; flex-shrink:0;" alt="" />
          <span class="file-name-txt" title="${escHtml(entry.name)}">${escHtml(entry.name)}</span>
        </div>
        <span class="file-col-date">${escHtml(formatFileDate(entry.date))}</span>
        <span class="file-col-size">${escHtml(formatFileSize(entry))}</span>
      `;
      row.onclick = () => {
        selectedRemote = entry;
        renderRemote();
      };
      row.ondblclick = () => {
        if (entry.is_dir) loadRemote(entry.path);
        else if (entry.is_job && !ctx.viewOnly) selectRemoteJob(entry.path);
      };
      list.appendChild(row);
    }

    const hasSel = Boolean(selectedRemote);
    backdrop.querySelector('#fm-sel-label').textContent = hasSel ? selectedRemote.path : 'No item selected';
    backdrop.querySelector('#fm-download').disabled = !hasSel || selectedRemote.is_dir;
    backdrop.querySelector('#fm-rename').disabled = !hasSel;
    backdrop.querySelector('#fm-delete').disabled = !hasSel;
    backdrop.querySelector('#fm-select').disabled = !hasSel || !selectedRemote.is_job;
  }

  async function loadRemote(path) {
    remoteDir = path || '/sd/gcodes';
    selectedRemote = null;
    backdrop.querySelector('#fm-remote-list').innerHTML = '<div style="padding:12px; color:var(--theme-text-muted)">Loading...</div>';
    try {
      const res = await apiGet(`/api/files/remote?path=${encodeURIComponent(remoteDir)}`);
      remoteDir = res.path || remoteDir;
      remoteEntries = res.entries || [];
      renderRemote();
    } catch (err) {
      backdrop.querySelector('#fm-remote-list').innerHTML = `<div style="padding:12px; color:var(--theme-danger-text)">${escHtml(err.message)}</div>`;
    }
  }

  async function selectRemoteJob(path) {
    try {
      await apiPost('/api/files/remote/select', { path });
      showToast(`Selected ${path.split('/').pop()}`, 'success');
      close();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  backdrop.querySelector('#fm-refresh').onclick = () => loadRemote(remoteDir);
  backdrop.querySelector('#fm-up').onclick = () => {
    if (remoteDir === '/sd' || remoteDir === '/') return;
    const parts = remoteDir.split('/').filter(Boolean);
    parts.pop();
    loadRemote(parts.length ? `/${parts.join('/')}` : '/sd');
  };
  backdrop.querySelector('#fm-select').onclick = () => selectedRemote && selectRemoteJob(selectedRemote.path);
  backdrop.querySelector('#fm-download').onclick = () => {
    if (!selectedRemote || selectedRemote.is_dir) return;
    window.location.href = `/api/files/remote/download?path=${encodeURIComponent(selectedRemote.path)}`;
  };
  backdrop.querySelector('#fm-rename').onclick = async () => {
    if (!selectedRemote) return;
    const nextName = window.prompt('Rename to:', selectedRemote.name);
    if (!nextName || nextName === selectedRemote.name) return;
    try {
      await apiPost('/api/files/remote/rename', { path: selectedRemote.path, new_name: nextName });
      loadRemote(remoteDir);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };
  backdrop.querySelector('#fm-delete').onclick = async () => {
    if (!selectedRemote) return;
    if (!window.confirm(`Delete ${selectedRemote.path}?`)) return;
    try {
      await apiPost('/api/files/remote/delete', { path: selectedRemote.path });
      loadRemote(remoteDir);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };
  backdrop.querySelector('#fm-mkdir').onclick = async () => {
    const name = window.prompt('New folder name:');
    if (!name) return;
    try {
      await apiPost('/api/files/remote/mkdir', { parent_dir: remoteDir, name });
      loadRemote(remoteDir);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  // Device browser upload (Upload or Upload & Select)
  let pendingSelectAfter = false;
  const fileIn = backdrop.querySelector('#fm-file-input');
  backdrop.querySelector('#fm-upload').onclick = () => { pendingSelectAfter = false; fileIn.click(); };
  backdrop.querySelector('#fm-upload-sel').onclick = () => { pendingSelectAfter = true; fileIn.click(); };
  fileIn.onchange = async () => {
    const file = fileIn.files?.[0];
    fileIn.value = '';
    if (!file) return;
    const fd = new FormData();
    fd.append('dir', remoteDir);
    fd.append('select_after', pendingSelectAfter ? '1' : '0');
    fd.append('file', file, file.name);
    const progRow = backdrop.querySelector('#fm-upload-prog');
    const progFill = backdrop.querySelector('#fm-upload-fill');
    progRow.classList.remove('hidden');
    progFill.style.width = '0%';
    try {
      await uploadMultipart('/api/files/remote/upload', fd, (pct) => {
        progFill.style.width = `${pct.toFixed(1)}%`;
      });
      showToast(`Uploaded ${file.name}`, 'success');
      if (pendingSelectAfter) close();
      else loadRemote(remoteDir);
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      progRow.classList.add('hidden');
    }
  };

  // Workstation local file manager (only if enabled & valid root)
  function renderLocal() {
    if (!localEnabled) return;
    backdrop.querySelector('#fm-local-path').textContent = localRelDir ? `${localRootName}/${localRelDir}` : localRootName;
    renderSortHeader(backdrop.querySelector('#fm-local-hdr'), localSort, (key) => {
      localSort = nextSortState(localSort, key);
      renderLocal();
    });
    const list = backdrop.querySelector('#fm-local-list');
    list.innerHTML = '';
    if (!localEntries.length) {
      list.innerHTML = '<div style="padding:12px; color:var(--theme-text-muted)">Directory is empty.</div>';
    }
    for (const entry of sortFileEntries(localEntries, localSort)) {
      const row = document.createElement('div');
      const isSel = selectedLocal && selectedLocal.rel_path === entry.rel_path;
      row.className = `file-row file-row-grid${isSel ? ' selected' : ''}`;
      row.innerHTML = `
        <div class="file-col-name">
          <img src="/assets/data/${entry.is_dir ? 'folder-32.png' : 'file-48.png'}" style="width:18px; height:18px; flex-shrink:0;" alt="" />
          <span class="file-name-txt" title="${escHtml(entry.name)}">${escHtml(entry.name)}</span>
        </div>
        <span class="file-col-date">${escHtml(formatFileDate(entry.date))}</span>
        <span class="file-col-size">${escHtml(formatFileSize(entry))}</span>
      `;
      row.onclick = () => {
        selectedLocal = entry;
        renderLocal();
      };
      row.ondblclick = () => {
        if (entry.is_dir) loadLocal(entry.rel_path);
      };
      list.appendChild(row);
    }
    const isFile = Boolean(selectedLocal && !selectedLocal.is_dir);
    backdrop.querySelector('#fm-local-sel-label').textContent = selectedLocal ? selectedLocal.rel_path : 'No local file selected';
    backdrop.querySelector('#fm-local-preview').disabled = !isFile || !selectedLocal.is_job;
    backdrop.querySelector('#fm-local-upload').disabled = !isFile;
    backdrop.querySelector('#fm-local-upload-sel').disabled = !isFile || !selectedLocal.is_job;
  }

  async function loadLocal(relPath) {
    if (!localEnabled) return;
    selectedLocal = null;
    try {
      const res = await apiGet(`/api/files/local?path=${encodeURIComponent(relPath || '')}`);
      localRootName = res.root_name || 'Workstation';
      localRelDir = res.rel_path || '';
      localEntries = res.entries || [];
      renderLocal();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  if (localEnabled) {
    backdrop.querySelector('#fm-local-refresh').onclick = () => loadLocal(localRelDir);
    backdrop.querySelector('#fm-local-up').onclick = () => {
      if (!localRelDir) return;
      const parts = localRelDir.split('/').filter(Boolean);
      parts.pop();
      loadLocal(parts.join('/'));
    };
    backdrop.querySelector('#fm-local-preview').onclick = async () => {
      if (!selectedLocal) return;
      try {
        await apiPost('/api/files/local/preview', { rel_path: selectedLocal.rel_path });
        showToast(`Loading 3D preview for ${selectedLocal.name}`, 'success');
        close();
      } catch (err) {
        showToast(err.message, 'error');
      }
    };
    const uploadLocal = async (selectAfter) => {
      if (!selectedLocal) return;
      try {
        await apiPost('/api/files/local/upload', {
          rel_path: selectedLocal.rel_path,
          dir: remoteDir,
          select_after: selectAfter,
        });
        showToast(`Uploaded ${selectedLocal.name}`, 'success');
        if (selectAfter) close();
      } catch (err) {
        showToast(err.message, 'error');
      }
    };
    backdrop.querySelector('#fm-local-upload').onclick = () => uploadLocal(false);
    backdrop.querySelector('#fm-local-upload-sel').onclick = () => uploadLocal(true);
  }

  loadRemote(remoteDir);
}
