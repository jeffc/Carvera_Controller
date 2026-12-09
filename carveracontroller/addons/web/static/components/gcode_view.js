/**
 * Paginated G-code Viewer (with search + Resume-at-Line selection) and full MDI Console.
 */

import { apiGet, apiPost, escHtml, showToast } from '/static/api.js';

export function initGCodeAndMdiView(ctx) {
  const container = document.getElementById('view-gcode');
  if (!container) return;

  container.innerHTML = `
    <div class="panel-card">
      <div class="panel-card-header">
        <span>G-Code Program</span>
        <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
          <input type="search" id="gc-search" placeholder="Search G-code..." style="width:150px" />
          <button type="button" class="step-chip" id="gc-prev">&lt;</button>
          <span id="gc-page-info" style="font-size:11.5px; color:var(--theme-text-muted)">0 / 0</span>
          <button type="button" class="step-chip" id="gc-next">&gt;</button>
        </div>
      </div>
      <div class="gcode-list" id="gc-list"></div>
      <div style="padding:6px 10px; background:var(--theme-surface); border-top:1px solid var(--theme-border); display:flex; align-items:center; justify-content:space-between; gap:8px;">
        <span id="gc-resume-status" style="font-size:11.5px; color:var(--theme-text-secondary)">Resume at Line: Off</span>
        <button type="button" id="gc-clear-resume" class="step-chip" data-requires-control="true">Clear Resume Line</button>
      </div>
    </div>

    <div class="panel-card">
      <div class="panel-card-header">
        <span>MDI Console</span>
        <button type="button" class="step-chip" id="mdi-clear" data-requires-control="true">Clear</button>
      </div>
      <div class="mdi-log" id="mdi-full-log"></div>
      <div class="mdi-input-row">
        <input type="text" id="mdi-full-input" placeholder="Send MDI command (Up/Down history, Enter to send)..." data-requires-control="true" />
        <button type="button" class="primary" id="mdi-full-send" data-requires-control="true">Send</button>
      </div>
    </div>
  `;

  let offset = 0;
  const limit = 200;
  let total = 0;
  let lastGcodeVer = -1;

  const listEl = document.getElementById('gc-list');
  const searchIn = document.getElementById('gc-search');

  async function loadLines(newOffset = offset) {
    offset = Math.max(0, newOffset);
    try {
      const q = encodeURIComponent(searchIn.value.trim());
      const res = await apiGet(`/api/gcode/lines?offset=${offset}&limit=${limit}&search=${q}`);
      total = Number(res.total || 0);
      lastGcodeVer = Number(res.gcode_version ?? lastGcodeVer);

      const startIdx = total === 0 ? 0 : offset + 1;
      const endIdx = Math.min(total, offset + (res.lines?.length || 0));
      document.getElementById('gc-page-info').textContent = `${startIdx}-${endIdx} / ${total}`;
      document.getElementById('gc-prev').disabled = offset <= 0;
      document.getElementById('gc-next').disabled = offset + limit >= total;

      listEl.innerHTML = '';
      if (!res.lines?.length) {
        listEl.innerHTML = '<div style="padding:14px; color:var(--theme-text-muted)">No G-code lines loaded.</div>';
        return;
      }

      const activeLine = Number(ctx.state?.playedlines || 0);
      const frag = document.createDocumentFragment();
      for (const item of res.lines) {
        const row = document.createElement('div');
        row.className = `gcode-row${item.line === activeLine ? ' current-line' : ''}`;
        row.dataset.lineNo = String(item.line);

        const numEl = document.createElement('span');
        numEl.className = 'gcode-lnum';
        numEl.textContent = String(item.line);

        const codeEl = document.createElement('span');
        codeEl.className = 'gcode-code';
        codeEl.textContent = item.text;

        const resBtn = document.createElement('button');
        resBtn.type = 'button';
        resBtn.className = 'step-chip';
        resBtn.textContent = 'Resume Here';
        resBtn.setAttribute('data-requires-control', 'true');
        resBtn.onclick = () => {
          apiPost('/api/job/resume-line', { line: item.line })
            .then(() => showToast(`Resume-at-Line set to ${item.line}`, 'success'))
            .catch((err) => showToast(err.message, 'error'));
        };

        row.appendChild(numEl);
        row.appendChild(codeEl);
        row.appendChild(resBtn);
        frag.appendChild(row);
      }
      listEl.appendChild(frag);
    } catch (err) {
      showToast(`Failed to load G-code: ${err.message}`, 'error');
    }
  }

  let searchTimer = null;
  searchIn.oninput = () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => loadLines(0), 220);
  };
  document.getElementById('gc-prev').onclick = () => loadLines(Math.max(0, offset - limit));
  document.getElementById('gc-next').onclick = () => loadLines(offset + limit);
  document.getElementById('gc-clear-resume').onclick = () =>
    apiPost('/api/job/resume-line', { line: null }).catch((err) => showToast(err.message, 'error'));

  // MDI Console + command history (Up/Down arrow recall)
  const mdiLog = document.getElementById('mdi-full-log');
  const mdiIn = document.getElementById('mdi-full-input');
  const cmdHistory = [];
  let histPos = -1;

  const sendMdi = () => {
    const cmd = mdiIn.value.trim();
    if (!cmd) return;
    cmdHistory.unshift(cmd);
    if (cmdHistory.length > 50) cmdHistory.pop();
    histPos = -1;
    mdiIn.value = '';
    apiPost('/api/mdi', { command: cmd }).catch((err) => showToast(err.message, 'error'));
  };

  document.getElementById('mdi-full-send').onclick = sendMdi;
  document.getElementById('mdi-clear').onclick = () =>
    apiPost('/api/mdi/clear', {}).catch((err) => showToast(err.message, 'error'));

  mdiIn.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      sendMdi();
    } else if (ev.key === 'ArrowUp') {
      if (cmdHistory.length && histPos + 1 < cmdHistory.length) {
        histPos += 1;
        mdiIn.value = cmdHistory[histPos];
        ev.preventDefault();
      }
    } else if (ev.key === 'ArrowDown') {
      if (histPos > 0) {
        histPos -= 1;
        mdiIn.value = cmdHistory[histPos];
        ev.preventDefault();
      } else {
        histPos = -1;
        mdiIn.value = '';
      }
    }
  });

  const appendMdi = (entries) => {
    for (const item of entries) {
      const div = document.createElement('div');
      div.className = `mdi-line ${item.kind || 'output'}`;
      div.textContent = item.text;
      mdiLog.appendChild(div);
    }
    while (mdiLog.childElementCount > 450) {
      mdiLog.removeChild(mdiLog.firstChild);
    }
    mdiLog.scrollTop = mdiLog.scrollHeight;
  };

  ctx.hub.on('mdi_reset', (entries) => {
    mdiLog.innerHTML = '';
    appendMdi(entries);
  });
  ctx.hub.on('mdi', appendMdi);

  ctx.hub.on('gcode_loaded', () => loadLines(0));
  ctx.hub.on('view_change', (v) => {
    if (v === 'gcode' && ctx.state?.gcode_version !== lastGcodeVer) {
      loadLines(0);
    }
  });
  ctx.hub.on('state', (st) => {
    if (!st) return;
    const rEl = document.getElementById('gc-resume-status');
    rEl.textContent = st.resume_at_line_active && st.resume_at_line
      ? `Resume at Line: ${st.resume_at_line} (Beta)`
      : 'Resume at Line: Off';

    const curLine = Number(st.playedlines || 0);
    for (const row of listEl.querySelectorAll('.gcode-row')) {
      row.classList.toggle('current-line', Number(row.dataset.lineNo) === curLine);
    }
    if (container.classList.contains('active') && st.gcode_version !== undefined && st.gcode_version !== lastGcodeVer) {
      loadLines(0);
    }
  });
}
