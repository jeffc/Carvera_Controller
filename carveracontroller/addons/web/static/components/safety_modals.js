/**
 * Synced Machine Safety Prompts (Alarm Unlock, Reset, Manual Tool Change,
 * Sleep, Reconnection), Live File Transfer Progress Overlay, and Laser Safety Gate.
 */

import { apiPost, escHtml, showToast } from '/static/api.js';

export function initSafetyModals(ctx) {
  const root = document.getElementById('safety-modal-root');
  if (!root) return;

  let promptSig = '';
  let transferSig = '';
  let promptEl = null;
  let transferEl = null;

  function renderPrompt(prompt) {
    const sig = prompt ? JSON.stringify(prompt) : '';
    if (sig === promptSig) return;
    promptSig = sig;
    if (promptEl) {
      promptEl.remove();
      promptEl = null;
    }
    if (!prompt) return;

    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop';
    const actionsHtml = (prompt.actions || [])
      .map((a) => {
        const cls = a.style === 'danger' ? 'danger' : a.style === 'primary' ? 'primary' : '';
        return `<button type="button" class="${cls}" data-prompt-act="${escHtml(a.id)}">${escHtml(a.label)}</button>`;
      })
      .join('');

    backdrop.innerHTML = `
      <div class="modal-dialog small" role="alertdialog" aria-modal="true">
        <div class="modal-header">
          <span class="modal-title">${escHtml(prompt.title || 'Machine Notice')}</span>
        </div>
        <div class="modal-body">
          ${
            prompt.e_stop_engaged
              ? '<div class="badge danger" style="align-self:flex-start;">Physical E-Stop Engaged — Release E-Stop button first</div>'
              : ''
          }
          <div style="white-space:pre-wrap; line-height:1.45;">${escHtml(prompt.message || '')}</div>
        </div>
        <div class="modal-footer">
          ${actionsHtml}
        </div>
      </div>
    `;

    backdrop.querySelectorAll('[data-prompt-act]').forEach((btn) => {
      btn.onclick = () => {
        const act = btn.dataset.promptAct;
        apiPost('/api/machine/prompt', { action: act }).catch((err) => showToast(err.message, 'error'));
      };
    });

    root.appendChild(backdrop);
    promptEl = backdrop;
  }

  function renderTransfer(transfer) {
    const active = Boolean(transfer?.active);
    const sig = active ? `${transfer.kind}|${transfer.text}|${Math.round(Number(transfer.percent || 0) * 10)}|${transfer.cancelable}` : '';
    if (!active) {
      transferSig = '';
      if (transferEl) {
        transferEl.remove();
        transferEl = null;
      }
      return;
    }
    if (sig === transferSig && transferEl) return;
    transferSig = sig;

    const pct = Math.max(0, Math.min(100, Number(transfer.percent || 0)));
    if (!transferEl) {
      transferEl = document.createElement('div');
      transferEl.className = 'modal-backdrop';
      transferEl.innerHTML = `
        <div class="modal-dialog small" role="dialog" aria-modal="true">
          <div class="modal-header">
            <span class="modal-title">Machine File Transfer</span>
          </div>
          <div class="modal-body">
            <div id="tr-msg" style="white-space:pre-wrap;"></div>
            <div class="progress-track"><div class="progress-fill" id="tr-fill"></div></div>
            <div id="tr-pct" style="text-align:right; font-size:12px;">0%</div>
          </div>
          <div class="modal-footer">
            <button type="button" class="danger" id="tr-cancel">Cancel</button>
          </div>
        </div>
      `;
      transferEl.querySelector('#tr-cancel').onclick = () => {
        apiPost('/api/files/transfer/cancel', {}).catch((err) => showToast(err.message, 'error'));
      };
      root.appendChild(transferEl);
    }

    transferEl.querySelector('#tr-msg').textContent = transfer.text || 'Transferring...';
    transferEl.querySelector('#tr-fill').style.width = `${pct.toFixed(1)}%`;
    transferEl.querySelector('#tr-pct').textContent = `${pct.toFixed(0)}%`;
    transferEl.querySelector('#tr-cancel').disabled = !transfer.cancelable;
  }

  ctx.hub.on('state', (st) => {
    renderPrompt(st?.active_prompt || null);
    renderTransfer(st?.transfer || null);
  });
}

export function openLaserSafetyModal(ctx, onConfirm) {
  const root = document.getElementById('safety-modal-root');
  if (!root) return;

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-dialog small" role="alertdialog" aria-modal="true">
      <div class="modal-header">
        <span class="modal-title" style="color:var(--theme-warning-text);">Class-4 Laser Safety Warning</span>
      </div>
      <div class="modal-body">
        <p style="margin:0; line-height:1.45;">
          Enabling Laser Mode activates high-power optical output. Ensure wavelength-rated safety
          goggles are worn and the enclosure cover is closed before continuing.
        </p>
      </div>
      <div class="modal-footer">
        <button type="button" id="ls-cancel">Cancel</button>
        <button type="button" class="warning" id="ls-confirm">I Confirm — Enable Laser</button>
      </div>
    </div>
  `;

  root.appendChild(backdrop);
  const close = () => backdrop.remove();
  backdrop.querySelector('#ls-cancel').onclick = close;
  backdrop.querySelector('#ls-confirm').onclick = async () => {
    try {
      await onConfirm();
      close();
    } catch (err) {
      showToast(err.message, 'error');
    }
  };
}
