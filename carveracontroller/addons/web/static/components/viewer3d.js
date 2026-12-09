/**
 * Lightweight WebGL 1.0 3D G-code Toolpath Renderer (zero external libraries).
 *
 * Parses the compact binary payload from GET /api/gcode/geometry:
 *   [uint32 len H][H bytes JSON header][N * 6 float32: x, y, z, is_cut, line_no, tool_id]
 * Renders rapid vs cutting toolpaths, completed-line highlighting, tool filters,
 * live spindle position cone, XYZ origin triad, simulation scrubber, and
 * full mouse + single/two-finger touch orbit/pan/zoom camera controls.
 */

import { apiBinary, apiPost, showToast } from '/static/api.js';

const VERT_SRC = `
  attribute vec3 aPos;
  attribute float aIsCut;
  attribute float aLineNo;
  attribute float aToolId;

  uniform mat4 uMvp;
  uniform float uHighlightLine;

  varying float vIsCut;
  varying float vCompleted;
  varying float vToolId;

  void main() {
    gl_Position = uMvp * vec4(aPos, 1.0);
    vIsCut = aIsCut;
    vCompleted = (uHighlightLine > 0.0 && aLineNo <= uHighlightLine) ? 1.0 : 0.0;
    vToolId = aToolId;
  }
`;

const FRAG_SRC = `
  precision mediump float;
  uniform vec3 uCutColor;
  uniform vec3 uRapidColor;
  uniform vec3 uDoneColor;
  uniform float uFilterTool;

  varying float vIsCut;
  varying float vCompleted;
  varying float vToolId;

  void main() {
    if (uFilterTool >= -0.5 && abs(vToolId - uFilterTool) > 0.25) {
      discard;
    }
    vec3 col = vIsCut > 0.5 ? uCutColor : uRapidColor;
    if (vCompleted > 0.5) {
      col = mix(col, uDoneColor, 0.72);
    }
    gl_FragColor = vec4(col, vIsCut > 0.5 ? 0.95 : 0.45);
  }
`;

const SIMPLE_VERT = `
  attribute vec3 aPos;
  attribute vec3 aCol;
  uniform mat4 uMvp;
  varying vec3 vCol;
  void main() {
    gl_Position = uMvp * vec4(aPos, 1.0);
    vCol = aCol;
  }
`;

const SIMPLE_FRAG = `
  precision mediump float;
  varying vec3 vCol;
  void main() {
    gl_FragColor = vec4(vCol, 1.0);
  }
`;

function compileShader(gl, type, src) {
  const sh = gl.createShader(type);
  gl.shaderSource(sh, src);
  gl.compileShader(sh);
  if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
    throw new Error(gl.getShaderInfoLog(sh) || 'Shader compile error');
  }
  return sh;
}

function linkProgram(gl, vSrc, fSrc) {
  const prog = gl.createProgram();
  gl.attachShader(prog, compileShader(gl, gl.VERTEX_SHADER, vSrc));
  gl.attachShader(prog, compileShader(gl, gl.FRAGMENT_SHADER, fSrc));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    throw new Error(gl.getProgramInfoLog(prog) || 'Program link error');
  }
  return prog;
}

function mulMat4(a, b) {
  const out = new Float32Array(16);
  for (let c = 0; c < 4; c++) {
    for (let r = 0; r < 4; r++) {
      out[c * 4 + r] =
        a[0 * 4 + r] * b[c * 4 + 0] +
        a[1 * 4 + r] * b[c * 4 + 1] +
        a[2 * 4 + r] * b[c * 4 + 2] +
        a[3 * 4 + r] * b[c * 4 + 3];
    }
  }
  return out;
}

function perspective(fovyRad, aspect, near, far) {
  const f = 1.0 / Math.tan(fovyRad / 2);
  const nf = 1 / (near - far);
  return new Float32Array([
    f / aspect, 0, 0, 0,
    0, f, 0, 0,
    0, 0, (far + near) * nf, -1,
    0, 0, 2 * far * near * nf, 0,
  ]);
}

function lookAt(eye, target, up) {
  let zx = eye[0] - target[0];
  let zy = eye[1] - target[1];
  let zz = eye[2] - target[2];
  const zLen = Math.hypot(zx, zy, zz) || 1;
  zx /= zLen; zy /= zLen; zz /= zLen;

  let xx = up[1] * zz - up[2] * zy;
  let xy = up[2] * zx - up[0] * zz;
  let xz = up[0] * zy - up[1] * zx;
  const xLen = Math.hypot(xx, xy, xz) || 1;
  xx /= xLen; xy /= xLen; xz /= xLen;

  const yx = zy * xz - zz * xy;
  const yy = zz * xx - zx * xz;
  const yz = zx * xy - zy * xx;

  return new Float32Array([
    xx, yx, zx, 0,
    xy, yy, zy, 0,
    xz, yz, zz, 0,
    -(xx * eye[0] + xy * eye[1] + xz * eye[2]),
    -(yx * eye[0] + yy * eye[1] + yz * eye[2]),
    -(zx * eye[0] + zy * eye[1] + zz * eye[2]),
    1,
  ]);
}

export function initViewer3D(ctx) {
  const container = document.getElementById('view-viewer');
  if (!container) return;

  container.innerHTML = `
    <div class="viewer3d-stage">
      <canvas id="viewer3d-canvas"></canvas>

      <div class="viewer-hud-top">
        <div class="viewer-hud-card">
          <button type="button" class="step-chip" id="v3d-iso">Iso</button>
          <button type="button" class="step-chip" id="v3d-top">Top</button>
          <button type="button" class="step-chip" id="v3d-front">Front</button>
          <button type="button" class="step-chip" id="v3d-fit">Fit</button>
        </div>
        <div class="viewer-hud-card" id="v3d-tools-box">
          <span>Tool:</span>
          <select id="v3d-tool-filter">
            <option value="-1">All Tools</option>
          </select>
        </div>
        <div class="viewer-hud-card" id="v3d-empty-msg">No toolpath loaded</div>
      </div>

      <div class="viewer-hud-bottom">
        <button type="button" class="step-chip" id="v3d-sim-live">Follow Live</button>
        <input type="range" id="v3d-scrubber" min="0" max="1000" value="0" style="flex:1" />
        <span id="v3d-line-readout" style="min-width:95px; text-align:right; font-variant-numeric:tabular-nums">Line 0</span>
      </div>
    </div>
    <div class="viewer-side-panel" id="viewer-side-panel">
      <div class="panel-card-header">
        <span>Live Telemetry &amp; MDI</span>
        <button type="button" class="step-chip" id="v3d-mdi-clear" data-requires-control="true">Clear</button>
      </div>
      <div id="v3d-telemetry" style="padding:8px 10px; border-bottom:1px solid var(--theme-border); display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:4px 10px; font-size:12px; font-variant-numeric:tabular-nums;">
        <div>State: <strong id="v3d-st-state">--</strong></div>
        <div>Tool: <strong id="v3d-st-tool">--</strong></div>
        <div>X: <strong id="v3d-st-x">0.000</strong></div>
        <div>Y: <strong id="v3d-st-y">0.000</strong></div>
        <div>Z: <strong id="v3d-st-z">0.000</strong></div>
        <div>A: <strong id="v3d-st-a">0.000</strong></div>
        <div>Feed: <strong id="v3d-st-feed">0</strong></div>
        <div>RPM: <strong id="v3d-st-rpm">0</strong></div>
      </div>
      <div class="mdi-log" id="v3d-mdi-log"></div>
      <div class="mdi-input-row">
        <input type="text" id="v3d-mdi-input" placeholder="Send MDI..." data-requires-control="true" />
        <button type="button" class="primary" id="v3d-mdi-send" data-requires-control="true">Send</button>
      </div>
    </div>
  `;

  const canvas = document.getElementById('viewer3d-canvas');
  const gl = canvas.getContext('webgl', { antialias: true, alpha: false });
  if (!gl) {
    document.getElementById('v3d-empty-msg').textContent = 'WebGL unavailable in this browser';
    return;
  }

  const toolProg = linkProgram(gl, VERT_SRC, FRAG_SRC);
  const simpleProg = linkProgram(gl, SIMPLE_VERT, SIMPLE_FRAG);

  const pathVbo = gl.createBuffer();
  const gizmoVbo = gl.createBuffer();
  let segmentVertexCount = 0;
  let loadedGcodeVer = -1;
  let headerMeta = { bounds: { min: [-50, -50, 0], max: [50, 50, 20] }, used_tools: [] };
  let maxLineNo = 0;
  let simLineOverride = null; // null = follow live machine line

  // Orbit camera spherical coordinates around Z-up CNC bed
  const cam = {
    target: [0, 0, 0],
    yaw: -Math.PI * 0.75,
    pitch: 0.72,
    distance: 220,
  };

  function fitCamera() {
    const mn = headerMeta.bounds?.min || [-50, -50, 0];
    const mx = headerMeta.bounds?.max || [50, 50, 20];
    cam.target = [(mn[0] + mx[0]) * 0.5, (mn[1] + mx[1]) * 0.5, (mn[2] + mx[2]) * 0.5];
    const diag = Math.hypot(mx[0] - mn[0], mx[1] - mn[1], mx[2] - mn[2]);
    cam.distance = Math.max(40, diag * 1.45);
    requestDraw();
  }

  let rafPending = false;
  function requestDraw() {
    if (rafPending) return;
    rafPending = true;
    window.requestAnimationFrame(() => {
      rafPending = false;
      drawScene();
    });
  }

  function resizeCanvas() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (w <= 0 || h <= 0) return;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    gl.viewport(0, 0, canvas.width, canvas.height);
  }

  function drawScene() {
    if (!container.classList.contains('active')) return;
    resizeCanvas();
    if (canvas.width === 0 || canvas.height === 0) return;

    gl.clearColor(0.11, 0.13, 0.16, 1.0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

    const cp = Math.cos(cam.pitch);
    const sp = Math.sin(cam.pitch);
    const cy = Math.cos(cam.yaw);
    const sy = Math.sin(cam.yaw);
    const eye = [
      cam.target[0] + cam.distance * sp * cy,
      cam.target[1] + cam.distance * sp * sy,
      cam.target[2] + cam.distance * cp,
    ];
    const up = Math.abs(sp) < 0.05 ? [0, 1, 0] : [0, 0, 1];
    const view = lookAt(eye, cam.target, up);
    const proj = perspective((45 * Math.PI) / 180, canvas.width / canvas.height, 0.5, 5000);
    const mvp = mulMat4(proj, view);

    // 1. Draw subtle XY reference grid + XYZ axis triad + live tool cone
    const axisLen = Math.max(20, cam.distance * 0.14);
    const gridSpan = 150;
    const step = 25;
    const gVerts = [];
    for (let x = -gridSpan; x <= gridSpan; x += step) {
      gVerts.push(x, -gridSpan, 0, 0.22, 0.25, 0.30, x, gridSpan, 0, 0.22, 0.25, 0.30);
    }
    for (let y = -gridSpan; y <= gridSpan; y += step) {
      gVerts.push(-gridSpan, y, 0, 0.22, 0.25, 0.30, gridSpan, y, 0, 0.22, 0.25, 0.30);
    }
    // XYZ axis triad
    gVerts.push(0, 0, 0, 0.95, 0.3, 0.3, axisLen, 0, 0, 0.95, 0.3, 0.3);
    gVerts.push(0, 0, 0, 0.3, 0.9, 0.45, 0, axisLen, 0, 0.3, 0.9, 0.45);
    gVerts.push(0, 0, 0, 0.35, 0.65, 1.0, 0, 0, axisLen, 0.35, 0.65, 1.0);

    // Live machine tool tip marker (cross + cone wire) at current work coordinates
    const tx = Number(ctx.state?.wx || 0);
    const ty = Number(ctx.state?.wy || 0);
    const tz = Number(ctx.state?.wz || 0);
    const r = Math.max(2.5, cam.distance * 0.02);
    const hCone = r * 3.0;
    const ring = 8;
    for (let i = 0; i < ring; i++) {
      const a0 = (i / ring) * Math.PI * 2;
      const a1 = ((i + 1) / ring) * Math.PI * 2;
      const x0 = tx + Math.cos(a0) * r;
      const y0 = ty + Math.sin(a0) * r;
      const x1 = tx + Math.cos(a1) * r;
      const y1 = ty + Math.sin(a1) * r;
      gVerts.push(tx, ty, tz, 1.0, 0.82, 0.2, x0, y0, tz + hCone, 1.0, 0.82, 0.2);
      gVerts.push(x0, y0, tz + hCone, 1.0, 0.82, 0.2, x1, y1, tz + hCone, 1.0, 0.82, 0.2);
    }

    const gBuf = new Float32Array(gVerts);
    gl.useProgram(simpleProg);
    gl.uniformMatrix4fv(gl.getUniformLocation(simpleProg, 'uMvp'), false, mvp);
    gl.bindBuffer(gl.ARRAY_BUFFER, gizmoVbo);
    gl.bufferData(gl.ARRAY_BUFFER, gBuf, gl.DYNAMIC_DRAW);
    const sPos = gl.getAttribLocation(simpleProg, 'aPos');
    const sCol = gl.getAttribLocation(simpleProg, 'aCol');
    gl.enableVertexAttribArray(sPos);
    gl.enableVertexAttribArray(sCol);
    gl.vertexAttribPointer(sPos, 3, gl.FLOAT, false, 24, 0);
    gl.vertexAttribPointer(sCol, 3, gl.FLOAT, false, 24, 12);
    gl.drawArrays(gl.LINES, 0, gBuf.length / 6);
    gl.disableVertexAttribArray(sPos);
    gl.disableVertexAttribArray(sCol);

    // 2. Draw G-code toolpath lines
    if (segmentVertexCount > 0) {
      gl.useProgram(toolProg);
      gl.uniformMatrix4fv(gl.getUniformLocation(toolProg, 'uMvp'), false, mvp);
      const activeLine = simLineOverride !== null ? simLineOverride : Number(ctx.state?.playedlines || 0);
      gl.uniform1f(gl.getUniformLocation(toolProg, 'uHighlightLine'), activeLine);
      gl.uniform1f(gl.getUniformLocation(toolProg, 'uFilterTool'), Number(document.getElementById('v3d-tool-filter').value));
      gl.uniform3f(gl.getUniformLocation(toolProg, 'uCutColor'), 0.18, 0.86, 0.48);
      gl.uniform3f(gl.getUniformLocation(toolProg, 'uRapidColor'), 0.92, 0.34, 0.34);
      gl.uniform3f(gl.getUniformLocation(toolProg, 'uDoneColor'), 0.98, 0.85, 0.25);

      gl.bindBuffer(gl.ARRAY_BUFFER, pathVbo);
      const stride = 24;
      const lPos = gl.getAttribLocation(toolProg, 'aPos');
      const lCut = gl.getAttribLocation(toolProg, 'aIsCut');
      const lLine = gl.getAttribLocation(toolProg, 'aLineNo');
      const lTool = gl.getAttribLocation(toolProg, 'aToolId');
      gl.enableVertexAttribArray(lPos);
      gl.enableVertexAttribArray(lCut);
      gl.enableVertexAttribArray(lLine);
      gl.enableVertexAttribArray(lTool);
      gl.vertexAttribPointer(lPos, 3, gl.FLOAT, false, stride, 0);
      gl.vertexAttribPointer(lCut, 1, gl.FLOAT, false, stride, 12);
      gl.vertexAttribPointer(lLine, 1, gl.FLOAT, false, stride, 16);
      gl.vertexAttribPointer(lTool, 1, gl.FLOAT, false, stride, 20);
      gl.drawArrays(gl.LINES, 0, segmentVertexCount);
      gl.disableVertexAttribArray(lPos);
      gl.disableVertexAttribArray(lCut);
      gl.disableVertexAttribArray(lLine);
      gl.disableVertexAttribArray(lTool);
    }
  }

  async function loadGeometry() {
    try {
      const buf = await apiBinary('/api/gcode/geometry');
      if (buf.byteLength < 4) return;
      const dv = new DataView(buf);
      const headerLen = dv.getUint32(0, true);
      const headerJson = new TextDecoder('utf-8').decode(new Uint8Array(buf, 4, headerLen));
      headerMeta = JSON.parse(headerJson);
      loadedGcodeVer = Number(headerMeta.gcode_version ?? loadedGcodeVer);

      const vCount = Number(headerMeta.vertex_count || 0);
      const src = new Float32Array(buf, 4 + headerLen, vCount * 6);

      // Expand sequential polyline into isolated GL_LINES pairs so rapid/cut
      // classification and tool filters do not bleed across adjacent segments.
      const pairCount = Math.max(0, vCount - 1);
      const expanded = new Float32Array(pairCount * 2 * 6);
      let mxLine = 0;
      for (let i = 0; i < pairCount; i++) {
        const aBase = i * 6;
        const bBase = (i + 1) * 6;
        const outA = i * 12;
        const outB = outA + 6;
        const segType = src[bBase + 3];
        const segLine = src[bBase + 4];
        const segTool = src[bBase + 5];
        if (segLine > mxLine) mxLine = segLine;

        expanded[outA] = src[aBase];
        expanded[outA + 1] = src[aBase + 1];
        expanded[outA + 2] = src[aBase + 2];
        expanded[outA + 3] = segType;
        expanded[outA + 4] = segLine;
        expanded[outA + 5] = segTool;

        expanded[outB] = src[bBase];
        expanded[outB + 1] = src[bBase + 1];
        expanded[outB + 2] = src[bBase + 2];
        expanded[outB + 3] = segType;
        expanded[outB + 4] = segLine;
        expanded[outB + 5] = segTool;
      }

      gl.bindBuffer(gl.ARRAY_BUFFER, pathVbo);
      gl.bufferData(gl.ARRAY_BUFFER, expanded, gl.STATIC_DRAW);
      segmentVertexCount = pairCount * 2;
      maxLineNo = Math.max(1, Math.round(mxLine));

      const emptyMsg = document.getElementById('v3d-empty-msg');
      emptyMsg.textContent = vCount > 0 ? `${vCount.toLocaleString()} pts` : 'No toolpath loaded';

      const sel = document.getElementById('v3d-tool-filter');
      const tools = Array.isArray(headerMeta.used_tools) ? headerMeta.used_tools : [];
      sel.innerHTML = '<option value="-1">All Tools</option>' + tools.map((t) => `<option value="${t}">Tool ${t}</option>`).join('');

      const scrubber = document.getElementById('v3d-scrubber');
      scrubber.max = String(maxLineNo);
      fitCamera();
    } catch (err) {
      showToast(`3D load failed: ${err.message}`, 'error');
    }
  }

  // Mouse & Touch Orbit/Pan/Pinch Zoom controls
  const activePointers = new Map();
  let lastPinchDist = null;
  let lastPanCenter = null;

  canvas.addEventListener('pointerdown', (ev) => {
    canvas.setPointerCapture?.(ev.pointerId);
    activePointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY, button: ev.button });
  });

  canvas.addEventListener('pointermove', (ev) => {
    const prev = activePointers.get(ev.pointerId);
    if (!prev) return;
    const dx = ev.clientX - prev.x;
    const dy = ev.clientY - prev.y;
    prev.x = ev.clientX;
    prev.y = ev.clientY;

    if (activePointers.size === 1) {
      if (ev.shiftKey || prev.button === 2 || prev.button === 1) {
        const panScale = cam.distance * 0.0014;
        cam.target[0] -= (Math.sin(cam.yaw) * dx + Math.cos(cam.yaw) * dy) * panScale;
        cam.target[1] += (Math.cos(cam.yaw) * dx - Math.sin(cam.yaw) * dy) * panScale;
      } else {
        cam.yaw -= dx * 0.008;
        cam.pitch = Math.max(0.05, Math.min(Math.PI - 0.05, cam.pitch - dy * 0.008));
      }
      requestDraw();
    } else if (activePointers.size >= 2) {
      const pts = Array.from(activePointers.values());
      const dist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y);
      const cx = (pts[0].x + pts[1].x) * 0.5;
      const cy = (pts[0].y + pts[1].y) * 0.5;
      if (lastPinchDist !== null && dist > 5) {
        cam.distance = Math.max(10, Math.min(2000, cam.distance * (lastPinchDist / dist)));
      }
      if (lastPanCenter !== null) {
        const panScale = cam.distance * 0.0014;
        cam.target[0] -= (Math.sin(cam.yaw) * (cx - lastPanCenter.x) + Math.cos(cam.yaw) * (cy - lastPanCenter.y)) * panScale;
        cam.target[1] += (Math.cos(cam.yaw) * (cx - lastPanCenter.x) - Math.sin(cam.yaw) * (cy - lastPanCenter.y)) * panScale;
      }
      lastPinchDist = dist;
      lastPanCenter = { x: cx, y: cy };
      requestDraw();
    }
  });

  const endPtr = (ev) => {
    activePointers.delete(ev.pointerId);
    if (activePointers.size < 2) {
      lastPinchDist = null;
      lastPanCenter = null;
    }
  };
  canvas.addEventListener('pointerup', endPtr);
  canvas.addEventListener('pointercancel', endPtr);
  canvas.addEventListener('contextmenu', (ev) => ev.preventDefault());
  canvas.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    cam.distance = Math.max(10, Math.min(2000, cam.distance * (1 + Math.sign(ev.deltaY) * 0.12)));
    requestDraw();
  }, { passive: false });

  // HUD Camera Presets & Simulation Scrubber
  document.getElementById('v3d-iso').onclick = () => { cam.yaw = -Math.PI * 0.75; cam.pitch = 0.72; fitCamera(); };
  document.getElementById('v3d-top').onclick = () => { cam.yaw = -Math.PI * 0.5; cam.pitch = 0.06; fitCamera(); };
  document.getElementById('v3d-front').onclick = () => { cam.yaw = -Math.PI * 0.5; cam.pitch = Math.PI * 0.49; fitCamera(); };
  document.getElementById('v3d-fit').onclick = () => fitCamera();
  document.getElementById('v3d-tool-filter').onchange = () => requestDraw();

  const scrubber = document.getElementById('v3d-scrubber');
  const liveBtn = document.getElementById('v3d-sim-live');
  const lineReadout = document.getElementById('v3d-line-readout');

  scrubber.oninput = () => {
    simLineOverride = Number(scrubber.value);
    liveBtn.classList.remove('active-toggle');
    lineReadout.textContent = `Sim L${simLineOverride}`;
    requestDraw();
  };
  liveBtn.classList.add('active-toggle');
  liveBtn.onclick = () => {
    simLineOverride = null;
    liveBtn.classList.add('active-toggle');
    requestDraw();
  };

  // Sidebar live telemetry & MDI console bindings
  const sideMdiLog = document.getElementById('v3d-mdi-log');
  const sideMdiIn = document.getElementById('v3d-mdi-input');
  const sendSideMdi = () => {
    const cmd = sideMdiIn?.value.trim();
    if (!cmd) return;
    sideMdiIn.value = '';
    apiPost('/api/mdi', { command: cmd }).catch((err) => showToast(err.message, 'error'));
  };
  document.getElementById('v3d-mdi-send')?.addEventListener('click', sendSideMdi);
  document.getElementById('v3d-mdi-clear')?.addEventListener('click', () =>
    apiPost('/api/mdi/clear', {}).catch((err) => showToast(err.message, 'error')),
  );
  sideMdiIn?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') sendSideMdi();
  });

  const appendSideMdi = (entries) => {
    if (!sideMdiLog) return;
    for (const item of entries) {
      const div = document.createElement('div');
      div.className = `mdi-line ${item.kind || 'output'}`;
      div.textContent = item.text;
      sideMdiLog.appendChild(div);
    }
    while (sideMdiLog.childElementCount > 250) {
      sideMdiLog.removeChild(sideMdiLog.firstChild);
    }
    sideMdiLog.scrollTop = sideMdiLog.scrollHeight;
  };
  ctx.hub.on('mdi_reset', (entries) => {
    if (sideMdiLog) sideMdiLog.innerHTML = '';
    appendSideMdi(entries);
  });
  ctx.hub.on('mdi', appendSideMdi);

  window.addEventListener('resize', requestDraw);
  ctx.hub.on('view_change', (viewName) => {
    if (viewName === 'viewer') {
      if (ctx.state?.gcode_version !== loadedGcodeVer) {
        loadGeometry();
      }
      requestDraw();
    }
  });
  ctx.hub.on('gcode_loaded', () => loadGeometry());
  ctx.hub.on('state', (st) => {
    if (!st) return;
    const setT = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = v;
    };
    setT('v3d-st-state', st.state || 'NotConnected');
    setT('v3d-st-tool', Number(st.tool ?? -1) === 0 ? 'Probe' : Number(st.tool ?? -1) > 0 ? `T${st.tool}` : 'None');
    setT('v3d-st-x', Number(st.wx || 0).toFixed(3));
    setT('v3d-st-y', Number(st.wy || 0).toFixed(3));
    setT('v3d-st-z', Number(st.wz || 0).toFixed(3));
    setT('v3d-st-a', Number(st.wa || 0).toFixed(3));
    setT('v3d-st-feed', `${Math.round(st.curfeed || 0)}`);
    setT('v3d-st-rpm', `${Math.round(st.curspindle || 0)}`);

    if (simLineOverride === null) {
      const ln = Number(st.playedlines || 0);
      scrubber.value = String(Math.min(maxLineNo, ln));
      lineReadout.textContent = `Line ${ln}`;
    }
    if (container.classList.contains('active')) {
      if (st.gcode_version !== undefined && st.gcode_version !== loadedGcodeVer) {
        loadGeometry();
      } else {
        requestDraw();
      }
    }
  });
}
