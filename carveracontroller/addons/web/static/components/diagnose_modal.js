/**
 * Live Diagnostics Modal: subscribes to backend diagnose polling only while open
 * and displays live switch states, PWM slider levels, and limit/sensor triggers.
 */

import { apiGet, escHtml, showToast } from '/static/api.js';

const SWITCH_ITEMS = [
  ['sw_spindle', 'Spindle Switch'],
  ['sw_spindlefan', 'Spindle Fan Switch'],
  ['sw_vacuum', 'Vacuum Switch'],
  ['sw_light', 'Work Light'],
  ['sw_tool_sensor_pwr', 'Tool Sensor Power'],
  ['sw_air', 'Air Blast Switch'],
  ['sw_wp_charge_pwr', 'WP Charge Power'],
];

const SLIDER_ITEMS = [
  ['sl_spindle', 'Spindle PWM'],
  ['sl_spindlefan', 'Spindle Fan %'],
  ['sl_vacuum', 'Vacuum Power %'],
  ['sl_laser', 'Laser Scale %'],
];

const SENSOR_ITEMS = [
  ['st_x_min', 'X Min Limit'],
  ['st_x_max', 'X Max Limit'],
  ['st_y_min', 'Y Min Limit'],
  ['st_y_max', 'Y Max Limit'],
  ['st_z_max', 'Z Max Limit'],
  ['st_atc_home', 'ATC Home Sensor'],
  ['st_probe', '3D Probe Input'],
  ['st_calibrate', 'Tool Calibration Sensor'],
  ['st_cover', 'Safety Cover Sensor'],
  ['st_tool_sensor', 'Tool Presence Sensor'],
  ['st_e_stop', 'E-Stop Engaged'],
];

export function openDiagnoseModal(ctx) {
  const modalRoot = document.getElementById('modal-root');
  if (!modalRoot) return;

  const backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop';
  backdrop.innerHTML = `
    <div class="modal-dialog" role="dialog" aria-modal="true">
      <div class="modal-header">
        <span class="modal-title">Live Machine Diagnostics</span>
        <button type="button" id="dg-close">Close</button>
      </div>
      <div class="modal-body" id="dg-body">
        <div class="grid-2">
          <div class="panel-card" style="padding:10px; gap:6px;">
            <strong>Outputs &amp; Switches</strong>
            <div class="row-list" id="dg-switches"></div>
            <strong style="margin-top:8px;">Levels / Sliders</strong>
            <div class="row-list" id="dg-sliders"></div>
          </div>
          <div class="panel-card" style="padding:10px; gap:6px;">
            <strong>Limit Switches &amp; Sensors</strong>
            <div class="row-list" id="dg-sensors"></div>
          </div>
        </div>
      </div>
    </div>
  `;

  modalRoot.appendChild(backdrop);

  const renderDiag = (diag) => {
    if (!diag) return;
    const swBox = backdrop.querySelector('#dg-switches');
    const slBox = backdrop.querySelector('#dg-sliders');
    const stBox = backdrop.querySelector('#dg-sensors');

    swBox.innerHTML = SWITCH_ITEMS.map(([key, label]) => {
      const on = Boolean(Number(diag[key] || 0));
      return `<div class="file-row" style="justify-content:space-between; cursor:default;">
        <span>${escHtml(label)}</span>
        <span class="badge ${on ? 'on' : 'off'}">${on ? 'ON' : 'OFF'}</span>
      </div>`;
    }).join('');

    slBox.innerHTML = SLIDER_ITEMS.map(([key, label]) => {
      const val = Number(diag[key] ?? 0);
      return `<div class="file-row" style="justify-content:space-between; cursor:default;">
        <span>${escHtml(label)}</span>
        <span class="badge">${escHtml(val)}</span>
      </div>`;
    }).join('');

    stBox.innerHTML = SENSOR_ITEMS.map(([key, label]) => {
      const trig = Boolean(Number(diag[key] || 0));
      const badgeCls = trig ? (key === 'st_e_stop' ? 'danger' : 'warn') : 'off';
      return `<div class="file-row" style="justify-content:space-between; cursor:default;">
        <span>${escHtml(label)}</span>
        <span class="badge ${badgeCls}">${trig ? 'TRIGGERED' : 'Clear'}</span>
      </div>`;
    }).join('');
  };

  ctx.hub.setDiagnoseSubscribed(true);
  const unsub = ctx.hub.on('diagnose', renderDiag);
  const close = () => {
    unsub();
    ctx.hub.setDiagnoseSubscribed(false);
    backdrop.remove();
  };
  backdrop.querySelector('#dg-close').onclick = close;

  apiGet('/api/diagnose')
    .then(renderDiag)
    .catch((err) => showToast(`Diagnostics query failed: ${err.message}`, 'error'));
}
