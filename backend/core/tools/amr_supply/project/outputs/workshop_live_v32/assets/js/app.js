/* =============================================================================
 * 供料车间交互式三维仿真 —— 应用层
 * 相机控制 / 数据回放 / 标签投影 / 拾取 / 界面交互 / 主循环
 * ========================================================================== */
(function (global) {
  'use strict';
  var WS = global.WS;
  var M4 = WS.M4, util = WS.util, V3 = WS.V3;

  /* ============================================================ 仿真状态 */
  function State(data) {
    this.data = data;
    this.meta = data.meta;
    this.frames = data.frames;
    this.dt = this.meta.frameDt || 1;
    this.duration = this.frames.length > 1 ? (this.frames.length - 1) * this.dt : 0;
    // 录制窗口的起点（仿真绝对时间），界面显示真实仿真时钟而不是录像相对时间
    this.startTime = this.meta.startTime || (this.frames[0] && this.frames[0].t) || 0;
    this.time = 0;
    this.playing = false;
    this.speed = 1;
    this.machineIndex = {};
    // 帧里 m 数组的顺序由 meta.machineOrder 给出（生成端按 machine_id 排序）；
    // 若缺该字段则退化为布局顺序，保证向前兼容。
    var order = (this.meta.machineOrder && this.meta.machineOrder.length)
      ? this.meta.machineOrder
      : (data.layout.machines || []).map(function (m) { return m.id; });
    order.forEach(function (id, i) { this.machineIndex[id] = i; }, this);
    this.machineOrder = order;
    this.statusList = this.meta.statusList || ['idle'];
    this.roads = new Set((data.layout.roads || []).map(function (p) { return p[0] + ',' + p[1]; }));
    this._cache = {};
  }
  State.prototype.frameAt = function (t) {
    var i = t / this.dt;
    var i0 = Math.max(0, Math.min(this.frames.length - 1, Math.floor(i)));
    var i1 = Math.min(this.frames.length - 1, i0 + 1);
    return { a: this.frames[i0], b: this.frames[i1], f: i - i0 };
  };
  State.prototype.amr = function (index) {
    var fr = this._fr || (this._fr = this.frameAt(this.time));
    var A = fr.a.a[index], B = fr.b.a[index], f = fr.f;
    if (!A || !B) return null;
    var x = A[0] + (B[0] - A[0]) * f, z = A[1] + (B[1] - A[1]) * f;
    var speed = Math.hypot(B[0] - A[0], B[1] - A[1]) / this.dt;
    var ah = A[2], bh = B[2];
    var d = ((bh - ah + Math.PI * 3) % (Math.PI * 2)) - Math.PI;
    var heading = ah + d * f;
    if (speed < 0.02) heading = ah;
    return {
      x: x, z: z, heading: heading, speed: speed,
      status: this.statusList[A[3]] || 'idle',
      loaded: !!A[4], battery: A[5], service: !!A[6], failed: !!A[7],
      target: [A[8], A[9]]
    };
  };
  State.prototype.machineState = function (id) {
    var idx = this.machineIndex[id];
    if (idx === undefined) return null;
    var fr = this._fr || (this._fr = this.frameAt(this.time));
    var M = fr.a.m[idx];
    if (!M) return null;
    var states = ['idle', 'processing', 'blocked', 'starved', 'fault'];
    return { state: states[M[0]] || 'idle', progress: M[1], inLevel: M[2], outLevel: M[3] };
  };
  State.prototype.bufferLevel = function (bufId) {
    if (!bufId) return 0;
    var idx = this.machineIndex[bufId.replace(/:in$/, '').replace(/:out$/, '')];
    var fr = this._fr || (this._fr = this.frameAt(this.time));
    if (idx === undefined) {
      if (bufId === 'raw') return fr.a.k[5] || 0;
      if (bufId === 'finished') return fr.a.k[1] || 0;
      return 0;
    }
    var M = fr.a.m[idx];
    if (!M) return 0;
    return /:out$/.test(bufId) ? M[3] : M[2];
  };
  State.prototype.kpi = function () {
    var fr = this._fr || (this._fr = this.frameAt(this.time));
    var k = fr.a.k;
    return { released: k[0], finished: k[1], wip: k[2], pending: k[3], makespan: k[4] || 0,
      transport: k[6] || 0, urgentReleased: k[7] || 0, urgentWip: k[8] || 0,
      totalOrders: k[9] || 0, urgentTotal: k[10] || 0, finishedOrders: k[11] || 0,
      urgentFinished: k[12] || 0 };
  };
  State.prototype.prepare = function () { this._fr = this.frameAt(this.time); };

  /* ============================================================ 轨道相机 */
  function Camera(canvas) {
    this.canvas = canvas;
    this.target = [52, 0, 38];
    this.desired = { target: [52, 0, 38], yaw: -0.82, pitch: 0.66, dist: 118, fov: 42 };
    this.cur = { yaw: -0.82, pitch: 0.66, dist: 118, fov: 42 };
    this.target = this.desired.target.slice();
    this.mode = 'orbit';
    this.follow = null;
    this.view = M4.create(); this.proj = M4.create(); this.vp = M4.create(); this.inv = M4.create();
    this.eye = [0, 0, 0];
    this.near = 0.5; this.far = 900;
    this.tween = 1;
  }
  Camera.prototype.setView = function (v, instant) {
    this.desired.target = v.target.slice();
    this.desired.yaw = v.yaw;
    this.desired.pitch = v.pitch;
    this.desired.dist = v.dist;
    if (v.fov) this.desired.fov = v.fov;
    if (instant) {
      this.cur.yaw = v.yaw; this.cur.pitch = v.pitch; this.cur.dist = v.dist;
      this.cur.fov = v.fov || this.cur.fov;
      this.target = v.target.slice();
      this.desired.target = v.target.slice();
    }
    this.tween = 0;
  };
  Camera.prototype.orbit = function (dx, dy) {
    this.desired.yaw -= dx * 0.0052;
    this.desired.pitch = util.clamp(this.desired.pitch + dy * 0.0042, 0.06, 1.5);
    this.follow = null;
  };
  Camera.prototype.pan = function (dx, dy) {
    var s = this.cur.dist * 0.0014;
    var cy = Math.cos(this.cur.yaw), sy = Math.sin(this.cur.yaw);
    var rx = cy, rz = -sy;         // 相机右方向
    var fx = sy, fz = cy;          // 前方向在水平面的投影
    this.desired.target[0] -= (rx * dx - fx * dy) * s;
    this.desired.target[2] -= (rz * dx - fz * dy) * s;
    this.desired.target[0] = util.clamp(this.desired.target[0], -40, 150);
    this.desired.target[2] = util.clamp(this.desired.target[2], -40, 120);
    this.follow = null;
  };
  Camera.prototype.zoom = function (delta) {
    this.desired.dist = util.clamp(this.desired.dist * Math.exp(delta * 0.0011), 6, 260);
  };
  Camera.prototype.update = function (dt) {
    var k = this.tween < 1 ? 3.2 : 6.0;
    this.cur.yaw += (this.desired.yaw - this.cur.yaw) * Math.min(1, dt * k);
    this.cur.pitch += (this.desired.pitch - this.cur.pitch) * Math.min(1, dt * k);
    this.cur.dist += (this.desired.dist - this.cur.dist) * Math.min(1, dt * k);
    this.cur.fov += ((this.desired.fov || 42) - this.cur.fov) * Math.min(1, dt * k);
    for (var i = 0; i < 3; i++) this.target[i] += (this.desired.target[i] - this.target[i]) * Math.min(1, dt * k);
    if (this.tween < 1) this.tween = Math.min(1, this.tween + dt * 1.3);

    var cp = Math.cos(this.cur.pitch), sp = Math.sin(this.cur.pitch);
    var eye = [
      this.target[0] + Math.sin(this.cur.yaw) * cp * this.cur.dist,
      this.target[1] + sp * this.cur.dist,
      this.target[2] + Math.cos(this.cur.yaw) * cp * this.cur.dist
    ];
    this.eye = eye;
    var aspect = this.canvas.width / Math.max(1, this.canvas.height);
    M4.perspective(this.cur.fov * Math.PI / 180, aspect, this.near, this.far, this.proj);
    M4.lookAt(eye, this.target, [0, 1, 0], this.view);
    M4.multiply(this.proj, this.view, this.vp);
    M4.invert(this.vp, this.inv);
    return this;
  };
  Camera.prototype.project = function (p) {
    var x = p[0], y = p[1], z = p[2], m = this.vp;
    var cx = m[0] * x + m[4] * y + m[8] * z + m[12];
    var cy = m[1] * x + m[5] * y + m[9] * z + m[13];
    var cw = m[3] * x + m[7] * y + m[11] * z + m[15];
    if (cw <= 0.001) return null;
    return [(cx / cw * 0.5 + 0.5) * this.canvas.clientWidth, (0.5 - cy / cw * 0.5) * this.canvas.clientHeight, cw];
  };
  Camera.prototype.ray = function (sx, sy) {
    var nx = sx / this.canvas.clientWidth * 2 - 1;
    var ny = 1 - sy / this.canvas.clientHeight * 2;
    var inv = this.inv;
    var p0 = M4.transformPoint(inv, [nx, ny, -1], [0, 0, 0]);
    var p1 = M4.transformPoint(inv, [nx, ny, 1], [0, 0, 0]);
    return { o: p0, d: V3.normalize(V3.sub(p1, p0)) };
  };

  /* ============================================================== 界面 */
  function App(data) {
    this.data = data;
    this.state = new State(data);
    this.canvas = document.getElementById('gl');
    this.sceneEl = document.getElementById('scene');
    this.labelLayer = document.getElementById('labels');
    this.tooltip = document.getElementById('tooltip');
    this.renderer = new WS.Renderer(this.canvas, { shadowSize: data.meta.shadowSize || 4096 });
    this.camera = new Camera(this.canvas);
    this.workshop = new WS.Workshop(this.renderer, data);
    this.layers = { labels: true, routes: true, shadow: true, racks: true };
    this.selected = null;
    this.hovered = null;
    this.clock = 0;
    this.fpsAcc = 0; this.fpsCount = 0;
    this._setupLights();
    this._setupUI();
    this._bindPointer();
    this._makeLabels();
    this._resize();
    window.addEventListener('resize', this._resize.bind(this));
    this.setView('overview');
    this.lastT = performance.now();
    requestAnimationFrame(this._loop.bind(this));
  }

  App.prototype._setupLights = function () {
    var r = this.renderer;
    r.setLight([-0.50, 0.86, -0.42], [1.62, 1.54, 1.40],
      [0.34, 0.39, 0.48], [0.11, 0.115, 0.125],
      [0.62, 0.30, 0.55], [0.16, 0.20, 0.27],
      [-6, this.workshop.W + 6, -6, this.workshop.H + 6]);
    var fog = util.hex('#0b1118');
    r.setFog([Math.pow(fog[0], 2.2), Math.pow(fog[1], 2.2), Math.pow(fog[2], 2.2)], 0.0019);
  };

  /** 弱机自动降级：连续低帧率时先降像素比、再关阴影，避免投屏电脑卡顿 */
  App.prototype._autoQuality = function (fps) {
    if (this._autoQDisabled) return;
    if (fps < 26) this._slowTicks = (this._slowTicks || 0) + 1;
    else this._slowTicks = 0;
    if (this._slowTicks < 3) return;
    this._slowTicks = 0;
    if (this._dprScale === undefined) this._dprScale = 1;
    if (this._dprScale > 0.72) {
      this._dprScale = 0.72;
      this._resize();
      this._toast('性能自适应：已降低渲染分辨率');
    } else if (this.layers.shadow) {
      this.layers.shadow = false;
      var b = document.querySelector('[data-layer="shadow"]');
      if (b) b.classList.remove('on');
      this._toast('性能自适应：已关闭实时阴影');
    } else {
      this._autoQDisabled = true;
    }
  };

  App.prototype._resize = function () {
    var dpr = Math.min(window.devicePixelRatio || 1, 1.75) * (this._dprScale || 1);
    var w = this.sceneEl.clientWidth, h = this.sceneEl.clientHeight;
    this.canvas.width = Math.max(320, Math.round(w * dpr));
    this.canvas.height = Math.max(240, Math.round(h * dpr));
    this.canvas.style.width = w + 'px';
    this.canvas.style.height = h + 'px';
    this._panelRects = null;   // 面板位置随窗口变化，下次投影时重算
  };

  /* --------------------------------------------------------- 键盘 / 鼠标 */
  App.prototype._bindPointer = function () {
    var self = this, c = this.canvas;
    var dragging = false, mode = 0, lx = 0, ly = 0, moved = 0;
    c.addEventListener('contextmenu', function (e) { e.preventDefault(); });
    c.addEventListener('pointerdown', function (e) {
      dragging = true; moved = 0; lx = e.clientX; ly = e.clientY;
      mode = (e.button === 2 || e.shiftKey) ? 1 : 0;
      c.setPointerCapture(e.pointerId);
      c.style.cursor = mode ? 'move' : 'grabbing';
    });
    c.addEventListener('pointermove', function (e) {
      if (dragging) {
        var dx = e.clientX - lx, dy = e.clientY - ly;
        lx = e.clientX; ly = e.clientY; moved += Math.abs(dx) + Math.abs(dy);
        if (mode === 1) self.camera.pan(dx, dy); else self.camera.orbit(dx, dy);
      } else {
        self._pick(e.clientX, e.clientY, false);
      }
    });
    c.addEventListener('pointerup', function (e) {
      dragging = false; c.style.cursor = '';
      if (moved < 5) self._pick(e.clientX, e.clientY, true);
    });
    c.addEventListener('wheel', function (e) {
      e.preventDefault();
      self.camera.zoom(e.deltaY);
    }, { passive: false });

    // 双击：把镜头推到该对象近处
    c.addEventListener('dblclick', function (e) {
      var r = c.getBoundingClientRect();
      self._pick(e.clientX, e.clientY, true);
      var sel = self.selected;
      if (!sel) return;
      if (sel.kind === 'amr') {
        var idx = self.workshop.pickables.filter(function (q) { return q.kind === 'amr'; }).indexOf(sel);
        self.followMode = true; self.followAmr = idx;
        self.camera.desired.dist = 9; self.camera.desired.pitch = 0.34;
        self._toast('跟随 ' + sel.id);
        return;
      }
      var p = sel.center;
      self.followMode = false;
      self.camera.setView({ target: [p[0], 1.4, p[2]], dist: 15, yaw: self.camera.cur.yaw, pitch: 0.42 });
    });

    // 触屏
    var touches = {};
    c.addEventListener('touchstart', function (e) {
      for (var i = 0; i < e.changedTouches.length; i++) {
        var t = e.changedTouches[i]; touches[t.identifier] = { x: t.clientX, y: t.clientY };
      }
    }, { passive: true });
    c.addEventListener('touchmove', function (e) {
      e.preventDefault();
      var ids = Object.keys(touches);
      if (e.touches.length === 1) {
        var t = e.touches[0], p = touches[t.identifier];
        if (p) { self.camera.orbit(t.clientX - p.x, t.clientY - p.y); touches[t.identifier] = { x: t.clientX, y: t.clientY }; }
      } else if (e.touches.length === 2) {
        var a = e.touches[0], b = e.touches[1];
        var pa = touches[a.identifier], pb = touches[b.identifier];
        if (pa && pb) {
          var d0 = Math.hypot(pa.x - pb.x, pa.y - pb.y), d1 = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
          self.camera.zoom((d0 - d1) * 2.4);
          touches[a.identifier] = { x: a.clientX, y: a.clientY };
          touches[b.identifier] = { x: b.clientX, y: b.clientY };
        }
      }
    }, { passive: false });

    window.addEventListener('keydown', function (e) {
      if (e.target && /INPUT|TEXTAREA/.test(e.target.tagName)) return;
      switch (e.key) {
        case ' ': e.preventDefault(); self.togglePlay(); break;
        case '1': case '2': case '3': case '4': case '5': case '6':
          self.setView('stage' + (Number(e.key) - 1)); break;
        case '0': self.setView('overview'); break;
        case 'ArrowRight': self.state.time = Math.min(self.state.duration, self.state.time + 5); break;
        case 'ArrowLeft': self.state.time = Math.max(0, self.state.time - 5); break;
        case 'ArrowUp': self.setSpeed(self.state.speed * 2); break;
        case 'ArrowDown': self.setSpeed(self.state.speed / 2); break;
        case 'f': self.setView('follow'); break;
        case 'h': document.getElementById('help').classList.toggle('show'); break;
        case 'r': self.camera.setView(self._views.overview); break;
      }
    });
  };

  /* ------------------------------------------------------------- 视角 */
  App.prototype._buildViews = function () {
    var W = this.workshop.W, H = this.workshop.H;
    var views = {
      overview: { target: [W * 0.5, 1.5, H * 0.44], yaw: -0.78, pitch: 0.60, dist: 116 },
      top: { target: [W * 0.5, 0, H * 0.5], yaw: -0.001, pitch: 1.48, dist: 124 },
      aisle: { target: [W * 0.5, 2.4, H * 0.16], yaw: 0.0, pitch: 0.075, dist: 58 },
      follow: { target: [W * 0.5, 0, H * 0.5], yaw: -1.2, pitch: 0.42, dist: 30 }
    };
    var stages = this.data.meta.stages || [];
    for (var i = 0; i < stages.length; i++) {
      var ms = this.data.layout.machines.filter(function (m) { return m.stage === i; });
      if (!ms.length) { views['stage' + i] = views.overview; continue; }
      var xs = [], zs = [];
      ms.forEach(function (m) {
        var c = 0, d = 0;
        m.cells.forEach(function (p) { c += p[0]; d += p[1]; });
        xs.push(c / m.cells.length * 2 + 1); zs.push(d / m.cells.length * 2 + 1);
      });
      var cx = xs.reduce(function (a, b) { return a + b; }, 0) / xs.length;
      var cz = zs.reduce(function (a, b) { return a + b; }, 0) / zs.length;
      views['stage' + i] = { target: [cx, 1.5, cz], yaw: -0.7, pitch: 0.5, dist: 34 };
    }
    return views;
  };

  App.prototype.setView = function (name, instant) {
    this._views = this._views || this._buildViews();
    var v = this._views[name];
    if (!v) return;
    this.currentView = name;
    if (name === 'follow') {
      var self = this;
      var pick = this.selected && this.selected.kind === 'amr' ? this.selected.index : 0;
      this.camera.desired.target = [this.camera.target[0], 0, this.camera.target[2]];
      this.camera.desired.dist = 26;
      this.camera.desired.pitch = 0.4;
      this.followAmr = pick;
      this.followMode = true;
      if (instant) {
        var st = this.state.amr(pick);
        if (st) {
          this.camera.setView({ target: [st.x, 0.8, st.z], yaw: this.camera.cur.yaw, pitch: 0.4, dist: 26 }, true);
        }
      }
      if (!instant) this._toast('跟随 AMR-' + (pick + 1));
    } else {
      this.followMode = false;
      this.camera.setView(v, instant);
    }
    var btns = document.querySelectorAll('[data-view]');
    for (var i = 0; i < btns.length; i++) btns[i].classList.toggle('active', btns[i].getAttribute('data-view') === name);
  };

  App.prototype.setSpeed = function (s) {
    this.state.speed = util.clamp(s, 0.25, 16);
    this._syncPlayUI();
  };
  App.prototype.togglePlay = function () {
    this.state.playing = !this.state.playing;
    if (this.state.playing && this.state.time >= this.state.duration - 0.01) this.state.time = 0;
    this._syncPlayUI();
  };

  /* ------------------------------------------------------------ 标签 */
  App.prototype._makeLabels = function () {
    var self = this;
    this.labelEls = [];
    var ws = this.workshop;
    var stageColor = (this.data.meta.stages || []).map(function (s) { return s.color; });
    ws.labels.forEach(function (L) {
      var el = document.createElement('div');
      el.className = 'lbl ' + L.kind;
      if (L.kind === 'stage') {
        el.innerHTML = '<b>' + L.text + '</b><i>' + (L.sub || '') + '</i>';
        el.style.borderColor = L.color || '#5ee7ff';
        el.style.color = L.color || '#5ee7ff';
      } else {
        el.innerHTML = '<b>' + L.text + '</b><i>' + (L.sub || '') + '</i>';
        el.style.borderColor = stageColor[L.stage] || '#8fa3b5';
      }
      self.labelLayer.appendChild(el);
      self.labelEls.push({ el: el, data: L, shown: false });
    });
    // AMR 标签
    ws.amrs.forEach(function (a, i) {
      var el = document.createElement('div');
      el.className = 'lbl amr';
      el.innerHTML = '<b>AMR-' + String(i + 1).padStart(2, '0') + '</b>';
      self.labelLayer.appendChild(el);
      self.labelEls.push({ el: el, data: { kind: 'amr', pos: [0, 1.25, 0], amr: i }, shown: false, dynamic: true });
    });
  };

  App.prototype._updateLabels = function () {
    var cam = this.camera, W = this.canvas.clientWidth, H = this.canvas.clientHeight;
    var dist = cam.cur.dist;
    for (var i = 0; i < this.labelEls.length; i++) {
      var it = this.labelEls[i], L = it.data, p = L.pos;
      var show = this.layers.labels;
      if (L.kind === 'machine') show = show && dist < 86;
      if (L.kind === 'amr') {
        var a = this.workshop.amrs[L.amr];
        if (a) { p = [a.node.pos[0], 1.3, a.node.pos[2]]; }
        show = show && dist < 130;
      }
      if (!show) { if (it.shown) { it.el.style.display = 'none'; it.shown = false; } continue; }
      var s = cam.project(p);
      if (!s || s[0] < -120 || s[0] > W + 120 || s[1] < -60 || s[1] > H + 60) {
        if (it.shown) { it.el.style.display = 'none'; it.shown = false; }
        continue;
      }
      if (!this._panelRects) this._panelRects = this._measurePanels();
      var rects = this._panelRects, hidden = false;
      for (var r = 0; r < rects.length; r++) {
        var q = rects[r];
        if (s[0] > q[0] && s[0] < q[2] && s[1] > q[1] && s[1] < q[3]) { hidden = true; break; }
      }
      if (hidden) { if (it.shown) { it.el.style.display = 'none'; it.shown = false; } continue; }
      if (!it.shown) { it.el.style.display = 'block'; it.shown = true; }
      it.el.style.transform = 'translate(-50%,-100%) translate(' + s[0].toFixed(1) + 'px,' + s[1].toFixed(1) + 'px)';
      it.el.style.opacity = L.kind === 'machine' ? util.clamp(1 - (dist - 45) / 45, 0.15, 1) : 1;
    }
  };

  /** 左右面板在视口里的矩形（用于标签遮挡剔除），窗口尺寸变化时重算 */
  App.prototype._measurePanels = function () {
    var out = [];
    ['left', 'right'].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el || !el.offsetWidth) return;
      var r = el.getBoundingClientRect();
      out.push([r.left - 6, r.top - 6, r.right + 6, r.bottom + 6]);
    });
    return out;
  };
  /* ------------------------------------------------------------ 拾取 */
  App.prototype._pick = function (sx, sy, select) {
    var rect = this.canvas.getBoundingClientRect();
    var x = sx - rect.left, y = sy - rect.top;
    var ray = this.camera.ray(x, y);
    var best = null, bestT = 1e9;
    for (var i = 0; i < this.workshop.pickables.length; i++) {
      var p = this.workshop.pickables[i];
      var mn = p.min, mx = p.max;
      if (p.dynamic) {
        var wp = p.dynamic.pos;
        mn = [wp[0] + p.min[0], p.min[1], wp[2] + p.min[2]];
        mx = [wp[0] + p.max[0], p.max[1], wp[2] + p.max[2]];
      }
      var t = rayBox(ray, mn, mx);
      if (t !== null && t < bestT) { bestT = t; best = p; }
    }
    if (select) {
      this.selected = best;
      this.workshop.selection = best;
      this.workshop.selectionPos = best ? best.center : null;
      this._updateInfo();
      if (best && best.kind === 'amr') { this.workshop.routeCells = this._routeFor(best.index); }
      else this.workshop.routeCells = null;
    } else {
      if (best !== this.hovered) {
        this.hovered = best;
        if (best) this._showTip(sx, sy, best); else this.tooltip.classList.remove('show');
      } else if (best) {
        this._moveTip(sx, sy);
      }
    }
  };

  function rayBox(ray, mn, mx) {
    var tmin = -1e9, tmax = 1e9;
    for (var a = 0; a < 3; a++) {
      var d = ray.d[a];
      if (Math.abs(d) < 1e-8) {
        if (ray.o[a] < mn[a] || ray.o[a] > mx[a]) return null;
      } else {
        var t1 = (mn[a] - ray.o[a]) / d, t2 = (mx[a] - ray.o[a]) / d;
        if (t1 > t2) { var tt = t1; t1 = t2; t2 = tt; }
        tmin = Math.max(tmin, t1); tmax = Math.min(tmax, t2);
        if (tmin > tmax) return null;
      }
    }
    return tmin > 0 ? tmin : (tmax > 0 ? tmax : null);
  }

  App.prototype._showTip = function (sx, sy, p) {
    var html = '';
    if (p.kind === 'amr') {
      var s = this.state.amr(p.index !== undefined ? p.index : 0);
      var idx = this.workshop.pickables.filter(function (q) { return q.kind === 'amr'; }).indexOf(p);
      var st = this.state.amr(idx);
      html = '<b>' + p.id + '</b><span>点击查看详情</span>';
      if (st) html += '<em>状态 ' + statusName(st.status) + ' · 电量 ' + st.battery.toFixed(0) + '%</em>';
    } else if (p.kind === 'machine') {
      var ms = this.state.machineState(p.id);
      html = '<b>' + p.id + '</b><span>' + (p.label || '') + '</span>';
      if (ms) html += '<em>' + stateName(ms.state) + ' · 进度 ' + (ms.progress * 100).toFixed(0) + '%</em>';
    } else {
      html = '<b>' + p.id + '</b>';
    }
    this.tooltip.innerHTML = html;
    this.tooltip.classList.add('show');
    this._moveTip(sx, sy);
  };
  App.prototype._moveTip = function (sx, sy) {
    this.tooltip.style.left = (sx + 16) + 'px';
    this.tooltip.style.top = (sy + 14) + 'px';
  };

  /* --------------------------------------------------------- 路线规划 */
  App.prototype._routeFor = function (amrIndex) {
    var st = this.state.amr(amrIndex);
    if (!st || !st.target || st.target[0] === null) return null;
    var S = 2;
    var sx = Math.round(st.x / S - 0.5), sz = Math.round(st.z / S - 0.5);
    var tx = st.target[0], tz = st.target[1];
    var roads = this.state.roads;
    var start = sx + ',' + sz, goal = tx + ',' + tz;
    if (!roads.has(goal)) return null;
    // BFS 最短栅格路线
    var prev = {}, q = [start], seen = {};
    seen[start] = 1;
    var dirs = [[1, 0], [-1, 0], [0, 1], [0, -1]];
    var found = false, guard = 0;
    while (q.length && guard++ < 9000) {
      var cur = q.shift();
      if (cur === goal) { found = true; break; }
      var c = cur.split(',');
      var cx = +c[0], cz = +c[1];
      for (var i = 0; i < 4; i++) {
        var nx = cx + dirs[i][0], nz = cz + dirs[i][1], key = nx + ',' + nz;
        if (seen[key] || !roads.has(key)) continue;
        seen[key] = 1; prev[key] = cur; q.push(key);
      }
    }
    if (!found) return null;
    var path = [], node = goal;
    while (node !== start) { path.push(node); node = prev[node]; if (!node) return null; }
    path.reverse();
    var out = [];
    var px = sx, pz = sz;
    for (var k = 0; k < path.length; k++) {
      var pp = path[k].split(',');
      var gx = +pp[0], gz = +pp[1];
      out.push([gx, gz, gx - px, gz - pz]);
      px = gx; pz = gz;
    }
    return out.slice(0, 32);
  };

  /* ------------------------------------------------------------ 信息面板 */
  App.prototype._updateInfo = function () {
    var box = document.getElementById('selinfo');
    var p = this.selected;
    if (!p) { box.innerHTML = '<div class="empty">点击车间内的设备 / AMR / 缓存位查看详情</div>'; return; }
    var html = '';
    if (p.kind === 'amr') {
      var idx = this.workshop.pickables.filter(function (q) { return q.kind === 'amr'; }).indexOf(p);
      var st = this.state.amr(idx);
      html = '<h3>' + p.id + '</h3>';
      if (st) {
        html += row('运行状态', statusName(st.status)) +
          row('电量', st.battery.toFixed(1) + '%') +
          row('载荷', st.loaded ? '载货（产品批次）' : '空载') +
          row('速度', st.speed.toFixed(2) + ' m/s') +
          row('目标格', st.target ? ('(' + st.target[0] + ', ' + st.target[1] + ')') : '—');
      }
      html += '<div class="hint">已在地面绘制该车的规划路线</div>';
    } else if (p.kind === 'machine') {
      var ms = this.state.machineState(p.id);
      html = '<h3>' + p.id + '</h3>' + row('工序', p.label || '');
      if (ms) {
        html += row('设备状态', stateName(ms.state)) +
          row('当前进度', (ms.progress * 100).toFixed(0) + '%') +
          row('输入缓存', ms.inLevel + ' 件') +
          row('输出缓存', ms.outLevel + ' 件');
        html += '<div class="bar"><i style="width:' + (ms.progress * 100).toFixed(0) + '%"></i></div>';
      }
    } else if (p.kind === 'charger') {
      html = '<h3>' + p.id + '</h3>' + row('类型', '自动充电位') + row('状态', '空闲/占用见灯带');
    } else if (p.kind === 'service') {
      html = '<h3>' + p.id + '</h3>' + row('类型', '取放货服务点');
    } else {
      html = '<h3>' + p.id + '</h3>';
    }
    box.innerHTML = html;
    function row(k, v) { return '<div class="row"><span>' + k + '</span><b>' + v + '</b></div>'; }
  };

  /* ---------------------------------------------------------------- UI */
  App.prototype._setupUI = function () {
    var self = this;
    // 视角按钮
    document.querySelectorAll('[data-view]').forEach(function (b) {
      b.addEventListener('click', function () { self.setView(b.getAttribute('data-view')); });
    });
    // 图层开关
    document.querySelectorAll('[data-layer]').forEach(function (b) {
      b.addEventListener('click', function () {
        var k = b.getAttribute('data-layer');
        self.layers[k] = !self.layers[k];
        b.classList.toggle('on', self.layers[k]);
        if (k === 'shadow') self.shadowOn = self.layers.shadow;
      });
    });
    // 播放控制
    document.getElementById('play').addEventListener('click', function () { self.togglePlay(); });
    document.getElementById('timeline').addEventListener('input', function (e) {
      self.state.time = Number(e.target.value) / 1000 * self.state.duration;
    });
    document.getElementById('speed').addEventListener('change', function (e) { self.setSpeed(Number(e.target.value)); });
    document.getElementById('btn-shot').addEventListener('click', function () { self._screenshot(); });
    document.getElementById('btn-help').addEventListener('click', function () {
      document.getElementById('help').classList.toggle('show');
    });
    document.getElementById('help-close').addEventListener('click', function () {
      document.getElementById('help').classList.remove('show');
    });
    document.getElementById('btn-full').addEventListener('click', function () {
      var el = document.documentElement;
      if (!document.fullscreenElement) el.requestFullscreen && el.requestFullscreen();
      else document.exitFullscreen && document.exitFullscreen();
    });
    // AMR 列表
    var list = document.getElementById('amrlist');
    var n = (this.data.frames[0].a || []).length;
    for (var i = 0; i < n; i++) {
      (function (idx) {
        var row = document.createElement('div');
        row.className = 'amrrow';
        row.innerHTML = '<span class="nm">AMR-' + String(idx + 1).padStart(2, '0') + '</span>' +
          '<span class="bat"><i></i></span><span class="pv">100%</span><span class="stt">待机</span>';
        row.addEventListener('click', function () {
          var pk = self.workshop.pickables.filter(function (q) { return q.kind === 'amr'; })[idx];
          self.selected = pk;
          self.workshop.selection = pk;
          self.workshop.selectionPos = self.workshop.amrs[idx].node.pos;
          self.workshop.routeCells = self._routeFor(idx);
          self.setView('follow');
          self._updateInfo();
        });
        list.appendChild(row);
        self._amrRows = self._amrRows || [];
        self._amrRows.push(row);
      })(i);
    }
    // 工段图例（含实时状态条）
    var legend = document.getElementById('legend');
    this.stageMachines = (this.data.meta.stages || []).map(function () { return []; });
    this.data.layout.machines.forEach(function (m) {
      if (self.stageMachines[m.stage]) self.stageMachines[m.stage].push(m.id);
    });
    this._stageBars = [];
    (this.data.meta.stages || []).forEach(function (s, i) {
      var el = document.createElement('div');
      el.className = 'legrow';
      el.innerHTML = '<i style="background:' + s.color + '"></i><span>' + s.label + '</span><b>' +
        s.machine + ' ×' + s.count + '</b>' +
        '<div class="legbar"><i class="p"></i><i class="b"></i><i class="st"></i><i class="f"></i></div>';
      el.addEventListener('click', function () { self.setView('stage' + i); });
      legend.appendChild(el);
      self._stageBars.push({
        p: el.querySelector('.p'), b: el.querySelector('.b'),
        st: el.querySelector('.st'), f: el.querySelector('.f'), total: s.count
      });
    });
    // 时间轴刻度
    document.getElementById('total-time').textContent = util.fmtTime(this.state.duration);

    // 场景切换：标准 → 压力 → 故障 → 标准
    document.getElementById('btn-scene').addEventListener('click', function () {
      var i = DATASET_ORDER.indexOf(self.datasetKey || 'default');
      var next = DATASET_ORDER[(i + 1) % DATASET_ORDER.length];
      var q = new URLSearchParams(location.search);
      q.set('data', next);
      location.search = q.toString();
    });
    this._spark = document.getElementById('spark');
    this._sparkCtx = this._spark.getContext('2d');
    this._sparkTick = 0;
    this._fpsEl = document.getElementById('fps');
    this._fpsEl.textContent = '';
  };

  App.prototype._syncPlayUI = function () {
    document.getElementById('play').textContent = this.state.playing ? '⏸' : '▶';
    document.getElementById('play').classList.toggle('playing', this.state.playing);
    document.getElementById('speed').value = String(this.state.speed);
  };

  App.prototype._toast = function (msg) {
    var t = document.getElementById('toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(this._toastT);
    this._toastT = setTimeout(function () { t.classList.remove('show'); }, 1600);
  };

  /** 支持用 URL 参数直接进入指定镜头/时刻，便于课堂演示与截图存档：
   *  index.html?view=stage1&t=600&auto=1&play=0 */
  App.prototype._applyUrlState = function () {
    var q = new URLSearchParams(location.search);
    this._instant = q.get('instant') === '1';
    if (q.has('t')) this.state.time = Math.max(0, Math.min(this.state.duration, Number(q.get('t')) || 0));
    if (q.get('noshadow') === '1') { this.layers.shadow = false; }
    if (q.has('view')) {
      this._views = this._views || this._buildViews();
      var v = this._views[q.get('view')];
      this.currentView = q.get('view');
      if (v) {
        this.camera.setView(v, this._instant);
        var btns = document.querySelectorAll('[data-view]');
        for (var i = 0; i < btns.length; i++) btns[i].classList.toggle('active', btns[i].getAttribute('data-view') === this.currentView);
      }
    }
    // 自定义机位：cam=目标X,目标Z,距离,偏航,俯仰
    if (q.has('cam')) {
      var a = q.get('cam').split(',').map(Number);
      this.camera.setView({
        target: [a[0], a[1], a[2]],
        dist: a[3] || 30, yaw: a[4] === undefined ? -0.8 : a[4], pitch: a[5] === undefined ? 0.45 : a[5]
      }, true);
    }
    if (q.get('play') === '1') { this.state.playing = true; this._syncPlayUI(); }
    if (q.get('speed')) this.setSpeed(Number(q.get('speed')) || 1);
    if (q.get('auto') === '1') this._startTour();
    if (q.get('nolabel') === '1') { this.layers.labels = false; }
    if (q.get('noui') === '1') { document.getElementById('left').style.display = 'none'; document.getElementById('right').style.display = 'none'; }
    // 直接选中某台 AMR：sel=编号(从1开始)，可选 dist 控制镜头远近
    if (q.has('sel')) {
      var idx = Math.max(0, Math.min(this.workshop.amrs.length - 1, Number(q.get('sel')) - 1));
      var pk = this.workshop.pickables.filter(function (x) { return x.kind === 'amr'; })[idx];
      this.selected = pk;
      this.workshop.selection = pk;
      this._updateInfo();
      var st = this.state.amr(idx);
      this.followMode = true; this.followAmr = idx;
      this.camera.desired.target = [st ? st.x : 0, 0.7, st ? st.z : 0];
      this.camera.setView({
        target: this.camera.desired.target.slice(), yaw: Number(q.get('yaw') || -0.9),
        pitch: Number(q.get('pitch') || 0.3), dist: Number(q.get('dist') || 12)
      }, true);
      this.currentView = 'follow';
    }
    this.state.prepare();
  };

  /** 自动巡游：依次切换到各工段与全景，适合投屏演示时无人操作 */
  App.prototype._startTour = function () {
    var self = this;
    var seq = ['overview', 'stage0', 'stage1', 'stage2', 'stage3', 'stage4', 'stage5', 'top', 'follow'];
    var i = 0;
    this._tourTimer = setInterval(function () {
      self.setView(seq[i % seq.length]);
      i++;
    }, 7000);
    this.setView(seq[0]);
    this._toast('自动巡游已开启');
  };

  App.prototype._screenshot = function () {
    var a = document.createElement('a');
    a.download = '供料车间三维仿真_' + util.fmtTime(this.state.time).replace(/:/g, '') + '.png';
    a.href = this.canvas.toDataURL('image/png');
    a.click();
    this._toast('已保存当前画面');
  };

  /* ------------------------------------------------------------- 主循环 */
  App.prototype._loop = function (now) {
    var dtReal = Math.min(0.05, (now - this.lastT) / 1000) || 0.016;
    this.lastT = now;
    this.clock += dtReal;

    // 时间推进
    if (this.state.playing) {
      this.state.time += dtReal * this.state.speed;
      if (this.state.time >= this.state.duration) this.state.time = 0;
    }
    this.state.prepare();

    // 跟随模式
    if (this.followMode && this.followAmr !== undefined) {
      var st = this.state.amr(this.followAmr);
      if (st) {
        this.camera.desired.target[0] = st.x;
        this.camera.desired.target[1] = 0.6;
        this.camera.desired.target[2] = st.z;
      }
    }

    this.camera.update(dtReal);
    // 选中 AMR 时实时刷新路线
    if (this.selected && this.selected.kind === 'amr') {
      var idx = this.workshop.pickables.filter(function (q) { return q.kind === 'amr'; }).indexOf(this.selected);
      if (idx >= 0) this.workshop.routeCells = this.layers.routes ? this._routeFor(idx) : null;
      var a = this.workshop.amrs[idx];
      if (a) this.workshop.selectionPos = a.node.pos;
    }

    // 场景状态
    this.workshop.update(this.state, dtReal, this.clock);
    this.workshop.root.update(null);
    var scene = {
      dynamic: this.workshop.flatten(),
      instanced: this.workshop.instanced,
      shadowOn: this.layers.shadow
    };
    this.renderer.setCamera(this.camera.vp, this.camera.eye, this.camera.inv);
    this.renderer.render(scene, this.clock);

    this._updateLabels();
    this._updateHud();

    // FPS
    this.fpsAcc += dtReal; this.fpsCount++;
    if (this.fpsAcc > 0.5) {
      var fps = this.fpsCount / this.fpsAcc;
      this._fps = fps;
      this._fpsEl.textContent = fps.toFixed(0) + ' FPS · ' +
        this.renderer.stats.draws + ' draw · ' + Math.round(this.renderer.stats.tris / 1000) + 'k tri';
      this.fpsAcc = 0; this.fpsCount = 0;
      this._autoQuality(fps);
    }
    requestAnimationFrame(this._loop.bind(this));
  };

  App.prototype._updateHud = function () {
    var k = this.state.kpi();
    document.getElementById('clock').textContent = util.fmtTime(this.state.startTime + this.state.time);
    document.getElementById('k-released').textContent = k.released;
    document.getElementById('k-released-label').textContent = '已到达订单 · 急' + k.urgentReleased;
    document.getElementById('k-wip').textContent = k.wip;
    document.getElementById('k-wip-label').textContent = '在制订单 · 急' + k.urgentWip;
    document.getElementById('k-finished').textContent = k.finishedOrders;
    document.getElementById('k-finished-label').textContent = '已完工订单 · 急' + k.urgentFinished;
    document.getElementById('k-makespan').textContent = k.makespan > 0 ? k.makespan.toFixed(1) + ' s' : '进行中';
    document.getElementById('k-pending').textContent = k.pending;
    var tl = document.getElementById('timeline');
    if (document.activeElement !== tl) tl.value = String(Math.round(this.state.time / Math.max(1, this.state.duration) * 1000));
    // AMR 行
    if (this._amrRows) {
      for (var i = 0; i < this._amrRows.length; i++) {
        var st = this.state.amr(i);
        if (!st) continue;
        var row = this._amrRows[i];
        row.querySelector('.bat i').style.width = Math.max(2, st.battery) + '%';
        row.querySelector('.bat i').style.background = st.battery > 50 ? '#3fd18a' : (st.battery > 22 ? '#f0b32a' : '#e2564a');
        row.querySelector('.pv').textContent = st.battery.toFixed(0) + '%';
        var stt = row.querySelector('.stt');
        stt.textContent = statusName(st.status);
        stt.className = 'stt s-' + st.status;
      }
    }
    // 工段状态条 + 加工台数
    if (this._stageBars && this._stageBars.length) {
      var running = 0, total = 0;
      for (var s = 0; s < this._stageBars.length; s++) {
        var ids = this.stageMachines[s] || [], bar = this._stageBars[s];
        var cp = 0, cb = 0, cf = 0;
        for (var j = 0; j < ids.length; j++) {
          var ms = this.state.machineState(ids[j]);
          if (!ms) continue;
          if (ms.state === 'processing') cp++;
          else if (ms.state === 'blocked') cb++;
          else if (ms.state === 'fault') cf++;
        }
        var cs = Math.max(0, ids.length - cp - cb - cf);
        var tot = Math.max(1, ids.length);
        bar.p.style.width = (cp / tot * 100) + '%';
        bar.b.style.width = (cb / tot * 100) + '%';
        bar.st.style.width = (cs / tot * 100) + '%';
        bar.f.style.width = (cf / tot * 100) + '%';
        running += cp; total += ids.length;
      }
      var tag = document.getElementById('run-tag');
      if (tag) tag.textContent = running + '/' + total + ' 台加工中';
    }
    // 产出曲线（约 6Hz 刷新）
    if (this._sparkCtx && (this.clock - this._sparkTick) > 0.16) {
      this._sparkTick = this.clock;
      this._drawSpark();
    }
  };

  /** 顶栏产出曲线：整段录制窗口里的累计完工件数 + 当前时刻游标 */
  App.prototype._drawSpark = function () {
    var cv = this._spark, ctx = this._sparkCtx;
    if (!cv || !ctx) return;
    var W = cv.width, H = cv.height;
    var frames = this.data.frames, n = frames.length;
    if (!n) return;
    var step = Math.max(1, Math.floor(n / 96));
    var maxV = 1;
    for (var i = 0; i < n; i += step) if (frames[i].k[1] > maxV) maxV = frames[i].k[1];
    if (frames[n - 1].k[1] > maxV) maxV = frames[n - 1].k[1];
    var top = 4, bot = H - 5;
    ctx.clearRect(0, 0, W, H);
    ctx.strokeStyle = 'rgba(150,180,205,.15)';
    ctx.lineWidth = 1;
    for (var g = 1; g <= 2; g++) {
      var y = Math.round(bot - (bot - top) * g / 3) + .5;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke();
    }
    function px(idx) { return idx / Math.max(1, n - 1) * W; }
    function py(v) { return bot - (v / maxV) * (bot - top); }
    // 面积
    ctx.beginPath();
    ctx.moveTo(0, bot);
    for (var j = 0; j < n; j += step) ctx.lineTo(px(j), py(frames[j].k[1]));
    ctx.lineTo(px(n - 1), py(frames[n - 1].k[1]));
    ctx.lineTo(W, bot);
    ctx.closePath();
    var grad = ctx.createLinearGradient(0, top, 0, bot);
    grad.addColorStop(0, 'rgba(94,231,255,.42)');
    grad.addColorStop(1, 'rgba(94,231,255,.03)');
    ctx.fillStyle = grad;
    ctx.fill();
    // 折线
    ctx.beginPath();
    for (var j2 = 0; j2 < n; j2 += step) {
      if (j2 === 0) ctx.moveTo(px(0), py(frames[0].k[1])); else ctx.lineTo(px(j2), py(frames[j2].k[1]));
    }
    ctx.lineTo(px(n - 1), py(frames[n - 1].k[1]));
    ctx.strokeStyle = '#5ee7ff';
    ctx.lineWidth = 1.4;
    ctx.stroke();
    // 当前时刻游标
    var cx = px(Math.min(n - 1, this.state.time / this.state.dt));
    ctx.beginPath(); ctx.moveTo(cx, top - 1); ctx.lineTo(cx, bot + 1);
    ctx.strokeStyle = 'rgba(255,255,255,.55)'; ctx.lineWidth = 1; ctx.stroke();
    var curV = this.state.kpi().finished;
    ctx.beginPath(); ctx.arc(cx, py(curV), 2.4, 0, Math.PI * 2);
    ctx.fillStyle = '#fff'; ctx.fill();
  };

  /** 自测：把时间轴、机位、选中、路线、标签、HUD 全部跑一遍并检查数据一致性 */
  App.prototype.runSelfTest = function () {
    var t0 = performance.now(), self = this, errs = [], checks = 0;
    var keepTime = this.state.time;
    function chk(name, fn) {
      checks++;
      try { fn(); } catch (e) { errs.push(name + ' → ' + (e && e.message)); }
    }
    var dur = this.state.duration;
    [0, dur * 0.25, dur * 0.5, dur * 0.75, dur].forEach(function (t) {
      chk('渲染 t=' + t.toFixed(0), function () {
        self.state.time = t; self.state.prepare();
        self.workshop.update(self.state, 0.016, 1.0);
        self.workshop.root.update(null);
        var sc = { dynamic: self.workshop.flatten(), instanced: self.workshop.instanced, shadowOn: true };
        self.renderer.setCamera(self.camera.vp, self.camera.eye, self.camera.inv);
        self.renderer.render(sc, 1.0);
      });
    });
    ['overview', 'top', 'aisle', 'follow', 'stage0', 'stage1', 'stage2', 'stage3', 'stage4', 'stage5'].forEach(function (v) {
      chk('机位 ' + v, function () { self.setView(v); self.camera.update(0.5); });
    });
    this.workshop.pickables.forEach(function (p, i) {
      if (i % 5) return;
      chk('选中 ' + p.kind + ':' + p.id, function () {
        self.selected = p; self.workshop.selection = p; self.workshop.selectionPos = p.center;
        self._updateInfo();
      });
    });
    this.workshop.amrs.forEach(function (a, i) {
      chk('路线 AMR' + (i + 1), function () { self.workshop.routeCells = self._routeFor(i); });
    });
    chk('产出曲线', function () { self._drawSpark(); });
    chk('HUD', function () { self._updateHud(); });
    chk('标签投影', function () { self._updateLabels(); });
    chk('数据一致性', function () {
      var d = self.data;
      if (!d.frames.length) throw new Error('没有帧');
      var na = self.workshop.amrs.length, nm = d.layout.machines.length;
      for (var i = 0; i < d.frames.length; i++) {
        var f = d.frames[i];
        if (f.a.length !== na) throw new Error('第 ' + i + ' 帧 AMR 数量不一致');
        if (f.m.length !== nm) throw new Error('第 ' + i + ' 帧设备数量不一致');
        if (f.k.length < 5) throw new Error('第 ' + i + ' 帧 KPI 字段不足');
      }
      if (d.meta.statusList.indexOf('idle') < 0) throw new Error('状态表缺少 idle');
    });
    this.state.time = keepTime; this.state.prepare();
    this.setView('overview', true);
    this.camera.setView(this._views.overview, true);

    var ms = Math.round(performance.now() - t0);
    var el = document.getElementById('selftest');
    if (el) {
      el.className = errs.length ? 'show fail' : 'show pass';
      el.innerHTML = (errs.length ? '✗ 自测失败：' + errs.length + ' 项' : '✓ 自测通过') +
        ' · 检查 ' + checks + ' 项 · ' + ms + ' ms · 帧 ' + this.data.frames.length +
        ' · AMR ' + this.workshop.amrs.length + ' · 设备 ' + this.data.layout.machines.length +
        ' · 绘制 ' + this.renderer.stats.draws + ' 次 · 三角形 ' +
        Math.round(this.renderer.stats.tris / 1000) + 'k · 阴影 ' + (this.renderer.shadowStatus || '?') +
        (errs.length ? '<br><small>' + errs.slice(0, 8).join('<br>') + '</small>' : '');
    }
    document.title = (errs.length ? 'FAIL ' : 'PASS ') + 'selftest ' + checks;
    if (window.console) console.log('[selftest]', errs.length ? errs : 'all pass', checks, ms + 'ms');
    return { ok: !errs.length, errors: errs, checks: checks, ms: ms };
  };

  function stateName(s) {
    return { processing: '加工中', blocked: '阻塞', starved: '待料', fault: '故障', idle: '待机' }[s] || s;
  }
  function statusName(s) {
    return {
      idle: '待机', to_pickup: '取货行驶', pickup_service: '取货中', to_dropoff: '送货行驶',
      dropoff_service: '放货中', to_charge: '前往充电', charge_queue: '排队充电', charging: '充电中',
      parking: '回停车位', towing: '被拖运', failed: '故障', repair: '维修'
    }[s] || s;
  }

  WS.App = App;
  WS.State = State;

  /* ---------------------------------------------------- 数据集加载与启动 */
  var DATASETS = {
    default: { file: 'data/workshop_data.js', name: '标准场景', desc: '8 台 AMR · 72 s 投料 · 论文配置' },
    stress: { file: 'data/workshop_data_stress.js', name: '压力场景', desc: '16 台 AMR · 26 s 投料 · 高负载' },
    fault: { file: 'data/workshop_data_fault.js', name: '故障场景', desc: '12 台 AMR · 故障 / 拖运 / 维修流程' }
  };
  var DATASET_ORDER = ['default', 'stress', 'fault'];

  function injectScript(src, ok, fail) {
    var s = document.createElement('script');
    s.src = src;
    s.async = false;
    s.onload = ok;
    s.onerror = function () { if (fail) fail(); };
    document.head.appendChild(s);
  }

  function showError(html) {
    var loading = document.getElementById('loading');
    loading.style.display = 'flex';
    loading.classList.remove('hide');
    loading.innerHTML = html;
  }

  function boot() {
    var q = new URLSearchParams(location.search);
    var key = q.get('data') || 'default';
    var ds = DATASETS[key] || DATASETS.default;
    var sceneBtn = document.getElementById('btn-scene');
    sceneBtn.textContent = ds.name;
    sceneBtn.title = ds.desc + '（点击切换场景）';
    var selftest = q.get('selftest') === '1';

    injectScript(ds.file, function () {
      var data = window.WORKSHOP_DATA;
      if (!data) { showError('<div class="err">数据集为空：' + ds.file + '</div>'); return; }
      try {
        var t0 = performance.now();
        var app = new WS.App(data);
        window.__APP__ = app;
        app.datasetKey = key;
        document.getElementById('app').classList.add('ready');
        var loading = document.getElementById('loading');
        loading.classList.add('hide');
        setTimeout(function () { loading.style.display = 'none'; }, 500);
        document.getElementById('meta-info').textContent =
          ds.name + ' · ' + (data.meta.rule || 'greedy') + ' 规则 · ' + data.meta.seconds +
          's 仿真 · ' + data.frames.length + ' 帧 · 生成于 ' + (data.meta.generated || '');
        document.title = '供料车间三维仿真 · ' + ds.name;
        app._buildMs = Math.round(performance.now() - t0);
        app._applyUrlState();
        if (selftest) app.runSelfTest();
      } catch (err) {
        showError('<div class="err">初始化失败：' + (err && err.message) +
          '<pre style="text-align:left;font-size:11px;color:#ffb4a8;max-width:80vw;overflow:auto">' +
          String(err && err.stack || '').replace(/</g, '&lt;') + '</pre></div>');
        console.error(err);
      }
    }, function () {
      showError('<div class="err">未找到数据集文件：<b>' + ds.file + '</b><br>' +
        '请先运行 <b>运行产品三维仿真车间.bat</b>（或 <code>python scripts/build_workshop_3d.py</code>）生成数据。</div>');
    });
  }

  if (document.readyState === 'complete') boot();
  else window.addEventListener('load', boot);
})(window);
