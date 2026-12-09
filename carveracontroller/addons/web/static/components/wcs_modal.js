/**
 * Work Coordinate System (WCS) Settings Modal: G54-G59.3 offsets, rotation,
 * custom descriptions, Activate, Clear Row/Rotation/All, and Apply.
 */

import { apiGet, apiPost, escHtml, showToast } from '/static/api.js';

export async function openWcsModal(ctx) {
  const modalRoot = document.getElementById('modal-root');
  if (!modalRoot) return;

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-dialog wide" role="dialog" aria-modal="true">
      <div class="modal-header">
        <span class="modal-title">Work Coordinate Systems (WCS)</span>
        <div style="display:flex; gap:6px;">
          <button type="button" id="wcs-refresh">Refresh</button>
          <button type="button" id="wcs-close">Close</button>
        </div>
      </div>
      <div class="modal-body">
        <div class="table-scroll">
          <table class="wcs-table">
            <thead>
              <tr>
                <th>WCS</th>
                <th>Label</th>
                <th>X</th>
                <th>Y</th>
                <th>Z</th>
                <th>A</th>
                <th id="wcs-rot-hdr">Rotation</th>
                <th data-requires-control="true">Actions</th>
              </tr>
            </thead>
            <tbody id="wcs-tbody">
              <tr><td colspan="8">Querying machine $# offsets...</td></tr>
            </tbody>
          </table>
        </div>
      </div>
      <div class="modal-footer">
        <button type="button" class="danger" id="wcs-clear-all" data-requires-control="true">Clear All WCS</button>
        <button type="button" class="primary" id="wcs-apply" data-requires-control="true">Apply Changes</button>
      </div>
    </div>
  `;

  modalRoot.appendChild(backdrop);

  const renderRows = (data) => {
    const tbody = backdrop.querySelector('#wcs-tbody');
    if (!tbody || !data?.rows) return;
    tbody.innerHTML = '';
    const canRot = Boolean(data.can_rotate_wcs);
    backdrop.querySelector('#wcs-rot-hdr').classList.toggle('hidden', !canRot);

    for (const r of data.rows) {
      const tr = document.createElement('tr');
      const isAct = r.wcs === data.active_wcs;
      const hasDesc = ['G54', 'G55', 'G56', 'G57', 'G58', 'G59'].includes(r.wcs);
      tr.dataset.wcs = r.wcs;
      tr.innerHTML = `
        <td><strong style="color:${isAct ? 'var(--theme-success-text)' : 'var(--theme-text)'}">${escHtml(r.wcs)}</strong></td>
        <td>${hasDesc ? `<input type="text" data-f="desc" value="${escHtml(r.description)}" />` : escHtml(r.wcs)}</td>
        <td><input type="number" step="0.01" data-f="x" value="${Number(r.x).toFixed(3)}" /></td>
        <td><input type="number" step="0.01" data-f="y" value="${Number(r.y).toFixed(3)}" /></td>
        <td><input type="number" step="0.01" data-f="z" value="${Number(r.z).toFixed(3)}" /></td>
        <td><input type="number" step="0.01" data-f="a" value="${Number(r.a).toFixed(3)}" /></td>
        <td class="${canRot ? '' : 'hidden'}"><input type="number" step="0.01" data-f="rot" value="${Number(r.rotation).toFixed(3)}" /></td>
        <td data-requires-control="true" style="white-space:nowrap;">
          <button type="button" class="step-chip ${isAct ? 'primary' : ''}" data-act="use">${isAct ? 'Active' : 'Use'}</button>
          <button type="button" class="step-chip" data-act="clr-off">Clr Pos</button>
          ${canRot ? '<button type="button" class="step-chip" data-act="clr-rot">Clr Rot</button>' : ''}
        </td>
      `;
      tr.querySelector('[data-act="use"]').onclick = () =>
        apiPost('/api/wcs/activate', { wcs: r.wcs }).catch((e) => showToast(e.message, 'error'));
      tr.querySelector('[data-act="clr-off"]').onclick = () =>
        apiPost('/api/wcs/clear', { scope: 'offsets', wcs: r.wcs }).catch((e) => showToast(e.message, 'error'));
      const clrRot = tr.querySelector('[data-act="clr-rot"]');
      if (clrRot) {
        clrRot.onclick = () =>
          apiPost('/api/wcs/clear', { scope: 'rotation', wcs: r.wcs }).catch((e) => showToast(e.message, 'error'));
      }
      tbody.appendChild(tr);
    }
  };

  const unsubWcs = ctx.hub.on('wcs', renderRows);
  const close = () => {
    unsubWcs();
    backdrop.remove();
  };
  backdrop.querySelector('#wcs-close').onclick = close;

  const load = async () => {
    try {
      renderRows(await apiGet('/api/wcs'));
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  backdrop.querySelector('#wcs-refresh').onclick = load;
  backdrop.querySelector('#wcs-clear-all').onclick = async () => {
    if (!window.confirm('Clear all WCS offsets and rotations?')) return;
    try {
      await apiPost('/api/wcs/clear', { scope: 'all' });
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  backdrop.querySelector('#wcs-apply').onclick = async () => {
    const descriptions = {};
    const offsets = [];
    for (const tr of backdrop.querySelectorAll('#wcs-tbody tr[data-wcs]')) {
      const wcs = tr.dataset.wcs;
      const dEl = tr.querySelector('[data-f="desc"]');
      if (dEl) descriptions[wcs] = dEl.value;
      const rowObj = {
        wcs,
        x: Number(tr.querySelector('[data-f="x"]').value || 0),
        y: Number(tr.querySelector('[data-f="y"]').value || 0),
        z: Number(tr.querySelector('[data-f="z"]').value || 0),
        a: Number(tr.querySelector('[data-f="a"]').value || 0),
      };
      if (!backdrop.querySelector('#wcs-rot-hdr').classList.contains('hidden')) {
        rowObj.rotation = Number(tr.querySelector('[data-f="rot"]').value || 0);
      }
      offsets.push(rowObj);
    }
    try {
      await apiPost('/api/wcs', { descriptions, offsets });
      showToast('WCS updated', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  load();
}
