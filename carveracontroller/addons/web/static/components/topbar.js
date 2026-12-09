/**
 * Top Bar: 10 interactive status/DRO/control tiles mirroring makera.kv Top Bar
 * plus contextual dropdown popovers.
 */

import { apiGet, apiPost, escHtml, showToast } from '/static/api.js';

const STATE_COLOR_VARS = {
  Idle: 'var(--theme-machine-idle)',
  Pause: 'var(--theme-machine-pause)',
  Run: 'var(--theme-machine-run)',
  Tool: 'var(--theme-machine-tool)',
  Hold: 'var(--theme-machine-hold)',
  Alarm: 'var(--theme-machine-alarm)',
  Home: 'var(--theme-machine-home)',
  Wait: 'var(--theme-machine-wait)',
  Disable: 'var(--theme-machine-disable)',
  Sleep: 'var(--theme-machine-sleep)',
  NotConnected: 'var(--theme-machine-not-connected)',
};

export function initTopBar(ctx) {
  const root = document.getElementById('topbar');
  if (!root) return;

  root.innerHTML = `
    <button type="button" class="top-tile status-tile" data-tile="status" title="Connection & Machine Status">
      <div class="tile-head"><span>STATUS</span><img class="tile-icon" id="tb-conn-icon" src="/assets/data/status.png" alt="" /></div>
      <div class="tile-main" id="tb-state">NotConnected</div>
      <div class="tile-sub" id="tb-conn-sub">Disconnected</div>
    </button>

    <button type="button" class="top-tile dro-x" data-tile="x" title="X Work Coordinate">
      <div class="tile-head"><span class="dro-axis-label">X</span><span id="tb-mx">M 0.00</span></div>
      <div class="tile-main" id="tb-wx">0.000</div>
      <div class="tile-sub">WCO / Zero / Goto</div>
    </button>

    <button type="button" class="top-tile dro-y" data-tile="y" title="Y Work Coordinate">
      <div class="tile-head"><span class="dro-axis-label">Y</span><span id="tb-my">M 0.00</span></div>
      <div class="tile-main" id="tb-wy">0.000</div>
      <div class="tile-sub">WCO / Zero / Goto</div>
    </button>

    <button type="button" class="top-tile dro-z" data-tile="z" title="Z Work Coordinate">
      <div class="tile-head"><span class="dro-axis-label">Z</span><span id="tb-mz">M 0.00</span></div>
      <div class="tile-main" id="tb-wz">0.000</div>
      <div class="tile-sub">WCO / Zero / Goto</div>
    </button>

    <button type="button" class="top-tile dro-a" data-tile="a" title="A Rotary Coordinate">
      <div class="tile-head"><span class="dro-axis-label">A</span><span id="tb-ma">M 0.00</span></div>
      <div class="tile-main" id="tb-wa">0.000</div>
      <div class="tile-sub">Rotate / Shrink A</div>
    </button>

    <button type="button" class="top-tile" data-tile="wcs" title="Active Work Coordinate System & Rotation">
      <div class="tile-head"><span>WCS</span><img class="tile-icon" src="/assets/data/coord.png" alt="" /></div>
      <div class="tile-main" id="tb-wcs">G54</div>
      <div class="tile-sub" id="tb-rot">Rot: 0.0°</div>
    </button>

    <button type="button" class="top-tile" data-tile="feed" title="Feed Rate & Override">
      <div class="tile-head"><span>FEED</span><img class="tile-icon" src="/assets/data/feed.png" alt="" /></div>
      <div class="tile-main" id="tb-feed">0 mm/m</div>
      <div class="tile-sub" id="tb-feed-ov">Override: 100%</div>
    </button>

    <button type="button" class="top-tile" data-tile="spindle" title="Spindle, Vacuum & Peripherals">
      <div class="tile-head"><span>SPINDLE</span><img class="tile-icon" src="/assets/data/spindle.png" alt="" /></div>
      <div class="tile-main" id="tb-rpm">0 RPM</div>
      <div class="tile-sub" id="tb-spindle-sub">Ov: 100% • Vac Off</div>
    </button>

    <button type="button" class="top-tile" data-tile="tool" title="Tool / ATC / Laser Mode">
      <div class="tile-head"><span id="tb-tool-head">TOOL</span><img class="tile-icon" id="tb-tool-icon" src="/assets/data/tool.png" alt="" /></div>
      <div class="tile-main" id="tb-tool">No Tool</div>
      <div class="tile-sub" id="tb-tool-sub">TLO: 0.000</div>
    </button>

    <button type="button" class="top-tile" data-tile="menu" title="Menu: WCS, Diagnostics, Probing, View-Only">
      <div class="tile-head"><span>MENU</span><img class="tile-icon" src="/assets/data/list.png" alt="" /></div>
      <div class="tile-main" id="tb-model">Controls</div>
      <div class="tile-sub" id="tb-fw">Tools &amp; Status</div>
    </button>
  `;

  root.querySelectorAll('.top-tile').forEach((btn) => {
    btn.addEventListener('click', () => openTilePopover(ctx, btn, btn.dataset.tile));
  });

  const render = (st) => {
    if (!st) return;
    const stateTile = root.querySelector('[data-tile="status"]');
    if (stateTile) {
      stateTile.style.background = STATE_COLOR_VARS[st.state] || STATE_COLOR_VARS.NotConnected;
    }
    const connIcon = document.getElementById('tb-conn-icon');
    if (connIcon) {
      connIcon.src = st.connected ? '/assets/data/connected.png' : '/assets/data/status.png';
    }
    setText('tb-state', st.state || 'NotConnected');
    setText(
      'tb-conn-sub',
      st.connected ? `${st.connection_type || 'Link'} ${st.connection_address || ''}`.trim() : 'Disconnected',
    );

    setText('tb-wx', fmt(st.wx, 3));
    setText('tb-mx', `M ${fmt(st.mx, 2)}`);
    setText('tb-wy', fmt(st.wy, 3));
    setText('tb-my', `M ${fmt(st.my, 2)}`);
    setText('tb-wz', fmt(st.wz, 3));
    setText('tb-mz', `M ${fmt(st.mz, 2)}`);
    setText('tb-wa', fmt(st.wa, 3));
    setText('tb-ma', `M ${fmt(st.ma, 2)}`);

    const desc = st.wcs_descriptions?.[st.wcs_name] || '';
    setText('tb-wcs', desc && desc !== st.wcs_name ? `${st.wcs_name} (${desc})` : st.wcs_name || 'G54');
    setText('tb-rot', st.can_rotate_wcs ? `Rot: ${fmt(st.rotation_angle, 2)}°` : `Delta: ${fmt(st.max_delta, 3)}`);

    setText('tb-feed', `${Math.round(st.curfeed || 0)} mm/m`);
    setText('tb-feed-ov', `Ov: ${st.OvFeed ?? 100}% • T ${Math.round(st.tarfeed || 0)}`);

    if (st.lasering) {
      setText('tb-rpm', `Laser ${Math.round(st.laserpower || 0)}%`);
      setText('tb-spindle-sub', `Scale ${st.laserscale ?? 100}% • ${st.laserstate ? 'ON' : 'OFF'}`);
    } else {
      setText('tb-rpm', `${Math.round(st.curspindle || 0)} RPM`);
      const temp = Number(st.spindletemp || 0) > 0 ? `${fmt(st.spindletemp, 1)}°C` : `Ov ${st.OvSpindle ?? 100}%`;
      const vac = st.sw_vacuum ? 'Vac ON' : st.vacuummode ? 'AutoVac' : 'Vac Off';
      setText('tb-spindle-sub', `${temp} • ${vac}`);
    }

    const tNum = Number(st.tool ?? -1);
    setText('tb-tool', tNum === 0 ? 'Probe (0)' : tNum > 0 ? `Tool T${tNum}` : 'No Tool');
    setText('tb-tool-sub', `TLO ${fmt(st.tlo, 3)}${st.wpvoltage ? ` • WP ${fmt(st.wpvoltage, 1)}V` : ''}`);
    const tIcon = document.getElementById('tb-tool-icon');
    if (tIcon) tIcon.src = st.lasering ? '/assets/data/laser.png' : '/assets/data/tool.png';

    setText('tb-model', st.model ? `${st.model}` : 'Menu');
    setText('tb-fw', st.fw_version ? `FW ${st.fw_version}` : 'WCS • Diag • Probing');
  };

  ctx.hub.on('state', render);
}

function setText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

function fmt(val, dec = 2) {
  const n = Number(val ?? 0);
  return Number.isFinite(n) ? n.toFixed(dec) : (0).toFixed(dec);
}

function positionPopover(anchorEl, popEl) {
  const rect = anchorEl.getBoundingClientRect();
  popEl.classList.remove('hidden');
  document.getElementById('popover-backdrop')?.classList.remove('hidden');

  const popRect = popEl.getBoundingClientRect();
  let left = rect.left;
  if (left + popRect.width > window.innerWidth - 8) {
    left = Math.max(8, window.innerWidth - popRect.width - 8);
  }
  const top = Math.min(rect.bottom + 6, window.innerHeight - popRect.height - 8);
  popEl.style.left = `${Math.max(8, left)}px`;
  popEl.style.top = `${Math.max(8, top)}px`;
}

function openTilePopover(ctx, anchorEl, tile) {
  const pop = document.getElementById('popover-root');
  if (!pop) return;
  const st = ctx.state || {};
  pop.innerHTML = '';

  const run = async (fn, closeAfter = false) => {
    try {
      await fn();
      if (closeAfter) ctx.closePopover();
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  if (tile === 'status') {
    pop.innerHTML = `
      <strong>Machine Connection</strong>
      <div class="tile-sub">${escHtml(st.connected ? `Connected via ${st.connection_type} (${st.connection_address})` : 'Not Connected')}</div>
      <div class="grid-2" data-requires-control="true">
        <button type="button" id="pop-scan-wifi">Scan Wi-Fi</button>
        <button type="button" id="pop-list-usb">Scan USB</button>
      </div>
      <div id="pop-scan-results" class="row-list"></div>
      <div class="grid-2" data-requires-control="true">
        <input type="text" id="pop-wifi-ip" placeholder="Machine IP" value="${escHtml(st.past_machine_addr || '')}" />
        <button type="button" class="primary" id="pop-wifi-conn">Connect IP</button>
      </div>
      <div class="grid-2" data-requires-control="true">
        <button type="button" id="pop-reconnect">Reconnect Last</button>
        <button type="button" class="danger" id="pop-disconnect">Disconnect</button>
      </div>
    `;
    pop.querySelector('#pop-wifi-conn').onclick = () =>
      run(() => apiPost('/api/connection/wifi', { address: pop.querySelector('#pop-wifi-ip').value }), true);
    pop.querySelector('#pop-reconnect').onclick = () => run(() => apiPost('/api/connection/reconnect', {}), true);
    pop.querySelector('#pop-disconnect').onclick = () => run(() => apiPost('/api/connection/disconnect', {}), true);
    pop.querySelector('#pop-list-usb').onclick = () =>
      run(async () => {
        const res = await apiGet('/api/connection/usb-ports');
        const box = pop.querySelector('#pop-scan-results');
        box.innerHTML = '';
        if (!res.ports?.length) {
          box.innerHTML = '<div class="tile-sub">No USB serial ports detected.</div>';
          return;
        }
        for (const p of res.ports) {
          const b = document.createElement('button');
          b.type = 'button';
          b.textContent = `${p.label || p.device_path}`;
          b.onclick = () => run(() => apiPost('/api/connection/usb', { device: p.device_path }), true);
          box.appendChild(b);
        }
      });
    pop.querySelector('#pop-scan-wifi').onclick = () =>
      run(async () => {
        const box = pop.querySelector('#pop-scan-results');
        box.innerHTML = '<div class="tile-sub">Scanning LAN for Carvera machines...</div>';
        const res = await apiGet('/api/connection/wifi-scan');
        box.innerHTML = '';
        if (!res.machines?.length) {
          box.innerHTML = '<div class="tile-sub">No Carvera Wi-Fi machines found.</div>';
          return;
        }
        for (const m of res.machines) {
          const addr = typeof m === 'string' ? m : m.ip || m.addr || '';
          const name = typeof m === 'string' ? m : `${m.machine || m.name || 'Carvera'} (${addr})`;
          const b = document.createElement('button');
          b.type = 'button';
          b.textContent = name;
          b.onclick = () => run(() => apiPost('/api/connection/wifi', { address: addr }), true);
          box.appendChild(b);
        }
      });
  } else if (tile === 'x' || tile === 'y' || tile === 'z') {
    const axisU = tile.toUpperCase();
    const curW = st[`w${tile}`] ?? 0;
    const curM = st[`m${tile}`] ?? 0;
    const wco = st[`wco${tile}`] ?? 0;
    pop.innerHTML = `
      <strong>${axisU} Axis Position</strong>
      <div class="tile-sub">Work: ${fmt(curW, 3)} | Machine: ${fmt(curM, 3)} | WCO: ${fmt(wco, 3)}</div>
      <div class="grid-2" data-requires-control="true">
        <button type="button" class="primary" id="pop-zero-axis">Zero ${axisU} (G10)</button>
        <button type="button" id="pop-goto-zero">Go to ${axisU}0</button>
      </div>
      <div class="grid-2" data-requires-control="true">
        <input type="number" step="0.01" id="pop-wcs-val" value="0" placeholder="Set ${axisU} WCS" />
        <button type="button" id="pop-set-axis">Set ${axisU} Value</button>
      </div>
      <div class="grid-2" data-requires-control="true">
        <input type="number" step="0.01" id="pop-goto-val" value="${fmt(curW, 2)}" placeholder="Move to ${axisU}" />
        <button type="button" id="pop-move-axis">Move ${axisU}</button>
      </div>
    `;
    pop.querySelector('#pop-zero-axis').onclick = () =>
      run(() => apiPost('/api/machine/wcs-action', { action: 'set', [tile]: 0 }), true);
    pop.querySelector('#pop-goto-zero').onclick = () =>
      run(() => apiPost('/api/machine/goto-axis', { [tile]: 0 }), true);
    pop.querySelector('#pop-set-axis').onclick = () => {
      const val = parseFloat(pop.querySelector('#pop-wcs-val').value);
      run(() => apiPost('/api/machine/wcs-action', { action: 'set', [tile]: val }), true);
    };
    pop.querySelector('#pop-move-axis').onclick = () => {
      const val = parseFloat(pop.querySelector('#pop-goto-val').value);
      run(() => apiPost('/api/machine/goto-axis', { [tile]: val }), true);
    };
  } else if (tile === 'a') {
    pop.innerHTML = `
      <strong>A Rotary Axis</strong>
      <div class="tile-sub">Work A: ${fmt(st.wa, 3)}° | Machine A: ${fmt(st.ma, 3)}°</div>
      <div class="grid-2" data-requires-control="true">
        <button type="button" class="primary" id="pop-zero-a">Zero A</button>
        <button type="button" id="pop-shrink-a">Shrink A</button>
      </div>
      <div class="grid-2" data-requires-control="true">
        <input type="number" step="1" id="pop-rapid-a-val" value="0" />
        <button type="button" id="pop-rapid-a">Rapid Move A</button>
      </div>
      <div class="grid-2" data-requires-control="true">
        <input type="number" step="1" id="pop-set-a-val" value="0" />
        <button type="button" id="pop-set-a">Set A Offset</button>
      </div>
    `;
    pop.querySelector('#pop-zero-a').onclick = () =>
      run(() => apiPost('/api/machine/wcs-action', { action: 'set_a', a: 0 }), true);
    pop.querySelector('#pop-shrink-a').onclick = () =>
      run(() => apiPost('/api/machine/wcs-action', { action: 'shrink_a' }), true);
    pop.querySelector('#pop-rapid-a').onclick = () => {
      const a = parseFloat(pop.querySelector('#pop-rapid-a-val').value);
      run(() => apiPost('/api/machine/wcs-action', { action: 'rapid_move_a', a }), true);
    };
    pop.querySelector('#pop-set-a').onclick = () => {
      const a = parseFloat(pop.querySelector('#pop-set-a-val').value);
      run(() => apiPost('/api/machine/wcs-action', { action: 'set_a', a }), true);
    };
  } else if (tile === 'wcs') {
    const names = st.wcs_names || ['G54', 'G55', 'G56', 'G57', 'G58', 'G59'];
    pop.innerHTML = `
      <strong>Work Coordinate System</strong>
      <div class="grid-2" id="pop-wcs-list" data-requires-control="true"></div>
      <div class="grid-2" data-requires-control="true">
        <input type="number" step="0.1" id="pop-rot-angle" value="${fmt(st.rotation_angle, 2)}" />
        <button type="button" id="pop-set-rot" ${st.can_rotate_wcs ? '' : 'disabled'}>Set Rotation°</button>
      </div>
      <div class="grid-2" data-requires-control="true">
        <button type="button" id="pop-clr-rot" ${st.can_rotate_wcs ? '' : 'disabled'}>Clear Rotation</button>
        <button type="button" id="pop-clr-lvl">Clear Auto-Level</button>
      </div>
      <button type="button" class="primary" id="pop-open-wcs">Open WCS Settings...</button>
    `;
    const listBox = pop.querySelector('#pop-wcs-list');
    for (const w of names) {
      const b = document.createElement('button');
      b.type = 'button';
      if (w === st.wcs_name) b.className = 'primary';
      b.textContent = w;
      b.onclick = () => run(() => apiPost('/api/wcs/activate', { wcs: w }), true);
      listBox.appendChild(b);
    }
    pop.querySelector('#pop-set-rot').onclick = () => {
      const angle = parseFloat(pop.querySelector('#pop-rot-angle').value);
      run(() => apiPost('/api/machine/wcs-action', { action: 'set_rotation', angle }), true);
    };
    pop.querySelector('#pop-clr-rot').onclick = () =>
      run(() => apiPost('/api/machine/wcs-action', { action: 'clear_rotation' }), true);
    pop.querySelector('#pop-clr-lvl').onclick = () =>
      run(() => apiPost('/api/machine/wcs-action', { action: 'clear_autolevel' }), true);
    pop.querySelector('#pop-open-wcs').onclick = () => {
      ctx.closePopover();
      ctx.actions.openWcs();
    };
  } else if (tile === 'feed') {
    const ov = st.OvFeed ?? 100;
    pop.innerHTML = `
      <strong>Feed Rate Override (<span id="pop-fov-val">${ov}%</span>)</strong>
      <input type="range" min="10" max="300" step="5" value="${ov}" id="pop-fov-slider" data-requires-control="true" />
      <div class="grid-2" data-requires-control="true">
        <button type="button" data-fov="50">50%</button>
        <button type="button" data-fov="100">100% Reset</button>
        <button type="button" data-fov="125">125%</button>
        <button type="button" data-fov="150">150%</button>
      </div>
    `;
    const slider = pop.querySelector('#pop-fov-slider');
    slider.oninput = () => {
      pop.querySelector('#pop-fov-val').textContent = `${slider.value}%`;
    };
    slider.onchange = () => run(() => apiPost('/api/machine/override', { kind: 'feed', value: Number(slider.value) }));
    pop.querySelectorAll('[data-fov]').forEach((b) => {
      b.onclick = () =>
        run(() => apiPost('/api/machine/override', { kind: 'feed', value: Number(b.dataset.fov) }), true);
    });
  } else if (tile === 'spindle') {
    const sov = st.OvSpindle ?? 100;
    pop.innerHTML = `
      <strong>Spindle, Vacuum &amp; Peripherals</strong>
      <div class="grid-2" data-requires-control="true">
        <input type="number" id="pop-rpm" value="${Math.round(st.tarspindle || 8000)}" step="500" />
        <button type="button" class="${st.sw_spindle ? 'danger' : 'primary'}" id="pop-spindle-tog">
          ${st.sw_spindle ? 'Stop Spindle' : 'Start Spindle'}
        </button>
      </div>
      <div data-requires-control="true">
        <div class="tile-sub">Spindle Override: <span id="pop-sov-val">${sov}%</span></div>
        <input type="range" min="10" max="300" step="5" value="${sov}" id="pop-sov-slider" style="width:100%" />
      </div>
      <div class="grid-2" data-requires-control="true">
        <button type="button" id="pop-vac-mode" class="${st.vacuummode ? 'active-toggle' : ''}">Auto Vacuum: ${st.vacuummode ? 'ON' : 'OFF'}</button>
        <button type="button" id="pop-fan-tog" class="${st.sl_spindlefan ? 'active-toggle' : ''}">Fan: ${st.sl_spindlefan || 0}%</button>
        <button type="button" id="pop-extout" class="${st.extoutmode ? 'active-toggle' : ''}">Auto ExtOut: ${st.extoutmode ? 'ON' : 'OFF'}</button>
        <button type="button" id="pop-autoblow" class="${st.autoblowmode ? 'active-toggle' : ''}">Auto Blow: ${st.autoblowmode ? 'ON' : 'OFF'}</button>
        <button type="button" id="pop-bedclean" class="${st.autobedcleanmode ? 'active-toggle' : ''}">Bed Clean: ${st.autobedcleanmode ? 'ON' : 'OFF'}</button>
        <button type="button" id="pop-ionizer" class="${st.ionizermode ? 'active-toggle' : ''}">Ionizer: ${st.ionizermode ? 'ON' : 'OFF'}</button>
      </div>
    `;
    pop.querySelector('#pop-spindle-tog').onclick = () =>
      run(
        () =>
          apiPost('/api/machine/peripheral', {
            name: 'spindle_switch',
            value: { active: !st.sw_spindle, rpm: Number(pop.querySelector('#pop-rpm').value) },
          }),
        true,
      );
    const sovSlider = pop.querySelector('#pop-sov-slider');
    sovSlider.oninput = () => (pop.querySelector('#pop-sov-val').textContent = `${sovSlider.value}%`);
    sovSlider.onchange = () =>
      run(() => apiPost('/api/machine/override', { kind: 'spindle', value: Number(sovSlider.value) }));
    pop.querySelector('#pop-vac-mode').onclick = () =>
      run(() => apiPost('/api/machine/peripheral', { name: 'vacuum_mode', value: !st.vacuummode }), true);
    pop.querySelector('#pop-fan-tog').onclick = () =>
      run(() => apiPost('/api/machine/peripheral', { name: 'spindle_fan', value: st.sl_spindlefan ? 0 : 100 }), true);
    pop.querySelector('#pop-extout').onclick = () =>
      run(() => apiPost('/api/machine/peripheral', { name: 'extout_mode', value: !st.extoutmode }), true);
    pop.querySelector('#pop-autoblow').onclick = () =>
      run(() => apiPost('/api/machine/peripheral', { name: 'autoblow_mode', value: !st.autoblowmode }), true);
    pop.querySelector('#pop-bedclean').onclick = () =>
      run(() => apiPost('/api/machine/peripheral', { name: 'autobedclean_mode', value: !st.autobedcleanmode }), true);
    pop.querySelector('#pop-ionizer').onclick = () =>
      run(() => apiPost('/api/machine/peripheral', { name: 'ionizer_mode', value: !st.ionizermode }), true);
  } else if (tile === 'tool') {
    pop.innerHTML = `
      <strong>Tool / ATC &amp; Laser Mode</strong>
      <div class="grid-2" data-requires-control="true">
        <input type="text" id="pop-tool-id" value="1" placeholder="Tool # or probe" />
        <button type="button" class="primary" id="pop-tool-chg">Change Tool (M6)</button>
      </div>
      <div class="grid-2" data-requires-control="true">
        <button type="button" id="pop-tool-set">Set Tool Number</button>
        <button type="button" id="pop-tool-drop">Drop Tool</button>
        <button type="button" id="pop-tool-cal">Calibrate TLO</button>
        <button type="button" id="pop-tool-pair">Pair Wireless Probe</button>
        <button type="button" id="pop-clamp">Clamp Collet</button>
        <button type="button" id="pop-unclamp">Unclamp Collet</button>
      </div>
      <div data-requires-control="true" style="border-top:1px solid var(--theme-border); padding-top:8px;">
        <button type="button" class="${st.lasering ? 'warning' : ''}" id="pop-laser-tog" style="width:100%">
          ${st.lasering ? 'Disable Laser Mode' : 'Enable Laser Mode...'}
        </button>
      </div>
      ${
        st.lasering
          ? `<div class="grid-2" data-requires-control="true">
               <button type="button" id="pop-laser-test" class="${st.lasertesting ? 'danger' : ''}">${st.lasertesting ? 'Stop Test Fire' : 'Laser Test'}</button>
               <button type="button" id="pop-laser-scale">Scale 100%</button>
             </div>`
          : ''
      }
    `;
    const getT = () => pop.querySelector('#pop-tool-id').value.trim();
    pop.querySelector('#pop-tool-chg').onclick = () =>
      run(() => apiPost('/api/machine/tool', { action: 'change', tool: getT() }), true);
    pop.querySelector('#pop-tool-set').onclick = () =>
      run(() => apiPost('/api/machine/tool', { action: 'set', tool: getT() }), true);
    pop.querySelector('#pop-tool-drop').onclick = () =>
      run(() => apiPost('/api/machine/tool', { action: 'drop' }), true);
    pop.querySelector('#pop-tool-cal').onclick = () =>
      run(() => apiPost('/api/machine/tool', { action: 'calibrate' }), true);
    pop.querySelector('#pop-tool-pair').onclick = () =>
      run(() => apiPost('/api/machine/tool', { action: 'pair_wp' }), true);
    pop.querySelector('#pop-clamp').onclick = () =>
      run(() => apiPost('/api/machine/tool', { action: 'clamp' }), true);
    pop.querySelector('#pop-unclamp').onclick = () =>
      run(() => apiPost('/api/machine/tool', { action: 'unclamp' }), true);
    pop.querySelector('#pop-laser-tog').onclick = () => {
      if (st.lasering) {
        run(() => apiPost('/api/machine/peripheral', { name: 'laser_mode', value: false, confirmed: true }), true);
      } else {
        ctx.closePopover();
        ctx.actions.openLaserSafety(async () => {
          await apiPost('/api/machine/peripheral', { name: 'laser_mode', value: true, confirmed: true });
        });
      }
    };
    const testBtn = pop.querySelector('#pop-laser-test');
    if (testBtn) {
      testBtn.onclick = () =>
        run(() => apiPost('/api/machine/peripheral', { name: 'laser_test', value: !st.lasertesting }), true);
    }
    const scaleBtn = pop.querySelector('#pop-laser-scale');
    if (scaleBtn) {
      scaleBtn.onclick = () => run(() => apiPost('/api/machine/override', { kind: 'laser', value: 100 }), true);
    }
  } else if (tile === 'menu') {
    pop.innerHTML = `
      <strong>Web Controller Menu</strong>
      <button type="button" id="pop-m-wcs">WCS Settings...</button>
      <button type="button" id="pop-m-diag">Live Diagnostics...</button>
      <button type="button" id="pop-m-probe">3D Touch Probing...</button>
      <button type="button" id="pop-m-files">File Manager...</button>
      <button type="button" id="pop-m-config">Config &amp; Run...</button>
      <button type="button" id="pop-m-viewonly" class="${ctx.viewOnly ? 'warning' : ''}">
        ${ctx.viewOnly ? 'Disable View-Only Lock' : 'Enable View-Only Lock'}
      </button>
      <button type="button" id="pop-m-logout">Log Out / Lock PIN</button>
    `;
    pop.querySelector('#pop-m-wcs').onclick = () => { ctx.closePopover(); ctx.actions.openWcs(); };
    pop.querySelector('#pop-m-diag').onclick = () => { ctx.closePopover(); ctx.actions.openDiagnose(); };
    pop.querySelector('#pop-m-probe').onclick = () => { ctx.closePopover(); ctx.actions.openProbing(); };
    pop.querySelector('#pop-m-files').onclick = () => { ctx.closePopover(); ctx.actions.openFiles(); };
    pop.querySelector('#pop-m-config').onclick = () => { ctx.closePopover(); ctx.actions.openConfigRun(); };
    pop.querySelector('#pop-m-viewonly').onclick = () => { ctx.closePopover(); ctx.actions.toggleViewOnly(); };
    pop.querySelector('#pop-m-logout').onclick = () => { ctx.closePopover(); ctx.actions.logout(); };
  }

  positionPopover(anchorEl, pop);
}
