/**
 * Full 3D Touch Probing Wizard Modal covering all 9 desktop probing categories,
 * diagram icons, validated M46x G-code preview, persisted ConfigUtils config,
 * embedded quick-jog mini bar, and live MDI execution feedback.
 */

import { apiGet, apiPost, escHtml, showToast } from '/static/api.js';

export async function openProbingModal(ctx) {
  const modalRoot = document.getElementById('modal-root');
  if (!modalRoot) return;

  let catalog;
  try {
    catalog = await apiGet('/api/probing/catalog');
  } catch (err) {
    showToast(`Failed to load probing catalog: ${err.message}`, 'error');
    return;
  }

  const categories = catalog.categories || [];
  if (!categories.length) return;

  let activeCat = categories[0];
  let selectedOp = activeCat.operations.find((o) => !o.spacer) || null;
  let saveTimer = null;

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-dialog wide" role="dialog" aria-modal="true">
      <div class="modal-header">
        <span class="modal-title">3D Touch Probing</span>
        <div style="display:flex; gap:8px; align-items:center;">
          <a id="pr-docs" href="${escHtml(activeCat.docs_url || '#')}" target="_blank" rel="noopener" style="color:var(--theme-accent-text); font-size:12px;">Probing Docs</a>
          <button type="button" id="pr-close">Close</button>
        </div>
      </div>

      <div class="modal-body">
        <div class="probing-layout">
          <div class="probing-cats" id="pr-cats"></div>

          <div style="display:flex; flex-direction:column; gap:8px;">
            <div class="probing-ops-grid" id="pr-ops"></div>
            <div id="pr-diagram-box" class="hidden" style="display:flex; align-items:center; gap:10px; padding:6px 8px; border-radius:6px; background:var(--theme-panel); border:1px solid var(--theme-border);">
              <img id="pr-diagram-img" src="" alt="" style="width:72px; height:72px; object-fit:contain; flex-shrink:0;" />
              <span id="pr-diagram-caption" style="font-size:12px; color:var(--theme-text-secondary);"></span>
            </div>
            <div id="pr-preview-box" style="padding:8px; border-radius:6px; background:var(--theme-panel-inset); border:1px solid var(--theme-border); font-family:monospace; font-size:12px;">
              Select an operation to preview G-code.
            </div>
            <div class="grid-2" style="background:var(--theme-panel); padding:6px; border-radius:6px; border:1px solid var(--theme-border);" data-requires-control="true">
              <div style="display:flex; gap:4px; flex-wrap:wrap; align-items:center;">
                <span style="font-size:11px; color:var(--theme-text-muted)">Quick Jog:</span>
                <button type="button" class="step-chip" data-pr-jog="X-">X-</button>
                <button type="button" class="step-chip" data-pr-jog="X+">X+</button>
                <button type="button" class="step-chip" data-pr-jog="Y-">Y-</button>
                <button type="button" class="step-chip" data-pr-jog="Y+">Y+</button>
                <button type="button" class="step-chip" data-pr-jog="Z-">Z-</button>
                <button type="button" class="step-chip" data-pr-jog="Z+">Z+</button>
              </div>
              <div class="mdi-log" id="pr-mdi-tail" style="height:56px; font-size:11px; padding:3px 6px;"></div>
            </div>
          </div>

          <div class="probing-params" id="pr-params" data-requires-control="true"></div>
        </div>
      </div>

      <div class="modal-footer">
        <button type="button" id="pr-btn-preview">Preview Command</button>
        <button type="button" class="primary" id="pr-btn-run" data-requires-control="true">Run Probe Operation</button>
      </div>
    </div>
  `;

  modalRoot.appendChild(backdrop);
  const unsubMdi = ctx.hub.on('mdi', (entries) => {
    const tail = backdrop.querySelector('#pr-mdi-tail');
    if (!tail) return;
    for (const item of entries) {
      const div = document.createElement('div');
      div.className = `mdi-line ${item.kind || 'output'}`;
      div.textContent = item.text;
      tail.appendChild(div);
    }
    tail.scrollTop = tail.scrollHeight;
  });
  const close = () => {
    unsubMdi();
    backdrop.remove();
  };
  backdrop.querySelector('#pr-close').onclick = close;

  // Embedded quick jog
  backdrop.querySelectorAll('[data-pr-jog]').forEach((b) => {
    b.onclick = () => {
      const dir = b.dataset.prJog;
      const axis = dir[0];
      const sign = dir[1] === '-' ? '-' : '';
      const step = axis === 'Z' ? (ctx.state?.jog_step_z || '1') : (ctx.state?.jog_step_xy || '10');
      ctx.hub.stepJog(`${axis}${sign}${step}`);
    };
  });

  function renderCategories() {
    const catBox = backdrop.querySelector('#pr-cats');
    catBox.innerHTML = '';
    for (const c of categories) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = c.title;
      if (c.id === activeCat.id) b.className = 'primary';
      b.onclick = () => {
        activeCat = c;
        selectedOp = activeCat.operations.find((o) => !o.spacer) || null;
        backdrop.querySelector('#pr-docs').href = activeCat.docs_url || '#';
        renderCategories();
        renderOps();
        renderParams();
        updateDiagram(selectedOp?.tooltip_image, selectedOp?.tooltip || '');
        runPreview(false);
      };
      catBox.appendChild(b);
    }
  }

  function updateDiagram(imgUrl, captionText) {
    const box = backdrop.querySelector('#pr-diagram-box');
    const img = backdrop.querySelector('#pr-diagram-img');
    const cap = backdrop.querySelector('#pr-diagram-caption');
    if (!box || !img || !cap) return;
    if (!imgUrl) {
      box.classList.add('hidden');
      img.removeAttribute('src');
      return;
    }
    img.src = imgUrl;
    cap.textContent = captionText || '';
    box.classList.remove('hidden');
  }

  function renderOps() {
    const opsBox = backdrop.querySelector('#pr-ops');
    opsBox.style.gridTemplateColumns = `repeat(${activeCat.grid_cols || 2}, minmax(0, 1fr))`;
    opsBox.innerHTML = '';
    for (const op of activeCat.operations) {
      if (op.spacer) {
        const spacer = document.createElement('div');
        opsBox.appendChild(spacer);
        continue;
      }
      const card = document.createElement('button');
      card.type = 'button';
      card.className = `probing-op-card${selectedOp?.key === op.key ? ' active-toggle' : ''}`;
      if (op.requires_anchor2 && ctx.state && !ctx.state.has_anchor2) {
        card.disabled = true;
      }
      card.title = op.tooltip || op.title;
      card.innerHTML = `
        ${op.image ? `<img src="${escHtml(op.image)}" alt="${escHtml(op.label)}" />` : ''}
        <span style="font-size:12px;">${escHtml(op.label)}</span>
      `;
      card.onclick = () => {
        selectedOp = op;
        renderOps();
        updateDiagram(op.tooltip_image, op.tooltip || op.title || '');
        runPreview(false);
      };
      opsBox.appendChild(card);
    }
  }

  function renderParams() {
    const pBox = backdrop.querySelector('#pr-params');
    pBox.innerHTML = '';
    const cfg = activeCat.config || {};

    for (const p of activeCat.params) {
      const row = document.createElement('div');
      row.className = 'probing-param-row';
      row.title = p.description || '';

      const lbl = document.createElement('label');
      lbl.textContent = p.label;
      lbl.style.color = p.is_required ? 'var(--theme-warning-text)' : 'var(--theme-text-label)';
      row.appendChild(lbl);

      const curVal = cfg[p.code] ?? '';
      let inputEl;
      if (p.input_type === 'bool') {
        inputEl = document.createElement('input');
        inputEl.type = 'checkbox';
        inputEl.checked = String(curVal) === '1' || String(curVal).toLowerCase() === 'true';
        inputEl.onchange = () => onParamChange(p.code, inputEl.checked ? '1' : '');
      } else if (p.input_type === 'select') {
        inputEl = document.createElement('select');
        for (const opt of p.options || []) {
          const o = document.createElement('option');
          o.value = opt.value;
          o.textContent = opt.label;
          inputEl.appendChild(o);
        }
        inputEl.value = String(curVal || (p.options?.[0]?.value ?? '0'));
        inputEl.onchange = () => onParamChange(p.code, inputEl.value);
      } else {
        inputEl = document.createElement('input');
        inputEl.type = 'text';
        inputEl.inputMode = 'decimal';
        inputEl.placeholder = p.hint || '';
        inputEl.value = String(curVal);
        inputEl.oninput = () => onParamChange(p.code, inputEl.value);
      }

      row.appendChild(inputEl);
      if (p.tooltip_image) {
        row.addEventListener('mouseenter', () => updateDiagram(p.tooltip_image, p.description || p.label));
        inputEl.addEventListener('focus', () => updateDiagram(p.tooltip_image, p.description || p.label));
      }
      pBox.appendChild(row);
    }
  }

  function onParamChange(code, value) {
    activeCat.config[code] = value;
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(async () => {
      try {
        await apiPost('/api/probing/config', { category: activeCat.id, config: activeCat.config });
        runPreview(false);
      } catch (err) {
        showToast(err.message, 'error');
      }
    }, 220);
  }

  async function runPreview(showAlertOnError = true) {
    const prevBox = backdrop.querySelector('#pr-preview-box');
    if (!selectedOp) {
      prevBox.textContent = 'Select an operation.';
      return null;
    }
    try {
      const res = await apiPost('/api/probing/preview', {
        category: activeCat.id,
        operation: selectedOp.key,
        config: activeCat.config,
      });
      if (!res.ok) {
        prevBox.innerHTML = `<span style="color:var(--theme-danger-text)">${escHtml(res.error)}</span>`;
        if (showAlertOnError) showToast(res.error, 'error');
        return null;
      }
      prevBox.innerHTML = `
        <div style="color:var(--theme-success-text); font-weight:700;">${escHtml(res.command)}</div>
        ${res.note ? `<div style="color:var(--theme-text-muted); margin-top:4px; font-family:sans-serif;">${escHtml(res.note)}</div>` : ''}
      `;
      return res;
    } catch (err) {
      if (showAlertOnError) showToast(err.message, 'error');
      return null;
    }
  }

  backdrop.querySelector('#pr-btn-preview').onclick = () => runPreview(true);
  backdrop.querySelector('#pr-btn-run').onclick = async () => {
    if (!selectedOp) return;
    try {
      await apiPost('/api/probing/config', { category: activeCat.id, config: activeCat.config });
      const res = await apiPost('/api/probing/execute', {
        category: activeCat.id,
        operation: selectedOp.key,
        config: activeCat.config,
      });
      showToast(`Sent: ${res.command}`, 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  renderCategories();
  renderOps();
  renderParams();
  updateDiagram(selectedOp?.tooltip_image, selectedOp?.tooltip || '');
  runPreview(false);
}
