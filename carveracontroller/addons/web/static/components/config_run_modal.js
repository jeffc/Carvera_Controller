/**
 * Config & Run Modal: 2D Canvas Bed Preview (work area, anchors, Z-probe point,
 * leveling grid, selectable background overlay), Origin/Margin/ZProbe/Leveling
 * parameters, peripheral auto toggles, Resume-at-Line beta confirmation, and Run.
 */

import { apiPost, escHtml, showToast } from '/static/api.js';

export function openConfigRunModal(ctx) {
  const modalRoot = document.getElementById('modal-root');
  if (!modalRoot) return;
  const st = ctx.state || {};
  const cfg = structuredClone(st.coord_config || {
    origin: { anchor: 1, x_offset: 0, y_offset: 0 },
    margin: { active: false },
    zprobe: { active: false, origin: 1, x_offset: 0, y_offset: 0 },
    leveling: { active: false, x_points: 3, y_points: 3, height: 1, xn_offset: 0, xp_offset: 0, yn_offset: 0, yp_offset: 0 },
  });

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-dialog wide" role="dialog" aria-modal="true">
      <div class="modal-header">
        <span class="modal-title">Config &amp; Run — ${escHtml((st.selected_remote_filename || '').split('/').pop() || 'No Remote Job')}</span>
        <button type="button" id="cr-close">Close</button>
      </div>
      <div class="modal-body" style="display:grid; grid-template-columns: 1.15fr 1fr; gap:12px;">
        <div style="display:flex; flex-direction:column; gap:8px;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
            <strong>2D Machine Bed Preview</strong>
            <select id="cr-bg-sel" data-requires-control="true"></select>
          </div>
          <canvas id="cr-canvas" width="460" height="330" style="width:100%; border-radius:8px; border:1px solid var(--theme-border); background:var(--theme-map-bg);"></canvas>
          <div style="display:flex; gap:6px; flex-wrap:wrap;" data-requires-control="true">
            <button type="button" id="cr-set-origin">Set Work Origin</button>
            <button type="button" id="cr-tog-vac" class="${st.vacuummode ? 'active-toggle' : ''}">Auto Vacuum: ${st.vacuummode ? 'ON' : 'OFF'}</button>
            <button type="button" id="cr-tog-ext" class="${st.extoutmode ? 'active-toggle' : ''}">Auto ExtOut: ${st.extoutmode ? 'ON' : 'OFF'}</button>
            <button type="button" id="cr-tog-blow" class="${st.autoblowmode ? 'active-toggle' : ''}">Auto Blow: ${st.autoblowmode ? 'ON' : 'OFF'}</button>
          </div>
        </div>

        <div style="display:flex; flex-direction:column; gap:8px;" data-requires-control="true">
          <div class="panel-card" style="padding:8px; gap:6px;">
            <strong>Work Origin (G54 Offset / Anchor)</strong>
            <div class="grid-2">
              <label>Anchor <select id="cr-orig-anchor"><option value="1">Anchor 1</option><option value="2">Anchor 2</option></select></label>
              <label>Scan Margin <input type="checkbox" id="cr-margin-act" /></label>
              <label>Origin X <input type="number" step="0.5" id="cr-orig-x" /></label>
              <label>Origin Y <input type="number" step="0.5" id="cr-orig-y" /></label>
            </div>
          </div>

          <div class="panel-card" style="padding:8px; gap:6px;">
            <label style="display:flex; justify-content:space-between; font-weight:700;">
              <span>Auto Z Probe</span>
              <input type="checkbox" id="cr-zp-act" />
            </label>
            <div class="grid-2">
              <label>Ref <select id="cr-zp-orig"><option value="1">Path Origin</option><option value="2">Work Origin</option></select></label>
              <div></div>
              <label>Offset X <input type="number" step="0.5" id="cr-zp-x" /></label>
              <label>Offset Y <input type="number" step="0.5" id="cr-zp-y" /></label>
            </div>
          </div>

          <div class="panel-card" style="padding:8px; gap:6px;">
            <label style="display:flex; justify-content:space-between; font-weight:700;">
              <span>Auto Leveling</span>
              <input type="checkbox" id="cr-lvl-act" ${st.has_4axis ? 'disabled' : ''} />
            </label>
            <div class="grid-2">
              <label>X Pts <input type="number" min="2" max="20" id="cr-lvl-xp" /></label>
              <label>Y Pts <input type="number" min="2" max="20" id="cr-lvl-yp" /></label>
              <label>Clearance H <input type="number" step="0.5" id="cr-lvl-h" /></label>
              <div></div>
            </div>
          </div>

          <div class="panel-card" style="padding:8px; gap:6px;">
            <label style="display:flex; justify-content:space-between; font-weight:700;">
              <span>Resume at Line (Beta)</span>
              <input type="checkbox" id="cr-res-act" />
            </label>
            <input type="number" min="1" id="cr-res-line" placeholder="Line number (e.g. 250)" />
          </div>
        </div>
      </div>
      <div class="modal-footer">
        <button type="button" id="cr-save" data-requires-control="true">Apply Config</button>
        <button type="button" class="success" id="cr-run" data-requires-control="true" ${st.state !== 'Idle' || !st.selected_remote_filename ? 'disabled' : ''}>Run Job</button>
      </div>
    </div>
  `;

  modalRoot.appendChild(backdrop);

  const syncLiveToggles = (live) => {
    if (!live) return;
    const vacBtn = backdrop.querySelector('#cr-tog-vac');
    const extBtn = backdrop.querySelector('#cr-tog-ext');
    const blowBtn = backdrop.querySelector('#cr-tog-blow');
    const runBtn = backdrop.querySelector('#cr-run');
    if (vacBtn) {
      vacBtn.textContent = `Auto Vacuum: ${live.vacuummode ? 'ON' : 'OFF'}`;
      vacBtn.classList.toggle('active-toggle', Boolean(live.vacuummode));
    }
    if (extBtn) {
      extBtn.textContent = `Auto ExtOut: ${live.extoutmode ? 'ON' : 'OFF'}`;
      extBtn.classList.toggle('active-toggle', Boolean(live.extoutmode));
    }
    if (blowBtn) {
      blowBtn.textContent = `Auto Blow: ${live.autoblowmode ? 'ON' : 'OFF'}`;
      blowBtn.classList.toggle('active-toggle', Boolean(live.autoblowmode));
    }
    if (runBtn) {
      runBtn.disabled = live.state !== 'Idle' || !live.selected_remote_filename;
    }
  };
  const unsubState = ctx.hub.on('state', syncLiveToggles);

  const close = () => {
    unsubState();
    backdrop.remove();
  };
  backdrop.querySelector('#cr-close').onclick = close;

  // Populate inputs
  const bgSel = backdrop.querySelector('#cr-bg-sel');
  const bgs = Array.isArray(st.background_images) ? st.background_images : ['None'];
  bgSel.innerHTML = bgs.map((b) => `<option value="${escHtml(b)}">${escHtml(b)}</option>`).join('');
  bgSel.value = st.background_image || 'None';

  backdrop.querySelector('#cr-orig-anchor').value = String(cfg.origin?.anchor ?? 1);
  backdrop.querySelector('#cr-orig-x').value = String(cfg.origin?.x_offset ?? 0);
  backdrop.querySelector('#cr-orig-y').value = String(cfg.origin?.y_offset ?? 0);
  backdrop.querySelector('#cr-margin-act').checked = Boolean(cfg.margin?.active);

  backdrop.querySelector('#cr-zp-act').checked = Boolean(cfg.zprobe?.active);
  backdrop.querySelector('#cr-zp-orig').value = String(cfg.zprobe?.origin ?? 1);
  backdrop.querySelector('#cr-zp-x').value = String(cfg.zprobe?.x_offset ?? 0);
  backdrop.querySelector('#cr-zp-y').value = String(cfg.zprobe?.y_offset ?? 0);

  backdrop.querySelector('#cr-lvl-act').checked = Boolean(cfg.leveling?.active);
  backdrop.querySelector('#cr-lvl-xp').value = String(cfg.leveling?.x_points ?? 3);
  backdrop.querySelector('#cr-lvl-yp').value = String(cfg.leveling?.y_points ?? 3);
  backdrop.querySelector('#cr-lvl-h').value = String(cfg.leveling?.height ?? 1);

  backdrop.querySelector('#cr-res-act').checked = Boolean(st.resume_at_line_active);
  backdrop.querySelector('#cr-res-line').value = st.resume_at_line ? String(st.resume_at_line) : '';

  // Draw 2D Canvas Bed Preview
  const canvas = backdrop.querySelector('#cr-canvas');
  const ctx2d = canvas.getContext('2d');
  let bgImg = null;
  const loadBg = (name) => {
    bgImg = null;
    if (!name || name === 'None') {
      drawPreview();
      return;
    }
    const img = new Image();
    img.onload = () => { bgImg = img; drawPreview(); };
    img.src = `/assets/backgrounds/${encodeURIComponent(name)}`;
  };

  function collectPatch() {
    const patch = {
      origin: {
        anchor: Number(backdrop.querySelector('#cr-orig-anchor').value),
        x_offset: Number(backdrop.querySelector('#cr-orig-x').value || 0),
        y_offset: Number(backdrop.querySelector('#cr-orig-y').value || 0),
      },
      margin: { active: backdrop.querySelector('#cr-margin-act').checked },
      zprobe: {
        active: backdrop.querySelector('#cr-zp-act').checked,
        origin: Number(backdrop.querySelector('#cr-zp-orig').value),
        x_offset: Number(backdrop.querySelector('#cr-zp-x').value || 0),
        y_offset: Number(backdrop.querySelector('#cr-zp-y').value || 0),
      },
      leveling: {
        active: backdrop.querySelector('#cr-lvl-act').checked,
        x_points: Math.max(2, Number(backdrop.querySelector('#cr-lvl-xp').value || 3)),
        y_points: Math.max(2, Number(backdrop.querySelector('#cr-lvl-yp').value || 3)),
        height: Number(backdrop.querySelector('#cr-lvl-h').value || 1),
      },
    };
    if (patch.leveling.active) {
      patch.zprobe.active = true;
      backdrop.querySelector('#cr-zp-act').checked = true;
    }
    return patch;
  }

  function drawPreview() {
    const patch = collectPatch();
    const b = st.bounds || {};
    const W = canvas.width;
    const H = canvas.height;
    ctx2d.clearRect(0, 0, W, H);
    ctx2d.fillStyle = '#1b1f26';
    ctx2d.fillRect(0, 0, W, H);
    if (bgImg) {
      ctx2d.globalAlpha = 0.5;
      ctx2d.drawImage(bgImg, 16, 16, W - 32, H - 32);
      ctx2d.globalAlpha = 1.0;
    }

    const workW = Number(b.worksize_x || 340);
    const workH = Number(b.worksize_y || 240);
    const pad = 26;
    const scale = Math.min((W - pad * 2) / workW, (H - pad * 2) / workH);
    const ox = (W - workW * scale) * 0.5;
    const oy = H - (H - workH * scale) * 0.5;
    const toPx = (x, y) => [ox + x * scale, oy - y * scale];

    // Bed border
    ctx2d.strokeStyle = '#556070';
    ctx2d.lineWidth = 1.5;
    ctx2d.strokeRect(ox, oy - workH * scale, workW * scale, workH * scale);

    // Work area bounding box from G-code bounds (shifted by origin offsets)
    const gx0 = Number(patch.origin.x_offset || 0) + Number(b.xmin || 0);
    const gx1 = Number(patch.origin.x_offset || 0) + Number(b.xmax || 60);
    const gy0 = Number(patch.origin.y_offset || 0) + Number(b.ymin || 0);
    const gy1 = Number(patch.origin.y_offset || 0) + Number(b.ymax || 60);
    const [p0x, p0y] = toPx(gx0, gy1);
    const bw = Math.max(8, (gx1 - gx0) * scale);
    const bh = Math.max(8, (gy1 - gy0) * scale);

    ctx2d.fillStyle = 'rgba(61, 142, 247, 0.18)';
    ctx2d.strokeStyle = patch.margin.active ? '#f7b84b' : '#3d8ef7';
    ctx2d.lineWidth = 2;
    ctx2d.fillRect(p0x, p0y, bw, bh);
    ctx2d.strokeRect(p0x, p0y, bw, bh);

    // Auto leveling grid dots
    if (patch.leveling.active) {
      ctx2d.fillStyle = '#a78bfa';
      const xp = patch.leveling.x_points;
      const yp = patch.leveling.y_points;
      for (let ix = 0; ix < xp; ix++) {
        for (let iy = 0; iy < yp; iy++) {
          const lx = gx0 + ((gx1 - gx0) * ix) / Math.max(1, xp - 1);
          const ly = gy0 + ((gy1 - gy0) * iy) / Math.max(1, yp - 1);
          const [px, py] = toPx(lx, ly);
          ctx2d.beginPath();
          ctx2d.arc(px, py, 3, 0, Math.PI * 2);
          ctx2d.fill();
        }
      }
    }

    // Z probe target marker
    if (patch.zprobe.active) {
      const zBaseX = patch.zprobe.origin === 1 ? gx0 : Number(patch.origin.x_offset || 0);
      const zBaseY = patch.zprobe.origin === 1 ? gy0 : Number(patch.origin.y_offset || 0);
      const [zx, zy] = toPx(zBaseX + patch.zprobe.x_offset, zBaseY + patch.zprobe.y_offset);
      ctx2d.fillStyle = '#e06c75';
      ctx2d.beginPath();
      ctx2d.arc(zx, zy, 5, 0, Math.PI * 2);
      ctx2d.fill();
    }

    // Work Origin cross
    const [wx, wy] = toPx(patch.origin.x_offset, patch.origin.y_offset);
    ctx2d.fillStyle = '#56d364';
    ctx2d.beginPath();
    ctx2d.arc(wx, wy, 5.5, 0, Math.PI * 2);
    ctx2d.fill();
  }

  backdrop.querySelectorAll('input, select').forEach((el) => {
    if (el.id !== 'cr-bg-sel') el.addEventListener('input', drawPreview);
  });
  bgSel.onchange = () => {
    apiPost('/api/job/background', { name: bgSel.value })
      .then(() => loadBg(bgSel.value))
      .catch((err) => showToast(err.message, 'error'));
  };
  loadBg(bgSel.value);

  const saveConfig = async () => {
    const patch = collectPatch();
    await apiPost('/api/job/config', patch);
    const resAct = backdrop.querySelector('#cr-res-act').checked;
    const resVal = Number(backdrop.querySelector('#cr-res-line').value || 0);
    await apiPost('/api/job/resume-line', { line: resAct && resVal > 0 ? resVal : null });
  };

  backdrop.querySelector('#cr-save').onclick = async () => {
    try {
      await saveConfig();
      showToast('Job config saved', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  backdrop.querySelector('#cr-set-origin').onclick = () =>
    apiPost('/api/job/set-origin', {}).then(() => showToast('Work origin updated', 'success')).catch((e) => showToast(e.message, 'error'));

  backdrop.querySelector('#cr-tog-vac').onclick = () =>
    apiPost('/api/machine/peripheral', { name: 'vacuum_mode', value: !ctx.state?.vacuummode }).catch((e) => showToast(e.message, 'error'));
  backdrop.querySelector('#cr-tog-ext').onclick = () =>
    apiPost('/api/machine/peripheral', { name: 'extout_mode', value: !ctx.state?.extoutmode }).catch((e) => showToast(e.message, 'error'));
  backdrop.querySelector('#cr-tog-blow').onclick = () =>
    apiPost('/api/machine/peripheral', { name: 'autoblow_mode', value: !ctx.state?.autoblowmode }).catch((e) => showToast(e.message, 'error'));

  backdrop.querySelector('#cr-run').onclick = async () => {
    try {
      await saveConfig();
      const resAct = backdrop.querySelector('#cr-res-act').checked;
      const resVal = Number(backdrop.querySelector('#cr-res-line').value || 0);
      const startLine = resAct && resVal > 0 ? resVal : null;
      const res = await apiPost('/api/job/run', { start_line: startLine, confirmed_resume: false });
      if (res.needs_confirmation) {
        const msg = `${res.warnings ? res.warnings + '\n\n' : ''}Resume at line ${res.start_line} with commands:\n${res.commands}`;
        if (!window.confirm(msg)) return;
        await apiPost('/api/job/run', { start_line: res.start_line, confirmed_resume: true });
      }
      showToast('Job started', 'success');
      close();
    } catch (err) {
      showToast(err.message, 'error');
    }
  };
}
