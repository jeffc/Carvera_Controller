/**
 * WebSocket hub client with exponential reconnect, state-patch merging,
 * gap recovery, and continuous-jog dead-man heartbeat supervision.
 */

import { apiGet, apiPost, showToast } from '/static/api.js';

export class WebHubClient {
  constructor() {
    this.ws = null;
    this.clientId = null;
    this.connected = false;
    this.state = null;
    this.mdiHistory = [];
    this.diagnoseData = {};
    this.lastStateSeq = 0;
    this.diagnoseSubscribers = 0;

    this._shouldRun = false;
    this._reconnectAttempt = 0;
    this._reconnectTimer = null;
    this._listeners = new Map();

    // Continuous jog heartbeat loop state
    this._activeJogDir = null;
    this._jogHbTimer = null;
  }

  on(event, fn) {
    if (!this._listeners.has(event)) {
      this._listeners.set(event, new Set());
    }
    this._listeners.get(event).add(fn);
    return () => this._listeners.get(event)?.delete(fn);
  }

  _emit(event, payload) {
    const set = this._listeners.get(event);
    if (!set) return;
    for (const fn of set) {
      try {
        fn(payload);
      } catch (err) {
        console.error('Listener error for', event, err);
      }
    }
  }

  start() {
    this._shouldRun = true;
    this._connect();
  }

  stop() {
    this._shouldRun = false;
    this.stopContinuousJog();
    if (this._reconnectTimer) {
      window.clearTimeout(this._reconnectTimer);
      this._reconnectTimer = null;
    }
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }

  _connect() {
    if (!this._shouldRun) return;
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${proto}//${window.location.host}/ws`;
    const ws = new WebSocket(wsUrl);
    this.ws = ws;

    ws.onopen = () => {
      this.connected = true;
      this._reconnectAttempt = 0;
      this._emit('connection', { connected: true });
      if (this.diagnoseSubscribers > 0) {
        this.send({ type: 'subscribe_diagnose', enabled: true });
      }
    };

    ws.onmessage = (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      this._handleMessage(msg);
    };

    ws.onclose = () => {
      this.connected = false;
      this._clearJogTimerOnly();
      this._emit('connection', { connected: false });
      if (this._shouldRun) {
        const delay = Math.min(5000, 350 * Math.pow(1.6, this._reconnectAttempt++));
        this._reconnectTimer = window.setTimeout(() => this._connect(), delay);
      }
    };

    ws.onerror = () => {
      // onclose handles reconnect cleanly
    };
  }

  _handleMessage(msg) {
    const t = msg.type;
    if (t === 'hello') {
      this.clientId = msg.client_id || null;
      this.lastStateSeq = Number(msg.state_seq || 0);
      this.state = msg.state || {};
      this.mdiHistory = Array.isArray(msg.mdi_history) ? msg.mdi_history : [];
      this._emit('state', this.state);
      this._emit('mdi_reset', this.mdiHistory);
      return;
    }

    if (t === 'state') {
      this.lastStateSeq = Number(msg.state_seq || 0);
      const prevGcodeVer = this.state?.gcode_version;
      this.state = msg.data || {};
      this._emit('state', this.state);
      if (prevGcodeVer !== undefined && prevGcodeVer !== this.state.gcode_version) {
        this._emit('gcode_loaded', { gcode_version: this.state.gcode_version });
      }
      return;
    }

    if (t === 'state_patch') {
      const seq = Number(msg.state_seq || 0);
      if (this.lastStateSeq && seq !== this.lastStateSeq + 1) {
        // Recover seamlessly if a coalesced slow Wi-Fi frame skipped an intermediate patch
        this.refreshFullState();
        return;
      }
      this.lastStateSeq = seq;
      const prevGcodeVer = this.state?.gcode_version;
      this.state = { ...(this.state || {}), ...(msg.patch || {}) };
      this._emit('state', this.state);
      if (msg.patch && 'gcode_version' in msg.patch && prevGcodeVer !== this.state.gcode_version) {
        this._emit('gcode_loaded', { gcode_version: this.state.gcode_version });
      }
      return;
    }

    if (t === 'diagnose') {
      this.diagnoseData = msg.data || {};
      this._emit('diagnose', this.diagnoseData);
      return;
    }

    if (t === 'mdi') {
      const entries = msg.data?.entries || [];
      if (entries.length) {
        this.mdiHistory.push(...entries);
        if (this.mdiHistory.length > 500) {
          this.mdiHistory.splice(0, this.mdiHistory.length - 500);
        }
        this._emit('mdi', entries);
      }
      return;
    }

    if (t === 'mdi_clear') {
      this.mdiHistory = [];
      this._emit('mdi_reset', []);
      return;
    }

    if (t === 'transfer') {
      if (this.state) {
        this.state = { ...this.state, transfer: msg.data };
        this._emit('state', this.state);
      }
      return;
    }

    if (t === 'gcode_loaded') {
      this._emit('gcode_loaded', msg.data || {});
      return;
    }

    if (t === 'wcs') {
      this._emit('wcs', msg.data || {});
      return;
    }

    if (t === 'jog_watchdog_stop') {
      if (msg.client_id && msg.client_id === this.clientId) {
        this._clearJogTimerOnly();
        showToast('Continuous jog stopped (heartbeat timeout)', 'error');
      }
      return;
    }

    if (t === 'error') {
      showToast(msg.message || 'Machine error', 'error');
    }
  }

  async refreshFullState() {
    try {
      const snap = await apiGet('/api/state');
      this.state = snap;
      this._emit('state', this.state);
    } catch {
      // Ignore transient refresh failures
    }
  }

  send(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }

  setDiagnoseSubscribed(active) {
    this.diagnoseSubscribers = Math.max(0, this.diagnoseSubscribers + (active ? 1 : -1));
    this.send({ type: 'subscribe_diagnose', enabled: this.diagnoseSubscribers > 0 });
  }

  // ------------------------------------------------------------------
  // Jog & Dead-man Safety Controls
  // ------------------------------------------------------------------
  stepJog(direction, speed = null) {
    if (!this.send({ type: 'jog_step', direction, speed })) {
      apiPost('/api/jog/step', { direction, speed }).catch((err) => showToast(err.message, 'error'));
    }
  }

  startContinuousJog(direction) {
    if (this._activeJogDir === direction) return;
    this.stopContinuousJog();
    this._activeJogDir = direction;
    if (!this.send({ type: 'jog_start', direction })) {
      this._activeJogDir = null;
      showToast('WebSocket disconnected; continuous jog blocked', 'error');
      return;
    }
    this._jogHbTimer = window.setInterval(() => {
      if (!this.send({ type: 'jog_heartbeat' })) {
        this.stopContinuousJog();
      }
    }, 120);
  }

  stopContinuousJog() {
    const hadActive = this._activeJogDir !== null;
    this._clearJogTimerOnly();
    if (hadActive) {
      if (!this.send({ type: 'jog_stop' })) {
        apiPost('/api/jog/continuous/stop', { force: true }).catch(() => {});
      }
    }
  }

  _clearJogTimerOnly() {
    this._activeJogDir = null;
    if (this._jogHbTimer !== null) {
      window.clearInterval(this._jogHbTimer);
      this._jogHbTimer = null;
    }
  }

  estop() {
    this._clearJogTimerOnly();
    this.send({ type: 'estop' });
    apiPost('/api/machine/estop', {}).catch((err) => showToast(err.message, 'error'));
  }

  abort() {
    this._clearJogTimerOnly();
    if (!this.send({ type: 'abort' })) {
      apiPost('/api/machine/abort', {}).catch((err) => showToast(err.message, 'error'));
    }
  }
}
