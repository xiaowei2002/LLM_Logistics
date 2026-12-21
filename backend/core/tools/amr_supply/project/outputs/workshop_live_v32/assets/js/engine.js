/* =============================================================================
 * 齿轮车间交互式三维仿真 —— 几何构建器 + WebGL2 渲染器
 * 纯 JavaScript，无外部依赖。自写渲染管线：平行光 + 软阴影 + 半球环境光
 * + 高光 + ACES 色调映射 + 雾。
 * ========================================================================== */
(function (global) {
  'use strict';
  var WS = global.WS || (global.WS = {});
  var M4 = WS.M4, util = WS.util;

  /* ================================================================== 几何 */
  function Geo() {
    this.pos = [];
    this.nrm = [];
    this.col = [];
    this._m = M4.create();
    this._nm = new Float32Array([1, 0, 0, 0, 1, 0, 0, 0, 1]);
    this._stack = [];
  }
  Geo.prototype = {
    /** 保存 / 恢复当前变换，便于嵌套建模 */
    push: function () { this._stack.push(this._m.slice()); return this; },
    pop: function () { this._m = this._stack.pop(); this._nm = M4.normalMatrix(this._m); return this; },
    translate: function (x, y, z) {
      this._m = M4.multiply(this._m, M4.translation(x, y, z), new Float32Array(16));
      this._nm = M4.normalMatrix(this._m);
      return this;
    },
    rotX: function (a) {
      this._m = M4.multiply(this._m, M4.rotationX(a), new Float32Array(16));
      this._nm = M4.normalMatrix(this._m); return this;
    },
    rotY: function (a) {
      this._m = M4.multiply(this._m, M4.rotationY(a), new Float32Array(16));
      this._nm = M4.normalMatrix(this._m); return this;
    },
    rotZ: function (a) {
      this._m = M4.multiply(this._m, M4.rotationZ(a), new Float32Array(16));
      this._nm = M4.normalMatrix(this._m); return this;
    },
    scale: function (x, y, z) {
      this._m = M4.multiply(this._m, M4.scaling(x, y === undefined ? x : y, z === undefined ? x : z), new Float32Array(16));
      this._nm = M4.normalMatrix(this._m); return this;
    },

    _v: function (x, y, z, nx, ny, nz, c) {
      var m = this._m, nm = this._nm;
      this.pos.push(m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14]);
      var ax = nm[0] * nx + nm[3] * ny + nm[6] * nz,
        ay = nm[1] * nx + nm[4] * ny + nm[7] * nz,
        az = nm[2] * nx + nm[5] * ny + nm[8] * nz;
      var l = Math.hypot(ax, ay, az) || 1;
      this.nrm.push(ax / l, ay / l, az / l);
      this.col.push(c[0], c[1], c[2]);
    },

    /** 平面四边形，自动按参考方向修正绕序（保证法线朝外） */
    quad: function (a, b, c, d, col, ref) {
      var ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
      var vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
      var nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      if (ref && (nx * ref[0] + ny * ref[1] + nz * ref[2]) < 0) {
        var t = b; b = d; d = t;
        nx = -nx; ny = -ny; nz = -nz;
      }
      var l = Math.hypot(nx, ny, nz) || 1;
      nx /= l; ny /= l; nz /= l;
      this._v(a[0], a[1], a[2], nx, ny, nz, col);
      this._v(b[0], b[1], b[2], nx, ny, nz, col);
      this._v(c[0], c[1], c[2], nx, ny, nz, col);
      this._v(a[0], a[1], a[2], nx, ny, nz, col);
      this._v(c[0], c[1], c[2], nx, ny, nz, col);
      this._v(d[0], d[1], d[2], nx, ny, nz, col);
      return this;
    },
    tri: function (a, b, c, col, ref) {
      var ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
      var vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
      var nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      if (ref && (nx * ref[0] + ny * ref[1] + nz * ref[2]) < 0) {
        var t = b; b = c; c = t;
        nx = -nx; ny = -ny; nz = -nz;
      }
      var l = Math.hypot(nx, ny, nz) || 1;
      nx /= l; ny /= l; nz /= l;
      this._v(a[0], a[1], a[2], nx, ny, nz, col);
      this._v(b[0], b[1], b[2], nx, ny, nz, col);
      this._v(c[0], c[1], c[2], nx, ny, nz, col);
      return this;
    },

    /** 轴对齐立方体（中心 + 尺寸）。opts: {top, bottom, skip:{x,y,z, nx,ny,nz}} */
    box: function (cx, cy, cz, w, h, d, col, opts) {
      opts = opts || {};
      var hx = w / 2, hy = h / 2, hz = d / 2, skip = opts.skip || {};
      var x0 = cx - hx, x1 = cx + hx, y0 = cy - hy, y1 = cy + hy, z0 = cz - hz, z1 = cz + hz;
      var top = opts.top || col, bottom = opts.bottom || col, side = opts.side || col;
      if (!skip.py) this.quad([x0, y1, z1], [x1, y1, z1], [x1, y1, z0], [x0, y1, z0], top, [0, 1, 0]);
      if (!skip.ny) this.quad([x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [x0, y0, z1], bottom, [0, -1, 0]);
      if (!skip.pz) this.quad([x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1], side, [0, 0, 1]);
      if (!skip.nz) this.quad([x1, y0, z0], [x0, y0, z0], [x0, y1, z0], [x1, y1, z0], side, [0, 0, -1]);
      if (!skip.px) this.quad([x1, y0, z1], [x1, y0, z0], [x1, y1, z0], [x1, y1, z1], side, [1, 0, 0]);
      if (!skip.nx) this.quad([x0, y0, z0], [x0, y0, z1], [x0, y1, z1], [x0, y1, z0], side, [-1, 0, 0]);
      return this;
    },

    /** 倒角立方体：工业设备外壳用，比纯方块更有质感 */
    chamferBox: function (cx, cy, cz, w, h, d, r, col, opts) {
      if (typeof r !== 'number') {           // 容错：调用方漏写倒角半径
        if (col && typeof col === 'object' && !Array.isArray(col)) opts = col;
        col = r; r = 0.04;
      }
      opts = opts || {};
      if (!col) col = [0.7, 0.72, 0.75];
      // 关键：倒角盒按“中心点”定位，之前漏了平移会让所有机柜塌到原点
      this.push();
      this.translate(cx, cy, cz);
      var hx = w / 2, hy = h / 2, hz = d / 2;
      r = Math.min(r, Math.min(hx, Math.min(hy, hz)) * 0.85);
      var hh = [hx, hy, hz];
      var top = opts.top || col, bottom = opts.bottom || col, side = opts.side || col;
      var signs = [];
      for (var sx = -1; sx <= 1; sx += 2) for (var sy = -1; sy <= 1; sy += 2) for (var sz = -1; sz <= 1; sz += 2) signs.push([sx, sy, sz]);
      function P(c, axis) {
        var p = [c[0] * hx, c[1] * hy, c[2] * hz];
        for (var k = 0; k < 3; k++) if (k !== axis) p[k] = c[k] * (hh[k] - r);
        return p;
      }
      // 6 个面
      for (var axis = 0; axis < 3; axis++) {
        for (var sg = -1; sg <= 1; sg += 2) {
          var c0 = [0, 0, 0]; c0[axis] = sg;
          var i1 = (axis + 1) % 3, i2 = (axis + 2) % 3;
          var pts = [];
          for (var a = 0; a < 4; a++) {
            var c = [0, 0, 0]; c[axis] = sg;
            c[i1] = (a === 0 || a === 3) ? -1 : 1;
            c[i2] = (a < 2) ? -1 : 1;
            pts.push(P(c, axis));
          }
          var colf = (axis === 1 && sg === 1) ? top : (axis === 1 ? bottom : side);
          var ref = [0, 0, 0]; ref[axis] = sg;
          this.quad(pts[0], pts[1], pts[2], pts[3], colf, ref);
        }
      }
      // 12 条棱
      for (var k2 = 0; k2 < 3; k2++) {
        var ka = (k2 + 1) % 3, kb = (k2 + 2) % 3;
        for (var sa = -1; sa <= 1; sa += 2) for (var sb = -1; sb <= 1; sb += 2) {
          for (var dir = -1; dir <= 1; dir += 2) {
            var c1 = [0, 0, 0]; c1[k2] = dir; c1[ka] = sa; c1[kb] = sb;
            var c2 = [0, 0, 0]; c2[k2] = -dir; c2[ka] = sa; c2[kb] = sb;
            var q = [P(c1, ka), P(c2, ka), P(c2, kb), P(c1, kb)];
            var ref2 = [0, 0, 0];
            ref2[ka] = sa; ref2[kb] = sb;
            this.quad(q[0], q[1], q[2], q[3], side, ref2);
          }
        }
      }
      // 8 个角
      for (var ci = 0; ci < 8; ci++) {
        var cc = signs[ci];
        this.tri(P(cc, 0), P(cc, 1), P(cc, 2), side, cc);
      }
      this.pop();
      return this;
    },

    /** 圆柱（含端盖）。axis: 'y' | 'x' | 'z' */
    cylinder: function (cx, cy, cz, r, h, seg, col, axis, capCol) {
      axis = axis || 'y'; seg = seg || 16; capCol = capCol || col;
      var i, a0, a1, p0, p1;
      var half = h / 2;
      function pt(ang, off) {
        var c = Math.cos(ang) * r, s = Math.sin(ang) * r;
        if (axis === 'y') return [cx + c, cy + off, cz + s];
        if (axis === 'x') return [cx + off, cy + c, cz + s];
        return [cx + c, cy + s, cz + off];
      }
      function nrm(ang) {
        var c = Math.cos(ang), s = Math.sin(ang);
        if (axis === 'y') return [c, 0, s];
        if (axis === 'x') return [0, c, s];
        return [c, s, 0];
      }
      for (i = 0; i < seg; i++) {
        a0 = i / seg * Math.PI * 2; a1 = (i + 1) / seg * Math.PI * 2;
        var am = (a0 + a1) / 2;
        var n = nrm(am);
        var q = [pt(a0, -half), pt(a1, -half), pt(a1, half), pt(a0, half)];
        // 侧面用真实法线（逐点），避免圆柱看上去像棱柱
        this._v(q[0][0], q[0][1], q[0][2], nrm(a0)[0], nrm(a0)[1], nrm(a0)[2], col);
        this._v(q[1][0], q[1][1], q[1][2], nrm(a1)[0], nrm(a1)[1], nrm(a1)[2], col);
        this._v(q[2][0], q[2][1], q[2][2], nrm(a1)[0], nrm(a1)[1], nrm(a1)[2], col);
        this._v(q[0][0], q[0][1], q[0][2], nrm(a0)[0], nrm(a0)[1], nrm(a0)[2], col);
        this._v(q[2][0], q[2][1], q[2][2], nrm(a1)[0], nrm(a1)[1], nrm(a1)[2], col);
        this._v(q[3][0], q[3][1], q[3][2], nrm(a0)[0], nrm(a0)[1], nrm(a0)[2], col);
      }
      var refA = [0, 0, 0], refB = [0, 0, 0];
      var ai = axis === 'y' ? 1 : (axis === 'x' ? 0 : 2);
      refA[ai] = 1; refB[ai] = -1;
      for (i = 0; i < seg; i++) {
        a0 = i / seg * Math.PI * 2; a1 = (i + 1) / seg * Math.PI * 2;
        this.tri([cx + (axis === 'x' ? half : 0), cy + (axis === 'y' ? half : 0), cz + (axis === 'z' ? half : 0)],
          pt(a0, half), pt(a1, half), capCol, refA);
        this.tri([cx - (axis === 'x' ? half : 0), cy - (axis === 'y' ? half : 0), cz - (axis === 'z' ? half : 0)],
          pt(a1, -half), pt(a0, -half), capCol, refB);
      }
      return this;
    },

    /** 圆盘（单面带） */
    disc: function (cx, cy, cz, r, seg, col, axis, sign) {
      axis = axis || 'y'; seg = seg || 20; sign = sign || 1;
      var ref = [0, 0, 0]; ref[axis === 'y' ? 1 : (axis === 'x' ? 0 : 2)] = sign;
      var c = [cx, cy, cz];
      for (var i = 0; i < seg; i++) {
        var a0 = i / seg * Math.PI * 2, a1 = (i + 1) / seg * Math.PI * 2;
        var p0, p1;
        if (axis === 'y') { p0 = [cx + Math.cos(a0) * r, cy, cz + Math.sin(a0) * r]; p1 = [cx + Math.cos(a1) * r, cy, cz + Math.sin(a1) * r]; }
        else if (axis === 'x') { p0 = [cx, cy + Math.cos(a0) * r, cz + Math.sin(a0) * r]; p1 = [cx, cy + Math.cos(a1) * r, cz + Math.sin(a1) * r]; }
        else { p0 = [cx + Math.cos(a0) * r, cy + Math.sin(a0) * r, cz]; p1 = [cx + Math.cos(a1) * r, cy + Math.sin(a1) * r, cz]; }
        this.tri(c, p0, p1, col, ref);
      }
      return this;
    },

    /** 圆环（管道 / 轮胎 / 输送带滚筒） */
    torus: function (cx, cy, cz, R, r, seg, ring, col, axis) {
      axis = axis || 'y'; seg = seg || 20; ring = ring || 8;
      var pts = [];
      for (var i = 0; i <= seg; i++) {
        var a = i / seg * Math.PI * 2;
        var row = [];
        for (var j = 0; j <= ring; j++) {
          var b = j / ring * Math.PI * 2;
          var rr = R + r * Math.cos(b);
          var q = [Math.cos(a) * rr, r * Math.sin(b), Math.sin(a) * rr];
          if (axis === 'x') q = [q[1], q[0], q[2]];
          if (axis === 'z') q = [q[0], q[2], q[1]];
          row.push([cx + q[0], cy + q[1], cz + q[2]]);
        }
        pts.push(row);
      }
      for (var i2 = 0; i2 < seg; i2++) for (var j2 = 0; j2 < ring; j2++) {
        var A = pts[i2][j2], B = pts[i2 + 1][j2], C = pts[i2 + 1][j2 + 1], D = pts[i2][j2 + 1];
        var mid = [(A[0] + C[0]) / 2 - cx, (A[1] + C[1]) / 2 - cy, (A[2] + C[2]) / 2 - cz];
        var cc = [cx + Math.cos((i2 + .5) / seg * Math.PI * 2) * R, cy, cz + Math.sin((i2 + .5) / seg * Math.PI * 2) * R];
        if (axis === 'x') cc = [cx, cy + Math.cos((i2 + .5) / seg * Math.PI * 2) * R, cz + Math.sin((i2 + .5) / seg * Math.PI * 2) * R];
        if (axis === 'z') cc = [cx + Math.cos((i2 + .5) / seg * Math.PI * 2) * R, cy + Math.sin((i2 + .5) / seg * Math.PI * 2) * R, cz];
        this.quad(A, B, C, D, col, [mid[0], mid[1], mid[2]]);
      }
      return this;
    },

    /** 拉伸多边形：pts 为 [u,v] 平面点集，axis 为拉伸方向轴，thk 为厚度 */
    extrude: function (pts, axis, thk, col, capCol, center) {
      capCol = capCol || col;
      center = center || [0, 0];
      var n = pts.length, half = thk / 2;
      function W(p, w) {
        if (axis === 'y') return [p[0], w, p[1]];
        if (axis === 'x') return [w, p[1], p[0]];
        return [p[0], p[1], w];
      }
      var refA = [0, 0, 0], refB = [0, 0, 0];
      var ai = axis === 'y' ? 1 : (axis === 'x' ? 0 : 2);
      refA[ai] = 1; refB[ai] = -1;
      var cA = W(center, half), cB = W(center, -half);
      for (var i = 0; i < n; i++) {
        var p0 = pts[i], p1 = pts[(i + 1) % n];
        var a0 = W(p0, -half), a1 = W(p1, -half), b1 = W(p1, half), b0 = W(p0, half);
        var mid = [(p0[0] + p1[0]) / 2 - center[0], (p0[1] + p1[1]) / 2 - center[1]];
        var ref = axis === 'y' ? [mid[0], 0, mid[1]] : (axis === 'x' ? [0, mid[1], mid[0]] : [mid[0], mid[1], 0]);
        this.quad(a0, a1, b1, b0, col, ref);
        this.tri(cA, b0, b1, capCol, refA);
        this.tri(cB, a1, a0, capCol, refB);
      }
      return this;
    },

    /** 齿轮实体：外圈带齿，内圈带轮毂孔 */
    gear: function (cx, cy, cz, rOut, rRoot, teeth, thk, col, axis, hubCol) {
      var pts = [], i, k;
      var span = Math.PI * 2 / teeth;
      for (i = 0; i < teeth; i++) {
        var b = i * span;
        var prof = [[0, rRoot], [0.18, rRoot], [0.30, rOut], [0.50, rOut], [0.62, rRoot], [0.86, rRoot]];
        for (k = 0; k < prof.length; k++) {
          var a = b + prof[k][0] * span, r = prof[k][1];
          pts.push([Math.cos(a) * r, Math.sin(a) * r]);
        }
      }
      this.push();
      this.translate(cx, cy, cz);
      this.extrude(pts, axis, thk, col, col);
      if (hubCol) {
        var hp = [];
        for (i = 0; i < 16; i++) {
          var ang = i / 16 * Math.PI * 2;
          hp.push([Math.cos(ang) * rRoot * 0.34, Math.sin(ang) * rRoot * 0.34]);
        }
        this.extrude(hp, axis, thk * 1.12, hubCol, hubCol);
      }
      this.pop();
      return this;
    },

    /** 把另一个 Geo 合并进来（先应用当前变换） */
    merge: function (other) {
      var m = this._m, nm = this._nm;
      for (var i = 0; i < other.pos.length; i += 3) {
        var x = other.pos[i], y = other.pos[i + 1], z = other.pos[i + 2];
        this.pos.push(m[0] * x + m[4] * y + m[8] * z + m[12],
          m[1] * x + m[5] * y + m[9] * z + m[13],
          m[2] * x + m[6] * y + m[10] * z + m[14]);
        var nx = other.nrm[i], ny = other.nrm[i + 1], nz = other.nrm[i + 2];
        var ax = nm[0] * nx + nm[3] * ny + nm[6] * nz,
          ay = nm[1] * nx + nm[4] * ny + nm[7] * nz,
          az = nm[2] * nx + nm[5] * ny + nm[8] * nz;
        var l = Math.hypot(ax, ay, az) || 1;
        this.nrm.push(ax / l, ay / l, az / l);
      }
      for (var j = 0; j < other.col.length; j++) this.col.push(other.col[j]);
      return this;
    },
    isEmpty: function () { return this.pos.length === 0; },
    vertexCount: function () { return this.pos.length / 3; }
  };

  /* ================================================================ 材质桶 */
  // 每个桶对应一次 draw call，rough/metal/emit 为着色参数
  var MATERIALS = {
    paint: { rough: 0.58, metal: 0.06 },
    paintSmooth: { rough: 0.34, metal: 0.05 },
    metal: { rough: 0.38, metal: 0.72 },
    steel: { rough: 0.22, metal: 1.0 },
    brushed: { rough: 0.5, metal: 0.85 },
    rubber: { rough: 0.95, metal: 0.0 },
    plastic: { rough: 0.72, metal: 0.02 },
    glass: { rough: 0.08, metal: 0.55 },
    floor: { rough: 0.42, metal: 0.02 },
    emit: { rough: 1.0, metal: 0.0, emit: 1.0 },
    decal: { rough: 0.7, metal: 0.0, decal: 1.0 }
  };

  /* ================================================================ 渲染器 */
  function Renderer(canvas, opts) {
    opts = opts || {};
    var gl = canvas.getContext('webgl2', {
      antialias: true, alpha: false, depth: true, stencil: false,
      preserveDrawingBuffer: true, powerPreference: 'high-performance'
    });
    if (!gl) throw new Error('当前浏览器不支持 WebGL2');
    this.canvas = canvas;
    this.gl = gl;
    this.shadowSize = opts.shadowSize || 4096;
    this.batches = {};   // matKey -> {vao, count}
    this.order = [];
    this.stats = { draws: 0, tris: 0, fps: 0 };

    this._initShadow();
    this._initMain();
    this._initDepth();
    this._initSky();

    gl.enable(gl.DEPTH_TEST);
    gl.enable(gl.CULL_FACE);
    gl.cullFace(gl.BACK);
    gl.clearColor(0.055, 0.065, 0.085, 1);
  }

  Renderer.prototype = {
    /* --------------------------------------------------- 着色器编译 */
    _prog: function (vsSrc, fsSrc) {
      var gl = this.gl;
      function sh(type, src) {
        var s = gl.createShader(type);
        gl.shaderSource(s, src); gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
          throw new Error('着色器编译失败: ' + gl.getShaderInfoLog(s) + '\n' + src);
        }
        return s;
      }
      var p = gl.createProgram();
      gl.attachShader(p, sh(gl.VERTEX_SHADER, vsSrc));
      gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fsSrc));
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error('着色器链接失败: ' + gl.getProgramInfoLog(p));
      var u = {}, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
      for (var i = 0; i < n; i++) { var info = gl.getActiveUniform(p, i); u[info.name] = gl.getUniformLocation(p, info.name); }
      return { prog: p, u: u };
    },

    _initMain: function () {
      var VS_BASE = `#version 300 es
precision highp float;
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNrm;
layout(location=2) in vec3 aCol;
uniform mat4 uViewProj;
uniform mat4 uModel;
uniform mat3 uNormalMat;
out vec3 vWorld;
out vec3 vNormal;
out vec3 vColor;
void main(){
  vec4 wp = uModel * vec4(aPos,1.0);
  vWorld = wp.xyz;
  vNormal = normalize(uNormalMat * aNrm);
  vColor = aCol;
  gl_Position = uViewProj * wp;
}`;
      var VS_INST = `#version 300 es
precision highp float;
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNrm;
layout(location=2) in vec3 aCol;
layout(location=3) in vec4 iM0;
layout(location=4) in vec4 iM1;
layout(location=5) in vec4 iM2;
layout(location=6) in vec4 iM3;
uniform mat4 uViewProj;
out vec3 vWorld;
out vec3 vNormal;
out vec3 vColor;
void main(){
  mat4 M = mat4(iM0,iM1,iM2,iM3);
  vec4 wp = M * vec4(aPos,1.0);
  vWorld = wp.xyz;
  vNormal = normalize(mat3(M) * aNrm);
  vColor = aCol;
  gl_Position = uViewProj * wp;
}`;
      var FS = `#version 300 es
precision highp float;
precision highp sampler2D;
in vec3 vWorld; in vec3 vNormal; in vec3 vColor;
out vec4 fragColor;

uniform vec3 uCamPos;
uniform vec3 uLightDir;      // 指向光源
uniform vec3 uLightColor;
uniform vec3 uSkyColor;
uniform vec3 uGroundColor;
uniform vec3 uFillDir;
uniform vec3 uFillColor;
uniform float uRough; uniform float uMetal; uniform float uEmissive;
uniform float uTintAmt; uniform vec3 uTintColor;
uniform float uHighlight;
uniform vec3 uFogColor; uniform float uFogDensity;
uniform mat4 uLightVP;
uniform sampler2D uShadow;
uniform float uShadowTexel;
uniform float uShadowOn;
uniform float uTime;

float unpackDepth(vec2 uv){ return texture(uShadow, uv).r; }

float shadowAt(vec3 wp, float ndl){
  if(uShadowOn < 0.5) return 1.0;
  vec4 sp = uLightVP * vec4(wp,1.0);
  vec3 p = sp.xyz / sp.w * 0.5 + 0.5;
  if(p.x<0.002||p.x>0.998||p.y<0.002||p.y>0.998||p.z>1.0) return 1.0;
  float bias = max(0.0022*(1.0-ndl), 0.00045);
  float sum = 0.0;
  for(int y=-1;y<=1;y++){
    for(int x=-1;x<=1;x++){
      float d = unpackDepth(p.xy + vec2(float(x),float(y))*uShadowTexel*1.0);
      sum += (p.z - bias > d) ? 0.0 : 1.0;
    }
  }
  return sum / 9.0;
}

void main(){
  vec3 N = normalize(vNormal);
  vec3 V = normalize(uCamPos - vWorld);

  // 顶点色按 sRGB 存储，进入着色前转成线性反照率（这才是物理正确的做法）
  vec3 base = pow(max(vColor, vec3(0.0)), vec3(2.2));
  base = mix(base, pow(max(uTintColor, vec3(0.0)), vec3(2.2)), uTintAmt);

  float ndl = max(dot(N, uLightDir), 0.0);
  float sh = shadowAt(vWorld, ndl);
  vec3 direct = uLightColor * ndl * sh;

  // 半球环境光：天光 + 地面反射
  float hemi = 0.5 + 0.5*N.y;
  vec3 ambient = mix(uGroundColor, uSkyColor, hemi);

  // 补光（无阴影，柔化暗部）
  float fill = max(dot(N, normalize(uFillDir)), 0.0) * 0.45;
  vec3 light = direct + ambient + uFillColor*fill;

  // 高光
  vec3 H = normalize(uLightDir + V);
  float shin = mix(4.0, 260.0, pow(1.0-uRough, 2.0));
  float specPow = pow(max(dot(N,H),0.0), shin);
  float specScale = mix(0.035, 1.0, uMetal) * (0.25 + 0.75*(1.0-uRough));
  vec3 specular = uLightColor * specPow * specScale * sh * (0.35 + 0.65*max(ndl,0.15));

  // 菲涅尔边缘（金属）
  float fres = pow(1.0 - max(dot(N,V),0.0), 5.0);
  vec3 rim = uSkyColor * fres * (0.08 + 0.5*uMetal);

  vec3 color = base * light + specular + rim;
  color += base * uEmissive;

  // 选中/悬停高亮：加一圈脉冲描边感
  if(uHighlight > 0.0){
    float pulse = 0.55 + 0.45*sin(uTime*4.0);
    color += vec3(0.15,0.75,1.0) * uHighlight * (0.18 + 0.85*fres*1.6) * pulse;
  }

  // 距离雾
  float dist = length(uCamPos - vWorld);
  float fog = 1.0 - exp(-pow(dist*uFogDensity, 2.0));
  color = mix(color, uFogColor, clamp(fog,0.0,0.92));

  // ACES 近似 + 伽马
  color = color * 1.06;
  vec3 a = color*(2.51*color+0.03), b = color*(2.43*color+0.59)+0.14;
  color = clamp(a/b, 0.0, 1.0);
  color = pow(color, vec3(1.0/2.2));
  fragColor = vec4(color, 1.0);
}`;
      this.main = this._prog(VS_BASE, FS);
      this.mainInst = this._prog(VS_INST, FS);
    },

    _initDepth: function () {
      var VS = `#version 300 es
precision highp float;
layout(location=0) in vec3 aPos;
uniform mat4 uLightVP; uniform mat4 uModel;
void main(){ gl_Position = uLightVP * uModel * vec4(aPos,1.0); }`;
      var FS = `#version 300 es
precision highp float;
void main(){}`;
      this.depth = this._prog(VS, FS);
    },

    _initSky: function () {
      var VS = `#version 300 es
precision highp float;
layout(location=0) in vec2 aPos;
uniform mat4 uInvVP;
out vec3 vDir;
void main(){
  vec4 p = uInvVP * vec4(aPos, 0.0, 1.0);
  vDir = normalize(p.xyz / p.w);
  gl_Position = vec4(aPos, 0.999, 1.0);
}`;
      var FS = `#version 300 es
precision highp float;
in vec3 vDir; out vec4 o;
uniform vec3 uTop; uniform vec3 uBottom; uniform vec3 uHorizon;
void main(){
  float t = clamp(vDir.y*1.35+0.12, 0.0, 1.0);
  vec3 c = mix(uHorizon, uTop, pow(t,0.75));
  c = mix(uBottom, c, clamp(vDir.y*3.0+0.42,0.0,1.0));
  o = vec4(pow(c, vec3(1.0/2.2)), 1.0);
}`;
      this.sky = this._prog(VS, FS);
      var vao = this.gl.createVertexArray();
      this.gl.bindVertexArray(vao);
      var b = this.gl.createBuffer();
      this.gl.bindBuffer(this.gl.ARRAY_BUFFER, b);
      this.gl.bufferData(this.gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), this.gl.STATIC_DRAW);
      this.gl.enableVertexAttribArray(0);
      this.gl.vertexAttribPointer(0, 2, this.gl.FLOAT, false, 0, 0);
      this.gl.bindVertexArray(null);
      this.skyVao = vao;
    },

    _initShadow: function () {
      var gl = this.gl, S = this.shadowSize;
      this.shadowTex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, this.shadowTex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, S, S, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, null);
      // 深度纹理在普通 sampler 下必须用 NEAREST，否则纹理不完整、采样恒为 0
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_MODE, gl.NONE);
      this.shadowFbo = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.shadowFbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, this.shadowTex, 0);
      gl.drawBuffers([gl.NONE]);
      gl.readBuffer(gl.NONE);
      var status = gl.checkFramebufferStatus(gl.FRAMEBUFFER);
      this.shadowStatus = status === gl.FRAMEBUFFER_COMPLETE ? 'complete' : ('incomplete:' + status);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      if (status !== gl.FRAMEBUFFER_COMPLETE) {
        this.shadowSize = 0;
        console.warn('阴影缓冲创建失败，已自动关闭阴影：', status);
      }
    },

    /* ------------------------------------------------ 上传静态几何 */
    addStatic: function (geo, matKey) {
      if (!geo || geo.isEmpty()) return;
      if (!this.batches[matKey]) this.batches[matKey] = { geos: [], dirty: true, vao: null, count: 0 };
      this.batches[matKey].geos.push({ pos: geo.pos, nrm: geo.nrm, col: geo.col });
      this.batches[matKey].dirty = true;
    },

    _upload: function (batch) {
      var gl = this.gl;
      var pos = [], nrm = [], col = [];
      for (var i = 0; i < batch.geos.length; i++) {
        var g = batch.geos[i];
        for (var j = 0; j < g.pos.length; j++) pos.push(g.pos[j]);
        for (var k = 0; k < g.nrm.length; k++) nrm.push(g.nrm[k]);
        for (var m = 0; m < g.col.length; m++) col.push(g.col[m]);
      }
      var P = new Float32Array(pos), N = new Float32Array(nrm), C = new Float32Array(col);
      var vao = gl.createVertexArray();
      gl.bindVertexArray(vao);
      var b0 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b0);
      gl.bufferData(gl.ARRAY_BUFFER, P, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      var b1 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b1);
      gl.bufferData(gl.ARRAY_BUFFER, N, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 0, 0);
      var b2 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b2);
      gl.bufferData(gl.ARRAY_BUFFER, C, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(2); gl.vertexAttribPointer(2, 3, gl.FLOAT, false, 0, 0);
      gl.bindVertexArray(null);
      batch.vao = vao;
      batch.count = P.length / 3;
      batch.dirty = false;
    },

    bake: function () {
      for (var k in this.batches) if (this.batches[k].dirty) this._upload(this.batches[k]);
    },

    /** 生成一个动态网格（可带层级变换） */
    createMesh: function (geo, matKey) {
      if (!geo || geo.isEmpty()) return null;
      var gl = this.gl;
      var P = new Float32Array(geo.pos), N = new Float32Array(geo.nrm), C = new Float32Array(geo.col);
      var vao = gl.createVertexArray();
      gl.bindVertexArray(vao);
      var b0 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b0);
      gl.bufferData(gl.ARRAY_BUFFER, P, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      var b1 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b1);
      gl.bufferData(gl.ARRAY_BUFFER, N, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 0, 0);
      var b2 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b2);
      gl.bufferData(gl.ARRAY_BUFFER, C, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(2); gl.vertexAttribPointer(2, 3, gl.FLOAT, false, 0, 0);
      gl.bindVertexArray(null);
      return { vao: vao, count: P.length / 3, mat: matKey || 'paint', pos: [0, 0, 0], rot: [0, 0, 0], scale: [1, 1, 1], visible: true, tint: 0, highlight: 0, world: M4.create(), node: null };
    },

    /** 实例化网格：同一几何绘制 N 份，用于缓存区料箱、周转托盘等大量重复物件 */
    createInstanced: function (geo, matKey, capacity) {
      if (!geo || geo.isEmpty() || !capacity) return null;
      var gl = this.gl;
      var P = new Float32Array(geo.pos), N = new Float32Array(geo.nrm), C = new Float32Array(geo.col);
      var vao = gl.createVertexArray();
      gl.bindVertexArray(vao);
      var b0 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b0);
      gl.bufferData(gl.ARRAY_BUFFER, P, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      var b1 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b1);
      gl.bufferData(gl.ARRAY_BUFFER, N, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 0, 0);
      var b2 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b2);
      gl.bufferData(gl.ARRAY_BUFFER, C, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(2); gl.vertexAttribPointer(2, 3, gl.FLOAT, false, 0, 0);
      var inst = new Float32Array(capacity * 16);
      var b3 = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b3);
      gl.bufferData(gl.ARRAY_BUFFER, inst, gl.DYNAMIC_DRAW);
      for (var k = 0; k < 4; k++) {
        gl.enableVertexAttribArray(3 + k);
        gl.vertexAttribPointer(3 + k, 4, gl.FLOAT, false, 64, k * 16);
        gl.vertexAttribDivisor(3 + k, 1);
      }
      gl.bindVertexArray(null);
      return {
        vao: vao, count: P.length / 3, instanceCount: 0, cap: capacity,
        mat: matKey || 'paint', buf: b3, data: inst, dirty: true, visible: true, noShadow: true
      };
    },

    setInstance: function (inst, index, m) {
      if (index >= inst.cap) return;
      inst.data.set(m, index * 16);
      inst.dirty = true;
      if (index + 1 > inst.instanceCount) inst.instanceCount = index + 1;
    },

    /* --------------------------------------------------------- 相机 */
    setCamera: function (viewProj, camPos, invVP) {
      this.viewProj = viewProj; this.camPos = camPos; this.invVP = invVP;
    },
    setLight: function (dir, color, sky, ground, fillDir, fillColor, bounds) {
      var l = Math.hypot(dir[0], dir[1], dir[2]) || 1;
      dir = [dir[0] / l, dir[1] / l, dir[2] / l];
      this.light = { dir: dir, color: color, sky: sky, ground: ground, fillDir: fillDir, fillColor: fillColor };
      // 平行光正交阴影相机：包住整个车间
      var d = dir;
      var center = [(bounds[0] + bounds[1]) / 2, 0, (bounds[2] + bounds[3]) / 2];
      var size = Math.max(bounds[1] - bounds[0], bounds[3] - bounds[2]) * 0.78;
      var eye = [center[0] + d[0] * size * 2.4, center[1] + d[1] * size * 2.4, center[2] + d[2] * size * 2.4];
      var view = M4.lookAt(eye, center, [0, 1, 0], new Float32Array(16));
      var proj = M4.ortho(-size, size, -size, size, 1, size * 6.0, new Float32Array(16));
      this.lightVP = M4.multiply(proj, view, new Float32Array(16));
      this.lightEye = eye;
    },
    setFog: function (color, density) { this.fog = { color: color, density: density }; },

    /* --------------------------------------------------------- 绘制 */
    _drawBatches: function (prog, useModel) {
      var gl = this.gl;
      for (var k in this.batches) {
        var b = this.batches[k];
        if (!b.vao) continue;
        var mat = MATERIALS[k] || MATERIALS.paint;
        gl.bindVertexArray(b.vao);
        if (useModel) {
          gl.uniformMatrix4fv(prog.u.uModel, false, M4.identity(_IDENT));
          gl.uniform1f(prog.u.uRough, mat.rough);
          gl.uniform1f(prog.u.uMetal, mat.metal);
          gl.uniform1f(prog.u.uEmissive, mat.emit || 0.0);
          gl.uniform1f(prog.u.uTintAmt, 0);
          gl.uniform1f(prog.u.uHighlight, 0);
        } else {
          gl.uniformMatrix4fv(prog.u.uModel, false, M4.identity(_IDENT));
        }
        gl.drawArrays(gl.TRIANGLES, 0, b.count);
        this.stats.draws++; this.stats.tris += b.count / 3;
      }
    },

    _walk: function (list, fn) {
      for (var i = 0; i < list.length; i++) {
        var m = list[i];
        if (!m || !m.visible) continue;
        fn(m);
      }
    },

    render: function (scene, time) {
      var gl = this.gl;
      this.stats.draws = 0; this.stats.tris = 0;
      var dyn = scene.dynamic || [];
      var self = this;

      // ---- 阴影 pass
      var shadowOn = scene.shadowOn !== false;
      if (shadowOn) {
        gl.bindFramebuffer(gl.FRAMEBUFFER, this.shadowFbo);
        gl.viewport(0, 0, this.shadowSize, this.shadowSize);
        gl.clear(gl.DEPTH_BUFFER_BIT);
        gl.useProgram(this.depth.prog);
        gl.uniformMatrix4fv(this.depth.u.uLightVP, false, this.lightVP);
        gl.enable(gl.POLYGON_OFFSET_FILL);
        gl.polygonOffset(2.0, 4.0);
        gl.cullFace(gl.FRONT);
        this._drawBatches(this.depth, false);
        for (var i = 0; i < dyn.length; i++) {
          var m = dyn[i];
          if (!m || !m.visible || m.noShadow) continue;
          gl.bindVertexArray(m.vao);
          gl.uniformMatrix4fv(this.depth.u.uModel, false, m.world);
          gl.drawArrays(gl.TRIANGLES, 0, m.count);
        }
        gl.cullFace(gl.BACK);
        gl.disable(gl.POLYGON_OFFSET_FILL);
      }

      // ---- 主 pass
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, this.canvas.width, this.canvas.height);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

      // 天空
      gl.disable(gl.DEPTH_TEST);
      gl.useProgram(this.sky.prog);
      gl.uniformMatrix4fv(this.sky.u.uInvVP, false, this.invVP);
      gl.uniform3fv(this.sky.u.uTop, scene.skyTop || [0.05, 0.09, 0.16]);
      gl.uniform3fv(this.sky.u.uBottom, scene.skyBottom || [0.02, 0.03, 0.05]);
      gl.uniform3fv(this.sky.u.uHorizon, scene.skyHorizon || [0.13, 0.18, 0.24]);
      gl.bindVertexArray(this.skyVao);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      gl.enable(gl.DEPTH_TEST);

      var p = this.main;
      gl.useProgram(p.prog);
      gl.uniformMatrix4fv(p.u.uViewProj, false, this.viewProj);
      gl.uniform3fv(p.u.uCamPos, this.camPos);
      gl.uniform3fv(p.u.uLightDir, this.light.dir);
      gl.uniform3fv(p.u.uLightColor, this.light.color);
      gl.uniform3fv(p.u.uSkyColor, this.light.sky);
      gl.uniform3fv(p.u.uGroundColor, this.light.ground);
      gl.uniform3fv(p.u.uFillDir, this.light.fillDir);
      gl.uniform3fv(p.u.uFillColor, this.light.fillColor);
      gl.uniformMatrix4fv(p.u.uLightVP, false, this.lightVP);
      gl.uniform1f(p.u.uShadowTexel, 1.0 / this.shadowSize);
      gl.uniform1f(p.u.uShadowOn, shadowOn ? 1.0 : 0.0);
      gl.uniform3fv(p.u.uFogColor, this.fog.color);
      gl.uniform1f(p.u.uFogDensity, this.fog.density);
      gl.uniform1f(p.u.uTime, time);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, this.shadowTex);
      gl.uniform1i(p.u.uShadow, 0);

      this._drawBatches(p, true);

      for (var j = 0; j < dyn.length; j++) {
        var d = dyn[j];
        if (!d || !d.visible) continue;
        var mat = MATERIALS[d.mat] || MATERIALS.paint;
        gl.bindVertexArray(d.vao);
        gl.uniformMatrix4fv(p.u.uModel, false, d.world);
        gl.uniformMatrix3fv(p.u.uNormalMat, false, M4.normalMatrix(d.world, _NM));
        gl.uniform1f(p.u.uRough, mat.rough);
        gl.uniform1f(p.u.uMetal, mat.metal);
        gl.uniform1f(p.u.uEmissive, (mat.emit || 0) * (d.emitScale === undefined ? 1 : d.emitScale));
        gl.uniform1f(p.u.uTintAmt, d.tint || 0);
        gl.uniform3fv(p.u.uTintColor, d.tintColor || [1, 1, 1]);
        gl.uniform1f(p.u.uHighlight, d.highlight || 0);
        gl.drawArrays(gl.TRIANGLES, 0, d.count);
        self.stats.draws++; self.stats.tris += d.count / 3;
      }

      // ---- 实例化批次（缓存料箱、周转托盘等）
      var insts = scene.instanced || [];
      if (insts.length) {
        var pi = this.mainInst;
        gl.useProgram(pi.prog);
        gl.uniformMatrix4fv(pi.u.uViewProj, false, this.viewProj);
        gl.uniform3fv(pi.u.uCamPos, this.camPos);
        gl.uniform3fv(pi.u.uLightDir, this.light.dir);
        gl.uniform3fv(pi.u.uLightColor, this.light.color);
        gl.uniform3fv(pi.u.uSkyColor, this.light.sky);
        gl.uniform3fv(pi.u.uGroundColor, this.light.ground);
        gl.uniform3fv(pi.u.uFillDir, this.light.fillDir);
        gl.uniform3fv(pi.u.uFillColor, this.light.fillColor);
        gl.uniformMatrix4fv(pi.u.uLightVP, false, this.lightVP);
        gl.uniform1f(pi.u.uShadowTexel, 1.0 / this.shadowSize);
        gl.uniform1f(pi.u.uShadowOn, shadowOn ? 1.0 : 0.0);
        gl.uniform3fv(pi.u.uFogColor, this.fog.color);
        gl.uniform1f(pi.u.uFogDensity, this.fog.density);
        gl.uniform1f(pi.u.uTime, time);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, this.shadowTex);
        gl.uniform1i(pi.u.uShadow, 0);
        gl.uniform1f(pi.u.uTintAmt, 0);
        gl.uniform1f(pi.u.uHighlight, 0);
        for (var q = 0; q < insts.length; q++) {
          var im = insts[q];
          if (!im || !im.visible || im.instanceCount === 0) continue;
          if (im.dirty) {
            gl.bindBuffer(gl.ARRAY_BUFFER, im.buf);
            gl.bufferSubData(gl.ARRAY_BUFFER, 0, im.data);
            im.dirty = false;
          }
          var m2 = MATERIALS[im.mat] || MATERIALS.paint;
          gl.uniform1f(pi.u.uRough, m2.rough);
          gl.uniform1f(pi.u.uMetal, m2.metal);
          gl.uniform1f(pi.u.uEmissive, m2.emit || 0.0);
          gl.bindVertexArray(im.vao);
          gl.drawArraysInstanced(gl.TRIANGLES, 0, im.count, im.instanceCount);
          self.stats.draws++; self.stats.tris += im.count / 3 * im.instanceCount;
        }
      }
      gl.bindVertexArray(null);
    }
  };

  var _IDENT = M4.create();
  var _NM = new Float32Array(9);

  WS.Geo = Geo;
  WS.MATERIALS = MATERIALS;
  WS.Renderer = Renderer;
})(window);
