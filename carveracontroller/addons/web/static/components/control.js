/**
 * Control Workspace View: XY jog pad, center machine action grid,
 * jog speed/mode/step controls, A/Z jog pad, and quick MDI console strip.
 */

import { apiPost, escHtml, showToast } from '/static/api.js';

const XY_STEPS = ['10', '1', '0.1', '0.01', '0.005'];
const Z_STEPS = ['10', '1', '0.1', '0.01', '0.005'];
const A_STEPS = ['90', '10', '1', '0.1'];

function populateSelectOptions(selectEl, values, currentVal) {
  if (!selectEl) return;
  const list = [...values];
  const cur = currentVal !== undefined && currentVal !== null ? String(currentVal) : '';
  if (cur && !list.includes(cur)) {
    list.unshift(cur);
  }
  const desired = list.join('|');
  if (selectEl.dataset.optsKey !== desired) {
    selectEl.dataset.optsKey = desired;
    selectEl.innerHTML = list.map((v) => `<option value="${escHtml(v)}">${escHtml(v)}</option>`).join('');
  }
  if (cur) {
    selectEl.value = cur;
  }
}

export function initControlView(ctx) {
  const container = document.getElementById('view-control');
  if (!container) return;

  container.innerHTML = `
    <div class="jog-pad-shell" id="xy-pad-shell">
      <div class="jog-circle-pad" id="xy-jog-pad" oncontextmenu="return false">
        <div class="jog-spacer"></div>
        <button type="button" class="jog-btn jog-axis-y" data-jog-slot="up" data-requires-control="true">
          <span class="jog-arrow">&#9650;</span>
          <span class="jog-lbl">Y-</span>
        </button>
        <div class="jog-spacer"></div>

        <button type="button" class="jog-btn jog-axis-x" data-jog-axis="X-" data-requires-control="true">
          <span class="jog-arrow">&#9664;</span>
          <span class="jog-lbl">X-</span>
        </button>
        <div class="jog-center-cell" data-requires-control="true">
          <span class="jog-step-caption">XY Step</span>
          <select id="xy-center-step" class="jog-center-select" aria-label="XY Jog Step"></select>
        </div>
        <button type="button" class="jog-btn jog-axis-x" data-jog-axis="X+" data-requires-control="true">
          <span class="jog-arrow">&#9654;</span>
          <span class="jog-lbl">X+</span>
        </button>

        <div class="jog-spacer"></div>
        <button type="button" class="jog-btn jog-axis-y" data-jog-slot="down" data-requires-control="true">
          <span class="jog-lbl">Y+</span>
          <span class="jog-arrow">&#9660;</span>
        </button>
        <div class="jog-spacer"></div>
      </div>

      <div class="jog-subrow" data-requires-control="true">
        <div class="step-strip" id="xy-step-strip"></div>
        <button type="button" class="step-chip" data-action="zero-xy" title="Zero X and Y in active WCS">Zero XY</button>
      </div>
    </div>

    <div class="center-control-col">
      <div class="action-grid" data-requires-control="true">
        <button type="button" id="ctl-unlock">Unlock</button>
        <button type="button" id="ctl-reset">Reset</button>
        <button type="button" id="ctl-home">Home</button>

        <button type="button" id="ctl-margin">Scan Margin</button>
        <button type="button" id="ctl-zprobe">Z Probe</button>
        <button type="button" id="ctl-autolevel">Auto Level</button>

        <button type="button" id="ctl-goto">Go To...</button>
        <button type="button" id="ctl-origin">Set Origin</button>
        <button type="button" class="primary" id="ctl-probing">3D Probing</button>

        <button type="button" id="ctl-light">Light</button>
        <button type="button" id="ctl-ext">Ext Control</button>
        <button type="button" id="ctl-diag">Diagnostics</button>

        <button type="button" id="ctl-macro-1">Macro 1</button>
        <button type="button" id="ctl-macro-2">Macro 2</button>
        <button type="button" id="ctl-macro-3">Macro 3</button>
      </div>

      <div class="jog-settings-box" data-requires-control="true">
        <select id="ctl-jog-speed" title="Jog Feed Speed"></select>
        <button type="button" id="ctl-jog-mode">Jog Mode: Step</button>
        <button type="button" id="ctl-kb-jog">Keyboard Jog: Off</button>
        <button type="button" id="ctl-wcs-btn">WCS Settings</button>
      </div>

      <div class="mini-mdi-box">
        <div class="mini-mdi-log" id="ctl-mini-mdi-log"></div>
        <div class="mdi-input-row" style="padding:2px 0 0 0; background:transparent; border:none;">
          <input type="text" id="ctl-mini-mdi-in" placeholder="Quick MDI (e.g. G0 X10 Y10, $H, clear)" data-requires-control="true" />
          <button type="button" class="primary" id="ctl-mini-mdi-send" data-requires-control="true">Send</button>
        </div>
      </div>
    </div>

    <div class="jog-pad-shell" id="az-pad-shell">
      <div class="jog-circle-pad az-pad" id="az-jog-pad" oncontextmenu="return false">
        <button type="button" class="jog-btn jog-axis-a" data-jog-axis="A+" data-requires-control="true">
          <span class="jog-arrow">&#9650;</span>
          <span class="jog-lbl">A+</span>
        </button>
        <button type="button" class="jog-btn jog-axis-z" data-jog-axis="Z+" data-requires-control="true">
          <span class="jog-arrow">&#9650;</span>
          <span class="jog-lbl">Z+</span>
        </button>

        <div class="jog-center-cell" data-requires-control="true">
          <span class="jog-step-caption">A Step</span>
          <select id="a-center-step" class="jog-center-select" aria-label="A Jog Step"></select>
        </div>
        <div class="jog-center-cell" data-requires-control="true">
          <span class="jog-step-caption">Z Step</span>
          <select id="z-center-step" class="jog-center-select" aria-label="Z Jog Step"></select>
        </div>

        <button type="button" class="jog-btn jog-axis-a" data-jog-axis="A-" data-requires-control="true">
          <span class="jog-lbl">A-</span>
          <span class="jog-arrow">&#9660;</span>
        </button>
        <button type="button" class="jog-btn jog-axis-z" data-jog-axis="Z-" data-requires-control="true">
          <span class="jog-lbl">Z-</span>
          <span class="jog-arrow">&#9660;</span>
        </button>
      </div>

      <div class="jog-subrow" data-requires-control="true">
        <div class="step-strip" id="z-step-strip"></div>
        <button type="button" class="step-chip" data-action="zero-z" title="Zero Z in active WCS">Z=0</button>
        <button type="button" class="step-chip" data-action="zero-a" title="Zero A in active WCS">A=0</button>
      </div>
      <div class="jog-subrow" data-requires-control="true">
        <div class="step-strip" id="a-step-strip"></div>
      </div>
    </div>
  `;

  const runAction = (promise) => promise.catch((err) => showToast(err.message, 'error'));

  const buildStepStrip = (elId, values, fieldName, prefix) => {
    const box = document.getElementById(elId);
    if (!box) return;
    box.innerHTML = '';
    for (const v of values) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'step-chip';
      b.dataset.stepVal = v;
      b.textContent = prefix ? `${prefix}${v}` : v;
      b.onclick = () => runAction(apiPost('/api/jog/steps', { [fieldName]: v }));
      box.appendChild(b);
    }
  };
  buildStepStrip('xy-step-strip', XY_STEPS, 'step_xy', '');
  buildStepStrip('z-step-strip', Z_STEPS, 'step_z', 'Z ');
  buildStepStrip('a-step-strip', A_STEPS, 'step_a', 'A ');

  const xySel = document.getElementById('xy-center-step');
  const zSel = document.getElementById('z-center-step');
  const aSel = document.getElementById('a-center-step');
  populateSelectOptions(xySel, XY_STEPS, '10');
  populateSelectOptions(zSel, Z_STEPS, '1');
  populateSelectOptions(aSel, A_STEPS, '90');
  xySel.onchange = () => runAction(apiPost('/api/jog/steps', { step_xy: xySel.value }));
  zSel.onchange = () => runAction(apiPost('/api/jog/steps', { step_z: zSel.value }));
  aSel.onchange = () => runAction(apiPost('/api/jog/steps', { step_a: aSel.value }));

  // Wire continuous + step jog pointer events
  const wireJogButton = (btn) => {
    const getAxisDir = () => {
      if (btn.dataset.jogAxis) return btn.dataset.jogAxis;
      const invY = Boolean(ctx.state?.invert_y_axis_jogging);
      if (btn.dataset.jogSlot === 'up') return invY ? 'Y+' : 'Y-';
      if (btn.dataset.jogSlot === 'down') return invY ? 'Y-' : 'Y+';
      return null;
    };

    const endHold = () => {
      btn.classList.remove('holding');
      if (ctx.state?.jog_mode === 'continuous') {
        ctx.hub.stopContinuousJog();
      }
    };

    btn.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      if (ctx.viewOnly) return;
      const axisDir = getAxisDir();
      if (!axisDir) return;
      if (btn.setPointerCapture) {
        try {
          btn.setPointerCapture(ev.pointerId);
        } catch {
          // Ignore synthetic pointer events
        }
      }
      const axis = axisDir[0];
      const sign = axisDir[1] === '-' ? '-' : '';
      if (ctx.state?.jog_mode === 'continuous') {
        btn.classList.add('holding');
        ctx.hub.startContinuousJog(`${axis}${sign}`);
      } else {
        const step =
          axis === 'Z'
            ? ctx.state.jog_step_z || '1'
            : axis === 'A'
              ? ctx.state.jog_step_a || '90'
              : ctx.state.jog_step_xy || '10';
        ctx.hub.stepJog(`${axis}${sign}${step}`);
      }
    });

    btn.addEventListener('pointerup', endHold);
    btn.addEventListener('pointercancel', endHold);
    btn.addEventListener('lostpointercapture', endHold);
  };

  container.querySelectorAll('.jog-btn[data-jog-axis], .jog-btn[data-jog-slot]').forEach(wireJogButton);

  // Quick WCS zero chips below jog pads
  container.querySelectorAll('[data-action="zero-xy"]').forEach((btn) => {
    btn.onclick = () => runAction(apiPost('/api/machine/wcs-action', { action: 'set', x: 0, y: 0 }));
  });
  container.querySelectorAll('[data-action="zero-z"]').forEach((btn) => {
    btn.onclick = () => runAction(apiPost('/api/machine/wcs-action', { action: 'set', z: 0 }));
  });
  container.querySelectorAll('[data-action="zero-a"]').forEach((btn) => {
    btn.onclick = () => runAction(apiPost('/api/machine/wcs-action', { action: 'set_a', a: 0 }));
  });

  // Center action grid buttons
  document.getElementById('ctl-unlock').onclick = () => runAction(apiPost('/api/machine/unlock', { safe_z: false }));
  document.getElementById('ctl-reset').onclick = () => runAction(apiPost('/api/machine/reset', {}));
  document.getElementById('ctl-home').onclick = () => runAction(apiPost('/api/machine/home', {}));
  document.getElementById('ctl-margin').onclick = () => runAction(apiPost('/api/machine/control', { action: 'margin' }));
  document.getElementById('ctl-zprobe').onclick = () => runAction(apiPost('/api/machine/control', { action: 'zprobe' }));
  document.getElementById('ctl-autolevel').onclick = () => runAction(apiPost('/api/machine/control', { action: 'autolevel' }));
  document.getElementById('ctl-origin').onclick = () => runAction(apiPost('/api/job/set-origin', {}));
  document.getElementById('ctl-probing').onclick = () => ctx.actions.openProbing();
  document.getElementById('ctl-wcs-btn').onclick = () => ctx.actions.openWcs();
  document.getElementById('ctl-diag').onclick = () => ctx.actions.openDiagnose();
  document.getElementById('ctl-light').onclick = () =>
    runAction(apiPost('/api/machine/peripheral', { name: 'light', value: !ctx.state?.sw_light }));
  document.getElementById('ctl-ext').onclick = () =>
    runAction(apiPost('/api/machine/peripheral', { name: 'ext_control', value: !ctx.state?.ext_control_active }));

  for (const id of [1, 2, 3]) {
    document.getElementById(`ctl-macro-${id}`).onclick = () => runAction(apiPost('/api/machine/macro', { id }));
  }

  // Go To popover menu
  document.getElementById('ctl-goto').onclick = (ev) => {
    const pop = document.getElementById('popover-root');
    if (!pop) return;
    pop.innerHTML = '<strong>Go To Target</strong>';
    const targets = ['Work Origin', 'Path Origin', 'Clearance', 'Safe Z', 'Anchor1', 'Anchor2', 'Machine Home', 'WCS Home'];
    for (const pos of targets) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = pos;
      b.onclick = () => {
        ctx.closePopover();
        runAction(apiPost('/api/machine/goto', { position: pos }));
      };
      pop.appendChild(b);
    }
    const r = ev.currentTarget.getBoundingClientRect();
    pop.classList.remove('hidden');
    document.getElementById('popover-backdrop')?.classList.remove('hidden');
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - 260))}px`;
    pop.style.top = `${Math.max(8, Math.min(r.bottom + 4, window.innerHeight - 360))}px`;
  };

  // Jog Speed / Mode / Keyboard toggle
  const speedSel = document.getElementById('ctl-jog-speed');
  speedSel.onchange = () => runAction(apiPost('/api/jog/speed', { speed: Number(speedSel.value) }));

  document.getElementById('ctl-jog-mode').onclick = () => {
    const nextMode = ctx.state?.jog_mode === 'continuous' ? 'step' : 'continuous';
    runAction(apiPost('/api/jog/mode', { mode: nextMode }));
  };

  const kbBtn = document.getElementById('ctl-kb-jog');
  kbBtn.onclick = () => ctx.actions.setKeyboardJog(!ctx.keyboardJogEnabled);
  ctx.hub.on('kb_jog', (active) => {
    kbBtn.textContent = `Keyboard Jog: ${active ? 'ON' : 'Off'}`;
    kbBtn.classList.toggle('active-toggle', Boolean(active));
  });

  // Mini MDI box
  const miniLog = document.getElementById('ctl-mini-mdi-log');
  const miniIn = document.getElementById('ctl-mini-mdi-in');
  const sendMiniMdi = () => {
    const cmd = miniIn.value.trim();
    if (!cmd) return;
    miniIn.value = '';
    runAction(apiPost('/api/mdi', { command: cmd }));
  };
  document.getElementById('ctl-mini-mdi-send').onclick = sendMiniMdi;
  miniIn.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') sendMiniMdi();
  });

  const appendMiniEntries = (entries) => {
    if (!miniLog) return;
    for (const item of entries) {
      const div = document.createElement('div');
      div.className = `mdi-line ${item.kind || 'output'}`;
      div.textContent = item.text;
      miniLog.appendChild(div);
    }
    while (miniLog.childElementCount > 120) {
      miniLog.removeChild(miniLog.firstChild);
    }
    miniLog.scrollTop = miniLog.scrollHeight;
  };
  ctx.hub.on('mdi_reset', (entries) => {
    if (miniLog) miniLog.innerHTML = '';
    appendMiniEntries(entries.slice(-80));
  });
  ctx.hub.on('mdi', appendMiniEntries);

  // Sync control panel from live state
  ctx.hub.on('state', (st) => {
    if (!st) return;
    const invY = Boolean(st.invert_y_axis_jogging);
    const upLbl = container.querySelector('[data-jog-slot="up"] .jog-lbl');
    const downLbl = container.querySelector('[data-jog-slot="down"] .jog-lbl');
    if (upLbl) upLbl.textContent = invY ? 'Y+' : 'Y-';
    if (downLbl) downLbl.textContent = invY ? 'Y-' : 'Y+';

    populateSelectOptions(xySel, XY_STEPS, st.jog_step_xy);
    populateSelectOptions(zSel, Z_STEPS, st.jog_step_z);
    populateSelectOptions(aSel, A_STEPS, st.jog_step_a);

    for (const chip of document.querySelectorAll('#xy-step-strip .step-chip')) {
      chip.classList.toggle('selected', chip.dataset.stepVal === String(st.jog_step_xy));
    }
    for (const chip of document.querySelectorAll('#z-step-strip .step-chip')) {
      chip.classList.toggle('selected', chip.dataset.stepVal === String(st.jog_step_z));
    }
    for (const chip of document.querySelectorAll('#a-step-strip .step-chip')) {
      chip.classList.toggle('selected', chip.dataset.stepVal === String(st.jog_step_a));
    }

    const jogDisabled = !st.jog_controls_enabled;
    container.querySelectorAll('.jog-btn').forEach((b) => {
      b.disabled = jogDisabled;
    });
    xySel.disabled = jogDisabled;
    zSel.disabled = jogDisabled;
    aSel.disabled = jogDisabled;

    const isIdle = st.state === 'Idle';
    const hasFile = Boolean(st.selected_remote_filename);
    document.getElementById('ctl-home').disabled = !isIdle;
    document.getElementById('ctl-origin').disabled = !isIdle;
    document.getElementById('ctl-margin').disabled = !isIdle || !hasFile;
    document.getElementById('ctl-zprobe').disabled = !isIdle || !hasFile;
    document.getElementById('ctl-autolevel').disabled = !isIdle || !hasFile || Boolean(st.has_4axis);
    document.getElementById('ctl-goto').disabled = !isIdle;
    document.getElementById('ctl-unlock').disabled = !st.connected;
    document.getElementById('ctl-reset').disabled = !st.connected;

    const lightBtn = document.getElementById('ctl-light');
    lightBtn.disabled = !st.connected;
    lightBtn.classList.toggle('active-toggle', Boolean(st.sw_light));
    const extBtn = document.getElementById('ctl-ext');
    extBtn.disabled = !st.connected;
    extBtn.classList.toggle('active-toggle', Boolean(st.ext_control_active));

    if (Array.isArray(st.macros)) {
      for (const m of st.macros) {
        const mb = document.getElementById(`ctl-macro-${m.id}`);
        if (mb) {
          mb.textContent = m.name || `Macro ${m.id}`;
          mb.disabled = !isIdle || !m.configured;
        }
      }
    }

    if (Array.isArray(st.jog_speed_choices) && speedSel.options.length !== st.jog_speed_choices.length) {
      speedSel.innerHTML = st.jog_speed_choices
        .map((c) => `<option value="${escHtml(c.value)}">${escHtml(c.label)}</option>`)
        .join('');
    }
    if (st.jog_speed !== undefined) {
      speedSel.value = String(st.jog_speed);
    }

    const modeBtn = document.getElementById('ctl-jog-mode');
    modeBtn.textContent = st.jog_mode === 'continuous' ? 'Jog Mode: Cont' : 'Jog Mode: Step';
    modeBtn.classList.toggle('active-toggle', st.jog_mode === 'continuous');
    const contSupported =
      st.can_continuous_jog !== undefined
        ? Boolean(st.can_continuous_jog)
        : Boolean(st.is_community_firmware && Number(st.fw_version_digitized || 0) >= 2000000);
    modeBtn.disabled = !st.connected || (!contSupported && st.jog_mode !== 'continuous');
  });
}
