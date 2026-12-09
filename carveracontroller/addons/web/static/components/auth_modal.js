/**
 * PIN Authentication Modal shown when web_pin is configured in Desktop Settings.
 */

import { apiPost } from '/static/api.js';

export function showAuthModal(onSuccess) {
  const root = document.getElementById('safety-modal-root') || document.getElementById('modal-root');
  if (!root) return;

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-dialog small" role="dialog" aria-modal="true">
      <div class="modal-header">
        <span class="modal-title">Carvera Web Mode Login</span>
      </div>
      <form id="auth-form">
        <div class="modal-body">
          <div style="color:var(--theme-text-secondary);">Enter the configured Web Access PIN to continue (or scan the QR code in the desktop app).</div>
          <input type="password" id="auth-pin" placeholder="Access PIN" autocomplete="current-password" autofocus required />
          <div id="auth-err" style="color:var(--theme-danger-text); font-size:12px; min-height:16px;"></div>
        </div>
        <div class="modal-footer">
          <button type="submit" class="primary" style="width:100%;">Unlock Web Controller</button>
        </div>
      </form>
    </div>
  `;

  root.appendChild(backdrop);
  const pinInput = backdrop.querySelector('#auth-pin');
  const errBox = backdrop.querySelector('#auth-err');
  window.setTimeout(() => pinInput?.focus(), 40);

  backdrop.querySelector('#auth-form').onsubmit = async (ev) => {
    ev.preventDefault();
    errBox.textContent = '';
    try {
      await apiPost('/api/auth/login', { pin: pinInput.value });
      backdrop.remove();
      if (onSuccess) onSuccess();
    } catch (err) {
      errBox.textContent = err.message || 'Invalid PIN';
      pinInput.select();
    }
  };
}
