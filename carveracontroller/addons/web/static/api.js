/**
 * Lightweight HTTP API client + DOM helpers + Toast emitter for Web Mode.
 */

export function escHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function showToast(message, kind = 'info', durationMs = 3400) {
  const root = document.getElementById('toast-root');
  if (!root || !message) return;
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = String(message);
  root.appendChild(el);
  window.setTimeout(() => {
    el.remove();
  }, durationMs);
}

let _authRequiredHandler = null;
export function onAuthRequired(handler) {
  _authRequiredHandler = handler;
}

export async function apiRequest(url, options = {}) {
  const opts = { ...options };
  opts.headers = { ...(options.headers || {}) };
  if (opts.body && typeof opts.body === 'object' && !(opts.body instanceof FormData)) {
    opts.body = JSON.stringify(opts.body);
    if (!opts.headers['Content-Type']) {
      opts.headers['Content-Type'] = 'application/json';
    }
  }
  const resp = await fetch(url, opts);
  if (resp.status === 401) {
    if (_authRequiredHandler) _authRequiredHandler();
    throw new Error('Authentication required');
  }
  if (opts.responseType === 'arrayBuffer') {
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    return resp.arrayBuffer();
  }
  const text = await resp.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { raw: text };
    }
  }
  if (!resp.ok) {
    throw new Error(data.error || `HTTP ${resp.status}`);
  }
  return data;
}

export function apiGet(url) {
  return apiRequest(url, { method: 'GET' });
}

export function apiPost(url, body = {}) {
  return apiRequest(url, { method: 'POST', body });
}

export function apiBinary(url) {
  return apiRequest(url, { method: 'GET', responseType: 'arrayBuffer' });
}

export function uploadMultipart(url, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url, true);
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && onProgress) {
        onProgress((ev.loaded * 100) / ev.total);
      }
    };
    xhr.onload = () => {
      if (xhr.status === 401) {
        if (_authRequiredHandler) _authRequiredHandler();
        reject(new Error('Authentication required'));
        return;
      }
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || '{}');
      } catch {
        data = {};
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
      } else {
        reject(new Error(data.error || `Upload failed (${xhr.status})`));
      }
    };
    xhr.onerror = () => reject(new Error('Network error during upload'));
    xhr.send(formData);
  });
}

export function formatDuration(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${mins}:${String(secs).padStart(2, '0')}`;
}
