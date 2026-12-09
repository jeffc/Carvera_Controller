/**
 * Persistent Bottom Job & Safety Bar: Files, Config & Run, Pause/Resume, Stop,
 * 4-stage progress telemetry, and always-active E-Stop.
 */

import { apiPost, formatDuration, showToast } from '/static/api.js';

export function initBottomBar(ctx) {
  const root = document.getElementById('bottombar');
  if (!root) return;

  root.innerHTML = `
    <button type="button" class="bottom-btn" id="bb-files">
      <img src="/assets/data/file.png" alt="" />
      <span>Files</span>
    </button>

    <button type="button" class="bottom-btn primary" id="bb-config-run" data-requires-control="true">
      <img src="/assets/data/config_start.png" alt="" />
      <span>Config &amp; Run</span>
    </button>

    <button type="button" class="bottom-btn" id="bb-pause">
      <img src="/assets/data/suspend.png" alt="" id="bb-pause-icon" />
      <span id="bb-pause-lbl">Pause</span>
    </button>

    <button type="button" class="bottom-btn" id="bb-stop">
      <img src="/assets/data/stop.png" alt="" />
      <span>Stop</span>
    </button>

    <div class="progress-stack">
      <div class="progress-meta">
        <span class="progress-filename" id="bb-filename">No File Selected</span>
        <span id="bb-time-info">0:00 / 0:00</span>
      </div>
      <div class="progress-track">
        <div class="progress-fill" id="bb-play-fill"></div>
      </div>
      <div class="substage-strip">
        <div>
          <span>Margin</span>
          <div class="substage-bar"><div id="bb-margin-fill"></div></div>
        </div>
        <div>
          <span>Z-Probe</span>
          <div class="substage-bar"><div id="bb-zprobe-fill"></div></div>
        </div>
        <div>
          <span>Level</span>
          <div class="substage-bar"><div id="bb-level-fill"></div></div>
        </div>
      </div>
    </div>

    <button type="button" class="estop-btn" id="bb-estop" title="Immediate Emergency Stop (Always Enabled)">
      E-STOP
    </button>
  `;

  document.getElementById('bb-files').onclick = () => ctx.actions.openFiles();
  document.getElementById('bb-config-run').onclick = () => ctx.actions.openConfigRun();
  document.getElementById('bb-pause').onclick = () =>
    apiPost('/api/job/pause-resume', {}).catch((err) => showToast(err.message, 'error'));
  document.getElementById('bb-stop').onclick = () => ctx.hub.abort();
  document.getElementById('bb-estop').onclick = () => ctx.hub.estop();

  ctx.hub.on('state', (st) => {
    if (!st) return;
    const isPaused = st.state === 'Pause';
    document.getElementById('bb-pause-lbl').textContent = isPaused ? 'Resume' : 'Pause';
    document.getElementById('bb-pause-icon').src = isPaused ? '/assets/data/play.png' : '/assets/data/suspend.png';
    document.getElementById('bb-pause').disabled = !st.connected || (st.state !== 'Run' && st.state !== 'Pause');
    document.getElementById('bb-stop').disabled = !st.connected;
    document.getElementById('bb-config-run').disabled = !st.selected_remote_filename;

    const remote = st.selected_remote_filename || '';
    const baseName = remote ? remote.split('/').pop() : st.selected_local_filename?.split('/').pop() || 'No File Selected';
    const pct = Math.max(0, Math.min(100, Number(st.playedpercent || 0)));
    document.getElementById('bb-filename').textContent = `${baseName}${st.playing ? ` (${pct.toFixed(1)}%)` : ''}`;

    const elapsed = formatDuration(st.playedseconds || 0);
    const totalOrRem = st.playing ? formatDuration(st.estimated_remaining_time || 0) : formatDuration(st.estimated_total_time || 0);
    document.getElementById('bb-time-info').textContent = st.playing ? `${elapsed} | -${totalOrRem}` : `Est ${totalOrRem}`;

    document.getElementById('bb-play-fill').style.width = `${pct}%`;
    document.getElementById('bb-margin-fill').style.width = `${Math.max(0, Math.min(100, Number(st.margin_progress || 0)))}%`;
    document.getElementById('bb-zprobe-fill').style.width = `${Math.max(0, Math.min(100, Number(st.zprobe_progress || 0)))}%`;
    document.getElementById('bb-level-fill').style.width = `${Math.max(0, Math.min(100, Number(st.leveling_progress || 0)))}%`;
  });
}
