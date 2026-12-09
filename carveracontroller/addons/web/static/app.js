/**
 * Web Mode SPA entrypoint: bootstraps auth, WebSocket sync, dynamic theme
 * CSS tokens, View-Only safety lock, keyboard jogging, and workspace components.
 */

import { apiGet, apiPost, onAuthRequired, showToast } from '/static/api.js';
import { WebHubClient } from '/static/ws.js';
import { initTopBar } from '/static/components/topbar.js';
import { initControlView } from '/static/components/control.js';
import { initBottomBar } from '/static/components/bottombar.js';
import { initViewer3D } from '/static/components/viewer3d.js';
import { initGCodeAndMdiView } from '/static/components/gcode_view.js';
import { openFilesModal } from '/static/components/files_modal.js';
import { openConfigRunModal } from '/static/components/config_run_modal.js';
import { openProbingModal } from '/static/components/probing_modal.js';
import { openWcsModal } from '/static/components/wcs_modal.js';
import { openDiagnoseModal } from '/static/components/diagnose_modal.js';
import { initSafetyModals, openLaserSafetyModal } from '/static/components/safety_modals.js';
import { showAuthModal } from '/static/components/auth_modal.js';

const VIEW_ONLY_KEY = 'carvera_web_view_only';

const ctx = {
  hub: new WebHubClient(),
  state: {},
  viewOnly: window.localStorage.getItem(VIEW_ONLY_KEY) === '1',
  keyboardJogEnabled: false,
  activeView: 'control',
  actions: {},
};

function applyThemeTokens(theme) {
  if (!theme || typeof theme !== 'object') return;
  const rootStyle = document.documentElement.style;
  for (const [key, value] of Object.entries(theme)) {
    if (key === 'name' || key === 'tool_colors' || typeof value !== 'string' || !value) {
      continue;
    }
    const cssVar = `--theme-${key.replace(/_/g, '-')}`;
    rootStyle.setProperty(cssVar, value);
  }
}

function setViewOnly(enabled) {
  ctx.viewOnly = Boolean(enabled);
  window.localStorage.setItem(VIEW_ONLY_KEY, ctx.viewOnly ? '1' : '0');
  document.body.classList.toggle('view-only', ctx.viewOnly);
  const pill = document.getElementById('view-only-pill');
  if (pill) {
    pill.classList.toggle('hidden', !ctx.viewOnly);
  }
  if (ctx.viewOnly) {
    ctx.hub.stopContinuousJog();
  }
  ctx.hub._emit('view_only', ctx.viewOnly);
}

function switchView(viewName) {
  ctx.activeView = viewName;
  for (const btn of document.querySelectorAll('#view-tabs .view-tab')) {
    btn.classList.toggle('active', btn.dataset.view === viewName);
  }
  for (const sec of document.querySelectorAll('.workspace-view')) {
    sec.classList.toggle('active', sec.id === `view-${viewName}`);
  }
  ctx.hub._emit('view_change', viewName);
}

function setupPopoverBackdrop() {
  const backdrop = document.getElementById('popover-backdrop');
  const popRoot = document.getElementById('popover-root');
  ctx.closePopover = () => {
    backdrop?.classList.add('hidden');
    if (popRoot) {
      popRoot.classList.add('hidden');
      popRoot.innerHTML = '';
    }
  };
  backdrop?.addEventListener('click', () => ctx.closePopover());
  window.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      ctx.closePopover();
    }
  });
}

function setupKeyboardJogging() {
  const pressedKeys = new Set();
  const mapKeyToAxisDir = (key) => {
    const invY = Boolean(ctx.state?.invert_y_axis_jogging);
    switch (key) {
      case 'ArrowLeft': return 'X-';
      case 'ArrowRight': return 'X+';
      case 'ArrowUp': return invY ? 'Y+' : 'Y-';
      case 'ArrowDown': return invY ? 'Y-' : 'Y+';
      case 'PageUp': return 'Z+';
      case 'PageDown': return 'Z-';
      case '[': return 'A-';
      case ']': return 'A+';
      default: return null;
    }
  };

  window.addEventListener('keydown', (ev) => {
    if (!ctx.keyboardJogEnabled || ctx.viewOnly || !ctx.state?.jog_controls_enabled) return;
    const tag = (ev.target?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    const axisDir = mapKeyToAxisDir(ev.key);
    if (!axisDir) return;
    ev.preventDefault();
    if (ctx.state?.jog_mode === 'continuous') {
      if (!pressedKeys.has(ev.key)) {
        pressedKeys.add(ev.key);
        const dirCmd = axisDir[1] === '-' ? `${axisDir[0]}-` : axisDir[0];
        ctx.hub.startContinuousJog(dirCmd);
      }
    } else if (!ev.repeat) {
      const axis = axisDir[0];
      const sign = axisDir[1] === '-' ? '-' : '';
      const step = axis === 'Z' ? (ctx.state.jog_step_z || '1') : axis === 'A' ? (ctx.state.jog_step_a || '90') : (ctx.state.jog_step_xy || '10');
      ctx.hub.stepJog(`${axis}${sign}${step}`);
    }
  });

  window.addEventListener('keyup', (ev) => {
    if (pressedKeys.delete(ev.key)) {
      ctx.hub.stopContinuousJog();
    }
  });

  const emergencyStopJog = () => {
    pressedKeys.clear();
    ctx.hub.stopContinuousJog();
  };
  window.addEventListener('blur', emergencyStopJog);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) emergencyStopJog();
  });
}

async function logout() {
  try {
    await apiPost('/api/auth/logout', {});
    ctx.hub.stop();
    showAuthModal(async () => {
      window.location.reload();
    });
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function bootstrap() {
  setupPopoverBackdrop();
  setupKeyboardJogging();
  setViewOnly(ctx.viewOnly);

  document.getElementById('view-only-pill')?.addEventListener('click', () => {
    setViewOnly(!ctx.viewOnly);
  });

  for (const btn of document.querySelectorAll('#view-tabs .view-tab')) {
    btn.addEventListener('click', () => switchView(btn.dataset.view));
  }

  ctx.actions = {
    openFiles: () => openFilesModal(ctx),
    openConfigRun: () => openConfigRunModal(ctx),
    openProbing: () => openProbingModal(ctx),
    openWcs: () => openWcsModal(ctx),
    openDiagnose: () => openDiagnoseModal(ctx),
    openLaserSafety: (onConfirm) => openLaserSafetyModal(ctx, onConfirm),
    toggleViewOnly: () => setViewOnly(!ctx.viewOnly),
    setKeyboardJog: (val) => {
      ctx.keyboardJogEnabled = Boolean(val);
      ctx.hub._emit('kb_jog', ctx.keyboardJogEnabled);
    },
    switchView,
    logout,
  };

  initTopBar(ctx);
  initControlView(ctx);
  initViewer3D(ctx);
  initGCodeAndMdiView(ctx);
  initBottomBar(ctx);
  initSafetyModals(ctx);

  ctx.hub.on('state', (nextState) => {
    ctx.state = nextState || {};
    if (nextState?.theme) {
      applyThemeTokens(nextState.theme);
    }
  });

  ctx.hub.on('connection', ({ connected }) => {
    const pill = document.getElementById('ws-link-pill');
    if (!pill) return;
    pill.classList.toggle('disconnected', !connected);
    const lbl = pill.querySelector('.link-text');
    if (lbl) lbl.textContent = connected ? 'Live Sync' : 'Reconnecting...';
  });

  let reloginOpen = false;
  onAuthRequired(() => {
    if (reloginOpen) return;
    reloginOpen = true;
    showAuthModal(() => {
      reloginOpen = false;
      ctx.hub.start();
    });
  });

  try {
    const auth = await apiGet('/api/auth/status');
    if (auth.pin_required && !auth.authenticated) {
      showAuthModal(() => {
        ctx.hub.start();
      });
      return;
    }
  } catch (err) {
    showToast(`Connection check failed: ${err.message}`, 'error');
  }

  ctx.hub.start();
}

window.addEventListener('DOMContentLoaded', bootstrap);
