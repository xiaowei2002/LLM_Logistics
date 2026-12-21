/* =============================================================================
 * 齿轮车间交互式三维仿真 —— 场景装配
 * 严格按项目的栅格布局（52 x 38 格，2m/格）生成地面、通道、工位、缓存、
 * 充电位、停车位、维修位与厂区结构，不改变任何一台设备坐标。
 * ========================================================================== */
(function (global) {
  'use strict';
  var WS = global.WS || (global.WS = {});
  var M4 = WS.M4, util = WS.util, Geo = WS.Geo, models = WS.models, C = models.C;

  /* ------------------------------------------------------------- 场景节点 */
  function Node(name, mesh) {
    this.name = name || '';
    this.mesh = mesh || null;
    this.children = [];
    this.pos = [0, 0, 0];
    this.rot = [0, 0, 0];
    this.scale = [1, 1, 1];
    this.visible = true;
    this.world = M4.create();
  }
  Node.prototype.add = function (child) { this.children.push(child); return child; };
  Node.prototype.update = function (parentWorld) {
    var m = _tmpM, tmp = _tmpM2, out = _tmpM3;
    M4.identity(m);
    if (this.scale[0] !== 1 || this.scale[1] !== 1 || this.scale[2] !== 1) {
      M4.multiply(m, M4.scaling(this.scale[0], this.scale[1], this.scale[2], tmp), out);
      m = out.slice();
    }
    if (this.rot[1]) { M4.multiply(m, M4.rotationY(this.rot[1], tmp), out); m = out.slice(); }
    if (this.rot[0]) { M4.multiply(m, M4.rotationX(this.rot[0], tmp), out); m = out.slice(); }
    if (this.rot[2]) { M4.multiply(m, M4.rotationZ(this.rot[2], tmp), out); m = out.slice(); }
    M4.multiply(m, M4.translation(this.pos[0], this.pos[1], this.pos[2], tmp), out);
    var w = parentWorld ? M4.multiply(parentWorld, out, this.world) : M4.copy(out, this.world);
    if (this.mesh) M4.copy(w, this.mesh.world);
    for (var i = 0; i < this.children.length; i++) this.children[i].update(w);
  };
  var _tmpM = M4.create(), _tmpM2 = M4.create(), _tmpM3 = M4.create();

  /* ================================================================ 车间 */
  function Workshop(renderer, data) {
    this.r = renderer;
    this.data = data;
    this.layout = data.layout;
    this.meta = data.meta;
    this.cell = this.layout.cell || 2;
    this.cols = this.layout.cols;
    this.rows = this.layout.rows;
    this.W = this.cols * this.cell;
    this.H = this.rows * this.cell;
    this.root = new Node('root');
    this.dynamic = [];
    this.instanced = [];
    this.pickables = [];
    this.labels = [];
    this.machines = [];
    this.amrs = [];
    this.chargers = [];
    this.bins = [];
    this.roadSet = new Set(this.layout.roads.map(function (p) { return p[0] + ',' + p[1]; }));
    this.stageColors = (this.meta.stages || []).map(function (s) { return util.hex(s.color); });
    this._build();
  }

  Workshop.prototype.walkable = function (x, y) { return this.roadSet.has(x + ',' + y); };

  /* ------------------------------------------------------------ 总装 */
  Workshop.prototype._build = function () {
    this._buildFloor();
    this._buildWalls();
    this._buildStructure();
    this._buildMachines();
    this._buildRacks();
    this._buildChargers();
    this._buildWarehouse();
    this._buildRepairBay();
    this._buildProps();
    this._buildFleet();
    this._buildBinInstances();
    this._buildRoutePreview();
    this._buildSelectionRing();
    this.r.bake();
  };

  /* ---------------------------------------------------------- 地面与标线 */
  Workshop.prototype._buildFloor = function () {
    var S = this.cell, cols = this.cols, rows = this.rows, self = this;
    var g = new Geo();
    var rnd = util.rng(20260426);
    var base = util.hex('#4a5157'), road = util.hex('#575f66'), junction = util.hex('#5b6672');
    var stages = this.meta.stages || [];
    var stageTint = stages.map(function (s) {
      // 先把工段色去饱和再压暗，避免地坪出现大块糖果色
      var c = util.mixHex(s.color, '#7d848b', 0.45);
      return util.shade(util.mixHex('#575f66', c, 0.30), 0.92);
    });

    function flat(x0, z0, x1, z1, y, col) {
      g.quad([x0, y, z1], [x1, y, z1], [x1, y, z0], [x0, y, z0], col, [0, 1, 0]);
    }
    // 车间地坪：逐格铺贴，带轻微色差
    for (var y = 0; y < rows; y++) {
      for (var x = 0; x < cols; x++) {
        var walk = this.walkable(x, y);
        var c = walk ? road : base;
        // 工段色带：每个工段的设备列前方铺一条淡色地坪
        if (walk) {
          for (var s = 0; s < stages.length; s++) {
            var bx = 4 + s * 8;
            if (x >= bx && x < bx + 4) { c = stageTint[s]; }
          }
        }
        var j = 0.95 + rnd() * 0.1;
        flat(x * S, y * S, x * S + S, y * S + S, 0, util.shade(c, j));
      }
    }
    // 通道边缘黄线：只在通道与非通道交界处出现，与栅格完全一致
    var line = C.hazard, lw = 0.1, ly = 0.008;
    for (var i = 0; i < this.layout.roads.length; i++) {
      var p = this.layout.roads[i], gx = p[0], gy = p[1];
      var x0 = gx * S, z0 = gy * S, x1 = x0 + S, z1 = z0 + S;
      if (!this.walkable(gx, gy - 1)) flat(x0, z0, x1, z0 + lw, ly, line);
      if (!this.walkable(gx, gy + 1)) flat(x0, z1 - lw, x1, z1, ly, line);
      if (!this.walkable(gx - 1, gy)) flat(x0, z0, x0 + lw, z1, ly, line);
      if (!this.walkable(gx + 1, gy)) flat(x1 - lw, z0, x1, z1, ly, line);
      // 直通段画中线虚线
      var hOnly = this.walkable(gx - 1, gy) && this.walkable(gx + 1, gy) &&
        !this.walkable(gx, gy - 1) && !this.walkable(gx, gy + 1);
      var vOnly = this.walkable(gx, gy - 1) && this.walkable(gx, gy + 1) &&
        !this.walkable(gx - 1, gy) && !this.walkable(gx + 1, gy);
      if ((gx + gy) % 2 === 0) {
        if (hOnly) flat(x0 + S * 0.28, gy * S + S / 2 - 0.04, x1 - S * 0.28, gy * S + S / 2 + 0.04, ly, util.hex('#c2cad2'));
        if (vOnly) flat(x0 + S / 2 - 0.04, z0 + S * 0.28, x0 + S / 2 + 0.04, z1 - S * 0.28, ly, util.hex('#c2cad2'));
      }
    }
    // 路口区域（junction_zones）铺浅蓝
    var jz = this.layout.junctions || {};
    for (var key in jz) {
      var pts = jz[key];
      for (var k = 0; k < pts.length; k++) {
        flat(pts[k][0] * S + 0.1, pts[k][1] * S + 0.1, pts[k][0] * S + S - 0.1, pts[k][1] * S + S - 0.1, 0.004, junction);
      }
    }
    this.r.addStatic(g, 'floor');

    // V32 模块环路 / 中央双向道 / 开口通道的高亮铺装
    var lanes = this.layout.lanes || [];
    if (lanes.length) {
      var lg = new Geo(), laneCol = {
        ring: util.hex('#4f5964'), central: util.hex('#5c574a'), aisle: util.hex('#535b64')
      }, lineCol = util.hex('#c9d3dc'), ly = 0.0045;
      lanes.forEach(function (ln) {
        var type = ln[0], x0 = ln[1] * S, z0 = ln[2] * S, x1 = ln[3] * S, z1 = ln[4] * S;
        lg.quad([x0, ly, z1], [x1, ly, z1], [x1, ly, z0], [x0, ly, z0], laneCol[type] || laneCol.aisle, [0, 1, 0]);
        if (type === 'central') {
          for (var dx = x0 + 0.6; dx < x1 - 0.6; dx += 1.6) {
            lg.quad([dx, ly + 0.001, z0 + (z1 - z0) / 2 + 0.045], [dx + 0.7, ly + 0.001, z0 + (z1 - z0) / 2 + 0.045],
              [dx + 0.7, ly + 0.001, z0 + (z1 - z0) / 2 - 0.045], [dx, ly + 0.001, z0 + (z1 - z0) / 2 - 0.045], lineCol, [0, 1, 0]);
          }
        }
      });
      this.r.addStatic(lg, 'lanePaint');
    }

    // 工位地脚 / 警示条 / 服务点地贴 / 停车位
    var deco = new Geo();
    var pads = new Geo();
    var aoBase = util.hex('#575f66');
    this.layout.machines.forEach(function (m) {
      var xs = m.cells.map(function (q) { return q[0]; }), ys = m.cells.map(function (q) { return q[1]; });
      var cx = (Math.min.apply(null, xs) + Math.max.apply(null, xs) + 1) * S / 2;
      var cz = (Math.min.apply(null, ys) + Math.max.apply(null, ys) + 1) * S / 2;
      // 轻微的地脚暗边，让设备与地面之间有一道极淡的过渡（真实投影由阴影贴图负责）
      var steps = [[3.16, 0.9], [2.86, 0.82]];
      steps.forEach(function (st, i) {
        var c = util.shade(aoBase, st[1]);
        var h = S + 0.36 * (2 - i) / 2;
        pads.quad([cx - h, 0.0035 + i * 0.0015, cz + h], [cx + h, 0.0035 + i * 0.0015, cz + h],
          [cx + h, 0.0035 + i * 0.0015, cz - h], [cx - h, 0.0035 + i * 0.0015, cz - h], c, [0, 1, 0]);
      });
      deco.box(cx, 0.055, cz, S * 2 + 0.44, 0.11, S * 2 + 0.44, util.hex('#6d747a'), { top: util.hex('#7c8389') });
      deco.box(cx, 0.122, cz + S + 0.17, S * 1.85, 0.014, 0.14, C.hazard);
      deco.box(cx, 0.122, cz - S - 0.17, S * 1.85, 0.014, 0.14, C.hazard);
      deco.box(cx + S + 0.17, 0.122, cz, 0.14, 0.014, S * 1.85, C.hazard);
      deco.box(cx - S - 0.17, 0.122, cz, 0.14, 0.014, S * 1.85, C.hazard);
      self.pickables.push({
        kind: 'machine', id: m.id, stage: m.stage, label: m.label,
        min: [cx - S - 0.4, 0, cz - S - 0.4], max: [cx + S + 0.4, 3.8, cz + S + 0.4],
        center: [cx, 1.6, cz], labelY: 3.4
      });
    });
    this.r.addStatic(deco, 'paint');

    for (var name in this.layout.services) {
      var q = this.layout.services[name];
      var px = q[0] * S + S / 2, pz = q[1] * S + S / 2;
      var kind = name.indexOf(':in') > 0 ? 'in' : (name.indexOf(':out') > 0 ? 'out' : 'hub');
      var col = kind === 'in' ? util.hex('#1f6b56') : (kind === 'out' ? util.hex('#8a5c15') : util.hex('#2b5580'));
      var yy = 0.012, w = S * 0.4, t = 0.08;
      [[-1, -1], [1, -1], [1, 1], [-1, 1]].forEach(function (d) {
        var qx = px + d[0] * (S / 2 - w / 2 - 0.05), qz = pz + d[1] * (S / 2 - t / 2 - 0.05);
        pads.quad([qx - w / 2, yy, qz + t / 2], [qx + w / 2, yy, qz + t / 2], [qx + w / 2, yy, qz - t / 2], [qx - w / 2, yy, qz - t / 2], col, [0, 1, 0]);
        pads.quad([px + d[0] * (S / 2 - t / 2 - 0.05) - t / 2, yy, pz + d[1] * (S / 2 - w / 2 - 0.05) + w / 2],
          [px + d[0] * (S / 2 - t / 2 - 0.05) + t / 2, yy, pz + d[1] * (S / 2 - w / 2 - 0.05) + w / 2],
          [px + d[0] * (S / 2 - t / 2 - 0.05) + t / 2, yy, pz + d[1] * (S / 2 - w / 2 - 0.05) - w / 2],
          [px + d[0] * (S / 2 - t / 2 - 0.05) - t / 2, yy, pz + d[1] * (S / 2 - w / 2 - 0.05) - w / 2], col, [0, 1, 0]);
      });
      pads.quad([px - S * 0.06, yy, pz + S * 0.26], [px + S * 0.06, yy, pz + S * 0.26], [px + S * 0.06, yy, pz - S * 0.26], [px - S * 0.06, yy, pz - S * 0.26], col, [0, 1, 0]);
      pads.quad([px - S * 0.26, yy, pz + S * 0.06], [px + S * 0.26, yy, pz + S * 0.06], [px + S * 0.26, yy, pz - S * 0.06], [px - S * 0.26, yy, pz - S * 0.06], col, [0, 1, 0]);
      this.pickables.push({
        kind: 'service', id: name, min: [px - S / 2, 0, pz - S / 2], max: [px + S / 2, 0.6, pz + S / 2],
        center: [px, 0.1, pz], labelY: 0.7
      });
    }
    this.layout.parking.forEach(function (p) {
      var px = p[0] * S + S / 2, pz = p[1] * S + S / 2, c2 = util.hex('#dbe3ea'), yy = 0.014;
      pads.quad([px - S * 0.43, yy, pz + S * 0.44 + 0.035], [px + S * 0.43, yy, pz + S * 0.44 + 0.035], [px + S * 0.43, yy, pz + S * 0.44 - 0.035], [px - S * 0.43, yy, pz + S * 0.44 - 0.035], c2, [0, 1, 0]);
      pads.quad([px - S * 0.43, yy, pz - S * 0.44 + 0.035], [px + S * 0.43, yy, pz - S * 0.44 + 0.035], [px + S * 0.43, yy, pz - S * 0.44 - 0.035], [px - S * 0.43, yy, pz - S * 0.44 - 0.035], c2, [0, 1, 0]);
      pads.quad([px - S * 0.43 - 0.035, yy, pz + S * 0.44], [px - S * 0.43 + 0.035, yy, pz + S * 0.44], [px - S * 0.43 + 0.035, yy, pz - S * 0.44], [px - S * 0.43 - 0.035, yy, pz - S * 0.44], c2, [0, 1, 0]);
      pads.quad([px + S * 0.43 - 0.035, yy, pz + S * 0.44], [px + S * 0.43 + 0.035, yy, pz + S * 0.44], [px + S * 0.43 + 0.035, yy, pz - S * 0.44], [px + S * 0.43 - 0.035, yy, pz - S * 0.44], c2, [0, 1, 0]);
    });
    this.r.addStatic(pads, 'decal');
  };

  /* ------------------------------------------------------------ 厂房结构 */
  Workshop.prototype._buildWalls = function () {
    var g = new Geo(), gl = new Geo(), mt = new Geo();
    var W = this.W, H = this.H, hgt = 7.4;
    var wall = util.hex('#b9c1c8'), wallLow = util.hex('#9aa2a9'), trim = util.hex('#4f5963');
    var band = util.hex('#2f6fa8'), tray = util.hex('#6c757e');
    function wallRun(x0, z0, x1, z1) {
      var len = Math.hypot(x1 - x0, z1 - z0);
      var cx = (x0 + x1) / 2, cz = (z0 + z1) / 2;
      var horiz = Math.abs(z1 - z0) < 1e-6;
      var sw = horiz ? len : 0.3, sd = horiz ? 0.3 : len;      // 墙体尺寸
      var iw = horiz ? len : 0.36, id = horiz ? 0.36 : len;     // 面层尺寸
      g.box(cx, hgt / 2, cz, sw, hgt, sd, wall);
      g.box(cx, 0.55, cz, iw, 1.1, id, wallLow);                // 墙裙
      g.box(cx, hgt - 0.3, cz, horiz ? len : 0.38, 0.6, horiz ? 0.38 : len, trim);
      g.box(cx, 0.05, cz, horiz ? len : 0.44, 0.1, horiz ? 0.44 : len, util.hex('#767f87'));
      // 腰线（工段蓝）+ 踢脚
      g.box(cx, 1.35, cz, horiz ? len : 0.34, 0.1, horiz ? 0.34 : len, band);
      g.box(cx, 1.22, cz, horiz ? len : 0.32, 0.03, horiz ? 0.32 : len, util.shade(band, 0.7));
      // 壁柱
      var n = Math.max(1, Math.round(len / 8));
      for (var i = 0; i <= n; i++) {
        var t = i / n;
        g.box(x0 + (x1 - x0) * t, hgt / 2, z0 + (z1 - z0) * t, horiz ? 0.46 : 0.52, hgt, horiz ? 0.52 : 0.46, trim);
      }
      // 高侧窗 + 竖梃
      var nn = Math.max(1, Math.round(len / 6));
      for (var k = 0; k < nn; k++) {
        var tt = (k + 0.5) / nn;
        var wx = x0 + (x1 - x0) * tt, wz = z0 + (z1 - z0) * tt;
        var wl = len / nn * 0.62;
        gl.box(wx, 5.35, wz, horiz ? wl : 0.12, 1.6, horiz ? 0.12 : wl, util.hex('#3d5568'));
        g.box(wx, 5.35, wz, horiz ? wl + 0.12 : 0.2, 0.08, horiz ? 0.2 : wl + 0.12, trim);
        g.box(wx, 4.55, wz, horiz ? wl + 0.12 : 0.2, 0.16, horiz ? 0.2 : wl + 0.12, trim);
        for (var mm = -1; mm <= 1; mm++) {
          g.box(wx + (horiz ? mm * wl / 3 : 0), 5.35, wz + (horiz ? 0 : mm * wl / 3),
            horiz ? 0.06 : 0.18, 1.6, horiz ? 0.18 : 0.06, trim);
        }
      }
      // 沿墙电缆桥架
      mt.box(cx, 4.12, cz, horiz ? len : 0.24, 0.1, horiz ? 0.24 : len, tray);
      for (var b2 = 0; b2 < len; b2 += 2.4) {
        var bx = x0 + (x1 - x0) * (b2 / len), bz = z0 + (z1 - z0) * (b2 / len);
        mt.box(bx, 4.05, bz, horiz ? 0.06 : 0.3, 0.16, horiz ? 0.3 : 0.06, trim);
      }
    }
    wallRun(-0.3, -0.3, W + 0.3, -0.3);
    wallRun(-0.3, H + 0.3, W + 0.3, H + 0.3);
    wallRun(-0.3, -0.3, -0.3, H + 0.3);
    wallRun(W + 0.3, -0.3, W + 0.3, H + 0.3);
    this.r.addStatic(g, 'paint');
    this.r.addStatic(gl, 'glass');
    this.r.addStatic(mt, 'metal');
  };

  Workshop.prototype._buildStructure = function () {
    var p = models.truss(this.W, this.H, 8.8, 13.0);
    for (var k in p.all()) this.r.addStatic(p.all()[k], k);
    // 顶部灯带
    var lamps = new Geo(), glow = new Geo();
    var zs = [8, 24, 40, 56, 72];
    zs.forEach(function (z) {
      for (var x = 9; x < 100; x += 13) {
        lamps.box(x, 6.55, z, 4.6, 0.12, 0.28, util.hex('#39434e'));
        lamps.box(x, 6.67, z, 0.06, 0.26, 0.06, util.hex('#59636d'));
        glow.box(x, 6.47, z, 4.4, 0.05, 0.22, util.hex('#eaf4ff'));
      }
    });
    this.r.addStatic(lamps, 'paint');
    this.r.addStatic(glow, 'emit');
  };

  /* ------------------------------------------------------------ 工位装配 */
  Workshop.prototype._machineCenter = function (spec) {
    var S = this.cell;
    var xs = spec.cells.map(function (p) { return p[0]; }), ys = spec.cells.map(function (p) { return p[1]; });
    return [(Math.min.apply(null, xs) + Math.max.apply(null, xs) + 1) * S / 2,
      (Math.min.apply(null, ys) + Math.max.apply(null, ys) + 1) * S / 2];
  };

  /** 把几何按包围盒中心归一化，返回 {geo, pivot}；用于旋转/往复零件的正确轴心 */
  function centerGeo(src) {
    if (!src || src.isEmpty()) return null;
    var mn = [1e9, 1e9, 1e9], mx = [-1e9, -1e9, -1e9];
    for (var i = 0; i < src.pos.length; i += 3) {
      for (var k = 0; k < 3; k++) {
        var v = src.pos[i + k];
        if (v < mn[k]) mn[k] = v;
        if (v > mx[k]) mx[k] = v;
      }
    }
    var pivot = [(mn[0] + mx[0]) / 2, (mn[1] + mx[1]) / 2, (mn[2] + mx[2]) / 2];
    var geo = new Geo();
    geo.translate(-pivot[0], -pivot[1], -pivot[2]);
    geo.merge(src);
    return { geo: geo, pivot: pivot };
  }

  /** 故障悬浮标识：两片垂直薄板交叉，任意角度都能看到，只在故障时显示 */
  function makeFaultMarker(size, y) {
    var g = new Geo();
    var h = size / 2, col = util.hex('#ff3b30'), dark = util.hex('#7a120d');
    g.quad([-h, y + h, 0], [h, y + h, 0], [h, y - h, 0], [-h, y - h, 0], col, [0, 0, 1]);
    g.quad([-h, y + h, 0], [h, y + h, 0], [h, y - h, 0], [-h, y - h, 0], col, [0, 0, -1]);
    g.quad([0, y + h, -h], [0, y + h, h], [0, y - h, h], [0, y - h, -h], col, [1, 0, 0]);
    g.quad([0, y + h, -h], [0, y + h, h], [0, y - h, h], [0, y - h, -h], col, [-1, 0, 0]);
    g.cylinder(0, y - h - 0.15, 0, 0.02, 0.3, 6, dark, 'y');
    return g;
  }
  /** 故障地面红环：俯视时非常醒目，配合悬浮标识别「哪台设备停了」 */
  function makeFaultRing(r0, r1) {
    var g = new Geo();
    for (var i = 0; i < 48; i++) {
      var a0 = i / 48 * Math.PI * 2, a1 = (i + 1) / 48 * Math.PI * 2;
      g.quad([Math.cos(a0) * r0, 0, Math.sin(a0) * r0], [Math.cos(a1) * r0, 0, Math.sin(a1) * r0],
        [Math.cos(a1) * r1, 0, Math.sin(a1) * r1], [Math.cos(a0) * r1, 0, Math.sin(a0) * r1],
        util.hex('#ff3b30'), [0, 1, 0]);
    }
    return g;
  }
  Workshop.prototype._buildMachines = function () {
    var self = this, S = this.cell;
    this.layout.machines.forEach(function (spec) {
      var c = self._machineCenter(spec), cx = c[0], cz = c[1];
      var built = models.machine(spec.stage, spec.rot || 0, spec.scale || 1);

      // 机台本体：平移到世界坐标后烘焙进静态批次
      for (var k in built.parts.all()) {
        var geo = new Geo();
        geo.translate(cx, 0, cz);
        geo.merge(built.parts.all()[k]);
        self.r.addStatic(geo, k);
      }

      var node = new Node('machine:' + spec.id);
      self.root.add(node);

      // 状态灯塔（染色显示加工状态）
      var lampMesh = null;
      if (built.lamp) {
        var lg = new Geo(); lg.translate(cx, 0, cz); lg.merge(built.lamp);
        lampMesh = self.r.createMesh(lg, 'emit');
        if (lampMesh) { lampMesh.emitScale = 1; node.add(new Node('lamp', lampMesh)); }
      }
      // HMI 屏幕
      var screenMesh = null;
      if (built.screen) {
        var sg = new Geo(); sg.translate(cx, 0, cz); sg.merge(built.screen);
        screenMesh = self.r.createMesh(sg, 'emit');
        if (screenMesh) node.add(new Node('screen', screenMesh));
      }
      // 旋转主轴 / 齿轮
      var spinners = [];
      (built.spinners || []).forEach(function (sp, idx) {
        var cg = centerGeo(sp.geo);
        if (!cg) return;
        var mesh = self.r.createMesh(cg.geo, sp.mat);
        if (!mesh) return;
        var n = new Node('spin' + idx, mesh);
        n.pos = [cx + cg.pivot[0], cg.pivot[1], cz + cg.pivot[2]];
        node.add(n);
        spinners.push({ node: n, axis: sp.axis, speed: sp.speed, angle: 0 });
      });
      // 往复件（拉刀滑台 / 测量头）
      var sliders = [];
      (built.sliders || []).forEach(function (sl, idx) {
        var cg = centerGeo(sl.geo);
        if (!cg) return;
        var mesh = self.r.createMesh(cg.geo, sl.mat);
        if (!mesh) return;
        var n = new Node('slide' + idx, mesh);
        n.pos = [cx + cg.pivot[0], cg.pivot[1], cz + cg.pivot[2]];
        node.add(n);
        sliders.push({ node: n, axis: sl.axis, travel: sl.travel, speed: sl.speed, base: n.pos.slice(), phase: Math.random() * 6.28 });
      });

      // 输入 / 输出缓存架
      self._addBufferRack(self.layout.services[spec.inBuf], cx, cz, 'in');
      self._addBufferRack(self.layout.services[spec.outBuf], cx, cz, 'out');

      var faultMesh = self.r.createMesh(makeFaultMarker(1.15, 0), 'emit');
      var faultNode = new Node('fault', faultMesh);
      faultNode.pos = [cx, 4.3, cz];
      faultNode.visible = false;
      node.add(faultNode);
      var ringMesh = self.r.createMesh(makeFaultRing(3.0, 3.35), 'emit');
      var ringNode = new Node('faultring', ringMesh);
      ringNode.pos = [cx, 0.16, cz];
      ringNode.visible = false;
      node.add(ringNode);

      self.machines.push({
        spec: spec, node: node, lamp: lampMesh, screen: screenMesh, fault: faultNode, faultRing: ringNode,
        spinners: spinners, sliders: sliders,
        cx: cx, cz: cz, inBuf: spec.inBuf, outBuf: spec.outBuf,
        state: 0, progress: 0, blink: 0
      });
      self.labels.push({
        kind: 'machine', text: spec.label, sub: spec.id, id: spec.id,
        pos: [cx, 3.55, cz], stage: spec.stage
      });
    });
    // 工段吊牌位置（取该工段第一台机器上方）
    var stages = this.meta.stages || [];
    for (var s = 0; s < stages.length; s++) {
      var first = this.layout.machines.filter(function (m) { return m.stage === s; })[0];
      if (!first) continue;
      var c2 = this._machineCenter(first);
      this.labels.push({
        kind: 'stage', text: stages[s].label, sub: stages[s].machine + ' ×' + stages[s].count,
        pos: [c2[0], 5.4, c2[1] - 3.2], stage: s, color: stages[s].color
      });
    }
  };

  Workshop.prototype._addBufferRack = function (svc, cx, cz, kind) {
    if (!svc) return;
    var S = this.cell;
    var wx = svc[0] * S + S / 2, wz = svc[1] * S + S / 2;
    var dx = Math.sign(wx - cx) || 1;
    var col = kind === 'in' ? util.hex('#2fa889') : util.hex('#d99327');
    // 地面色块：明确标出上料/下料位置
    var pad = new Geo();
    pad.box(wx, 0.035, wz, S * 0.9, 0.05, S * 0.9, col);
    this.r.addStatic(pad, 'paint');
    var rack = models.bufferRack(kind, col);
    var px = wx + dx * 1.1;
    for (var k in rack.all()) {
      var geo = new Geo(); geo.scale(0.85); geo.translate(px, 0, wz); geo.merge(rack.all()[k]);
      this.r.addStatic(geo, k);
    }
    this.bins.push({ id: (kind === 'in' ? this._bufIdFor(svc) : this._bufIdFor(svc)), x: px, z: wz, y: 0.8, level: 0 });
  };
  Workshop.prototype._bufIdFor = function (svc) {
    for (var name in this.layout.services) {
      if (this.layout.services[name] === svc) return name;
    }
    return null;
  };

  /* ------------------------------------------------------------ 充电桩 */

  // 仓库货架：直接按矩形拼长方体，避免模型旋转问题
  Workshop.prototype._buildRacks = function () {
    var specs = this.layout.rackSpecs || [];
    if (!specs.length) return;
    var S = this.cell, self = this;
    specs.forEach(function (sp) {
      var x0 = sp.x0 * S, x1 = (sp.x1 + 1) * S;
      var z0 = sp.y0 * S, z1 = (sp.y1 + 1) * S;
      var cx = (x0 + x1) / 2, cz = (z0 + z1) / 2;
      var w = x1 - x0, d = z1 - z0;
      var g = new Geo();
      var post = [0.45, 0.5, 0.58], shelf = [0.55, 0.62, 0.7], box = [0.42, 0.55, 0.7];
      [[x0 + 0.12, z0 + 0.12], [x1 - 0.12, z0 + 0.12],
       [x0 + 0.12, z1 - 0.12], [x1 - 0.12, z1 - 0.12]].forEach(function (p) {
        g.box(p[0], 1.4, p[1], 0.16, 2.8, 0.16, post);
      });
      for (var l = 0; l < 3; l++) {
        var y = 0.45 + l * 0.95;
        g.box(cx, y, cz, Math.max(0.3, w - 0.25), 0.08, Math.max(0.3, d - 0.25), shelf);
        var n = Math.max(2, Math.floor(Math.max(w, d) / 2.2));
        for (var b = 0; b < n; b++) {
          var t = (b + 0.5) / n;
          if (w > d) g.box(x0 + t * w, y + 0.3, cz, 0.9, 0.5, Math.max(0.3, d - 0.5), box);
          else g.box(cx, y + 0.3, z0 + t * d, Math.max(0.3, w - 0.5), 0.5, 0.9, box);
        }
      }
      self.r.addStatic(g, 'paint');
    });
  };

  Workshop.prototype._buildChargers = function () {
    var S = this.cell, self = this;
    this.layout.chargers.forEach(function (c) {
      var wx = c.pos[0] * S + S / 2, wz = c.pos[1] * S + S / 2;
      var built = models.charger();
      for (var k in built.parts.all()) {
        var geo = new Geo(); geo.translate(wx, 0, wz); geo.merge(built.parts.all()[k]);
        self.r.addStatic(geo, k);
      }
      var scr = new Geo(); scr.translate(wx, 0, wz); scr.merge(built.screen);
      var mesh = self.r.createMesh(scr, 'emit');
      var node = new Node('charger:' + c.id);
      if (mesh) node.add(new Node('scr', mesh));
      self.root.add(node);
      var bay = new Geo();
      for (var i = 0; i < 5; i++) bay.box(wx - 0.6 + i * 0.3, 0.014, wz + 1.0, 0.12, 0.008, 0.5, C.hazard);
      bay.box(wx, 0.012, wz + 1.0, 1.7, 0.006, 0.06, C.hazard);
      self.r.addStatic(bay, 'decal');
      self.chargers.push({ id: c.id, node: node, screen: mesh, wx: wx, wz: wz });
      self.pickables.push({
        kind: 'charger', id: '充电桩 ' + (c.id + 1), min: [wx - 1.2, 0, wz - 1.2], max: [wx + 1.2, 1.7, wz + 1.2],
        center: [wx, 0.8, wz], labelY: 1.8
      });
    });
  };

  /* ------------------------------------------------------ 原料 / 成品区 */
  Workshop.prototype._findFreeBlocks = function (cx, cz, count, radius) {
    var found = [], S = this.cell, self = this;
    var obstacles = new Set();
    this.layout.machines.forEach(function (m) { m.cells.forEach(function (p) { obstacles.add(p[0] + ',' + p[1]); }); });
    for (var r = 1; r <= radius && found.length < count; r++) {
      for (var dy = -r; dy <= r; dy++) {
        for (var dx = -r; dx <= r; dx++) {
          if (Math.max(Math.abs(dx), Math.abs(dy)) !== r) continue;
          var gx = Math.round(cx / S) + dx, gy = Math.round(cz / S) + dy;
          if (gx < 0 || gy < 0 || gx > this.cols - 2 || gy > this.rows - 2) continue;
          var ok = true;
          for (var ax = 0; ax < 2; ax++) for (var ay = 0; ay < 2; ay++) {
            if (self.walkable(gx + ax, gy + ay) || obstacles.has((gx + ax) + ',' + (gy + ay))) ok = false;
          }
          if (!ok) continue;
          if (found.some(function (f) { return Math.abs(f[0] - gx) < 4 && Math.abs(f[1] - gy) < 4; })) continue;
          found.push([gx, gy]);
          if (found.length >= count) break;
        }
      }
    }
    return found;
  };

  Workshop.prototype._buildWarehouse = function () {
    var S = this.cell, self = this;
    var areas = [
      { svc: this.layout.services['raw'], label: '原料暂存区', accent: util.hex('#3f7fbf') },
      { svc: this.layout.services['finished'], label: '成品发运区', accent: util.hex('#2fa889') }
    ];
    areas.forEach(function (a) {
      if (!a.svc) return;
      var cx = a.svc[0] * S + S / 2, cz = a.svc[1] * S + S / 2;
      var blocks = self._findFreeBlocks(cx, cz, 2, 6);
      blocks.forEach(function (b, i) {
        var bx = b[0] * S + S, bz = b[1] * S + S;
        var rk = models.rack(3.4, 3.0, 2.6, 3, a.accent);
        for (var k in rk.all()) {
          var geo = new Geo(); geo.translate(bx, 0, bz); geo.merge(rk.all()[k]);
          self.r.addStatic(geo, k);
        }
        var bins = new Geo();
        var rnd = util.rng(100 + i * 7 + a.svc[0]);
        for (var lv = 0; lv < 3; lv++) {
          for (var bi = 0; bi < 3; bi++) {
            if (rnd() < 0.2) continue;
            var ox = -1.05 + bi * 1.05, oy = 0.42 + lv * 1.2;
            bins.box(bx + ox, oy + 0.11, bz, 0.86, 0.22, 0.66, util.hex('#3c4653'), { top: util.hex('#2b333d') });
            bins.gear(bx + ox, oy + 0.28, bz, 0.14, 0.11, 16, 0.07, C.gearBrass, 'y', C.steelDark);
          }
        }
        self.r.addStatic(bins, 'metal');
        self.pickables.push({
          kind: 'rack', id: a.label, min: [bx - 1.9, 0, bz - 1.5], max: [bx + 1.9, 3.2, bz + 1.5],
          center: [bx, 1.5, bz], labelY: 3.3
        });
      });
    });
  };

  /* ------------------------------------------------------------ 维修位 */
  Workshop.prototype._buildRepairBay = function () {
    var S = this.cell, self = this;
    (this.layout.repairs || []).forEach(function (r, i) {
      var wx = r.pos[0] * S + S / 2, wz = r.pos[1] * S + S / 2;
      var g = new Geo(), m = new Geo();
      g.box(wx, 0.01, wz, S * 0.8, 0.006, S * 0.08, util.hex('#8b5cf6'));
      g.box(wx, 0.01, wz, S * 0.08, 0.006, S * 0.8, util.hex('#8b5cf6'));
      var mx = r.pos[0] === 0 ? wx + 1.35 : wx - 1.35;
      m.chamferBox(mx, 0.36, wz + 1.1, 0.62, 0.72, 0.46, 0.04, util.hex('#b0382f'));
      for (var k = 0; k < 3; k++) m.box(mx, 0.2 + k * 0.2, wz + 1.34, 0.52, 0.03, 0.02, util.hex('#dde5ec'));
      m.cylinder(mx, 0.1, wz + 1.1, 0.05, 0.06, 8, C.rubber, 'y');
      self.r.addStatic(g, 'decal');
      self.r.addStatic(m, 'paint');
      self.pickables.push({
        kind: 'repair', id: '维修位 ' + (i + 1), min: [wx - S / 2, 0, wz - S / 2], max: [wx + S / 2, 1.2, wz + S / 2],
        center: [wx, 0.5, wz], labelY: 1.4
      });
    });
  };

  /* ---------------------------------------------------- 车间零散物件（油桶/周转箱…） */
  Workshop.prototype._buildProps = function () {
    var S = this.cell, self = this;
    var blocked = new Set();
    function ring(cx, cy, r) {
      for (var dx = -r; dx <= r; dx++) for (var dy = -r; dy <= r; dy++) blocked.add((cx + dx) + ',' + (cy + dy));
    }
    // 设备本体（地脚已覆盖）
    this.layout.machines.forEach(function (m) { m.cells.forEach(function (p) { blocked.add(p[0] + ',' + p[1]); }); });
    // 服务点（AMR 停车 + 缓存架）与充电、停车、维修位周边
    for (var name in this.layout.services) ring(this.layout.services[name][0], this.layout.services[name][1], 1);
    this.layout.chargers.forEach(function (c) { ring(c.pos[0], c.pos[1], 2); });
    this.layout.parking.forEach(function (p) { ring(p[0], p[1], 1); });
    (this.layout.repairs || []).forEach(function (r) { ring(r.pos[0], r.pos[1], 1); });
    var rnd = util.rng(77003);
    var g = new Geo(), m = new Geo();
    var placed = 0;
    for (var y = 1; y < this.rows - 1; y++) {
      for (var x = 1; x < this.cols - 1; x++) {
        if (this.walkable(x, y) || blocked.has(x + ',' + y)) continue;
        if (rnd() > 0.34) continue;
        var wx = x * S + S / 2 + (rnd() - 0.5) * 0.45;
        var wz = y * S + S / 2 + (rnd() - 0.5) * 0.45;
        var kind = Math.floor(rnd() * 4);
        placed++;
        if (kind === 0) {
          // 油桶：两只，带箍
          var cols = [util.hex('#2f5f8f'), util.hex('#8a3b2f'), util.hex('#6b6f74')];
          var c = cols[Math.floor(rnd() * 3)];
          for (var b = 0; b < 2; b++) {
            var bx = wx + (b ? 0.55 : 0), bz = wz + (b ? 0.2 : 0);
            m.cylinder(bx, 0.45, bz, 0.28, 0.9, 14, c, 'y');
            m.torus(bx, 0.72, bz, 0.285, 0.025, 14, 5, util.shade(c, 0.7), 'y');
            m.torus(bx, 0.22, bz, 0.285, 0.025, 14, 5, util.shade(c, 0.7), 'y');
            m.disc(bx, 0.9, bz, 0.28, 14, util.shade(c, 1.15), 'y', 1);
          }
          g.box(wx + 0.28, 0.02, wz + 0.1, 1.5, 0.03, 0.9, util.hex('#3a4149'));
        } else if (kind === 1) {
          // 周转箱堆垛
          for (var k = 0; k < 3; k++) {
            g.box(wx, 0.18 + k * 0.34, wz, 0.9 - k * 0.05, 0.3, 0.7 - k * 0.03,
              k % 2 ? util.hex('#3c4653') : util.hex('#4a5560'), { top: util.hex('#2b333d') });
            m.box(wx, 0.33 + k * 0.34, wz, 0.94 - k * 0.05, 0.03, 0.74 - k * 0.03, util.hex('#8892a0'));
          }
          g.box(wx, 0.03, wz, 1.1, 0.06, 0.9, util.hex('#5a6168'));
        } else if (kind === 2) {
          // 工具车
          g.chamferBox(wx, 0.42, wz, 0.72, 0.8, 0.52, 0.04, util.hex('#b3412f'));
          for (var d = 0; d < 3; d++) g.box(wx, 0.2 + d * 0.24, wz + 0.27, 0.62, 0.03, 0.02, util.hex('#dde5ec'));
          for (var w2 = 0; w2 < 4; w2++) {
            m.cylinder(wx - 0.28 + (w2 % 2) * 0.56, 0.07, wz - 0.18 + Math.floor(w2 / 2) * 0.36, 0.06, 0.05, 8, C.rubber, 'y');
          }
          m.box(wx, 0.86, wz, 0.7, 0.04, 0.5, util.hex('#9aa3ab'));
        } else {
          // 托盘 + 一台小推车
          g.box(wx, 0.07, wz, 1.1, 0.14, 0.85, util.hex('#a87c4f'), { top: util.hex('#b98a5a') });
          g.box(wx, 0.2, wz, 0.9, 0.12, 0.7, util.hex('#3c4653'), { top: util.hex('#2b333d') });
          m.cylinder(wx + 0.7, 0.35, wz, 0.12, 0.7, 12, util.hex('#cf3b3b'), 'y');
          m.box(wx + 0.7, 0.72, wz, 0.06, 0.06, 0.06, C.steelDark);
        }
      }
    }
    this.r.addStatic(g, 'paint');
    this.r.addStatic(m, 'metal');
    this.propCount = placed;
  };

  /* ------------------------------------------------------------ AMR 车队 */  Workshop.prototype._makePartsMesh = function (parts) {
    var best = 'paint', bestN = -1;
    for (var k in parts.all()) {
      var n = parts.all()[k].vertexCount();
      if (n > bestN) { bestN = n; best = k; }
    }
    var g = new Geo();
    for (var k2 in parts.all()) g.merge(parts.all()[k2]);
    return this.r.createMesh(g, best);
  };

  Workshop.prototype._buildFleet = function () {
    var self = this;
    var built = models.amr();
    var n = (this.data.frames[0].a || []).length || this.meta.numAmrs || 8;
    for (var i = 0; i < n; i++) {
      var node = new Node('amr' + i);
      var bodyNode = new Node('body', this._makePartsMesh(built.parts));
      node.add(bodyNode);
      var wheels = [];
      built.wheels.forEach(function (w) {
        var m = self.r.createMesh(w.geo, 'rubber');
        var wn = new Node('wheel', m);
        wn.pos = [w.x, w.y, w.z];
        bodyNode.add(wn);
        wheels.push({ node: wn });
      });
      var liftNode = new Node('lift', this.r.createMesh(built.lift, 'paint'));
      liftNode.pos = [0, 0.42, 0];
      bodyNode.add(liftNode);
      var lidarNode = new Node('lidar', this.r.createMesh(built.lidar, 'metal'));
      lidarNode.pos = [0, 0.49, 0.34];
      bodyNode.add(lidarNode);
      var stripMesh = this.r.createMesh(built.strip, 'emit');
      var stripNode = new Node('strip', stripMesh);
      bodyNode.add(stripNode);
      var faultMesh = this.r.createMesh(makeFaultMarker(0.5, 0), 'emit');
      var faultNode = new Node('amrfault', faultMesh);
      faultNode.pos = [0, 1.75, 0];
      faultNode.visible = false;
      node.add(faultNode);
      var cargoNode = new Node('cargo', this._makePartsMesh(built.cargo));
      cargoNode.pos = [0, 0.46, 0];
      cargoNode.visible = false;
      bodyNode.add(cargoNode);
      this.root.add(node);
      this.amrs.push({
        id: i, node: node, body: bodyNode, wheels: wheels, lift: liftNode, fault: faultNode,
        lidar: lidarNode, strip: stripMesh, cargo: cargoNode,
        heading: 0, battery: 100, status: 'idle'
      });
      this.pickables.push({
        kind: 'amr', id: 'AMR-' + (i + 1 < 10 ? '0' : '') + (i + 1),
        min: [-1.0, 0, -0.7], max: [1.0, 1.1, 0.7], center: [0, 0.4, 0], labelY: 1.2, dynamic: node
      });
    }
  };

  /* -------------------------------------------------- 缓存料箱（实例化） */
  Workshop.prototype._buildBinInstances = function () {
    var geo = new Geo();
    var bin = models.bin();
    for (var k in bin.all()) geo.merge(bin.all()[k]);
    this.binInst = this.r.createInstanced(geo, 'paint', 400);
    if (this.binInst) this.instanced.push(this.binInst);
    this.binSlots = [];
    // 每个缓存位最多堆 3 层料箱
    for (var i = 0; i < this.bins.length; i++) {
      for (var lv = 0; lv < 3; lv++) this.binSlots.push({ bin: i, level: lv, shown: false });
    }
  };

  /* ------------------------------------------------------ 选中车路线预览 */
  Workshop.prototype._buildRoutePreview = function () {
    var g = new Geo();
    g.quad([-0.42, 0, 0.16], [0.42, 0, 0.16], [0.2, 0, 0], [-0.42, 0, 0], util.hex('#5ee7ff'), [0, 1, 0]);
    g.quad([-0.42, 0, -0.16], [0.42, 0, -0.16], [0.2, 0, 0], [-0.42, 0, 0], util.hex('#5ee7ff'), [0, 1, 0]);
    this.routeInst = this.r.createInstanced(g, 'emit', 64);
    if (this.routeInst) { this.routeInst.visible = true; this.instanced.push(this.routeInst); }
  };

  /* ---------------------------------------------------------- 选中标记 */
  Workshop.prototype._buildSelectionRing = function () {
    var g = new Geo();
    for (var i = 0; i < 40; i++) {
      var a0 = i / 40 * Math.PI * 2, a1 = (i + 0.7) / 40 * Math.PI * 2;
      var r0 = 1.55, r1 = 1.75;
      g.quad([Math.cos(a0) * r0, 0, Math.sin(a0) * r0], [Math.cos(a1) * r0, 0, Math.sin(a1) * r0],
        [Math.cos(a1) * r1, 0, Math.sin(a1) * r1], [Math.cos(a0) * r1, 0, Math.sin(a0) * r1],
        util.hex('#5ee7ff'), [0, 1, 0]);
    }
    var mesh = this.r.createMesh(g, 'emit');
    this.selNode = new Node('selection', mesh);
    this.selNode.visible = false;
    this.root.add(this.selNode);
  };

  /* ---------------------------------------------------------- 每帧刷新 */
  Workshop.prototype.update = function (state, dt, elapsed) {
    var self = this, S = this.cell;
    // 机器状态灯 + 主轴 + 缓存
    for (var i = 0; i < this.machines.length; i++) {
      var m = this.machines[i];
      var st = state.machineState(m.spec.id) || { state: 'idle', progress: 0, inLevel: 0, outLevel: 0 };
      var col, amt = 1;
      switch (st.state) {
        case 'processing': col = [0.22, 0.95, 0.45]; break;
        case 'blocked': col = [1.0, 0.72, 0.12]; break;
        case 'fault': col = [1.0, 0.2, 0.18]; amt = 0.55 + 0.45 * Math.sin(elapsed * 9); break;
        case 'starved': col = [0.42, 0.62, 0.85]; break;
        default: col = [0.62, 0.7, 0.78];
      }
      if (m.lamp) {
        m.lamp.tint = 1;
        m.lamp.tintColor = col;
        m.lamp.emitScale = 0.75 + 0.85 * (st.state === 'processing' ? 1 : 0.55);
      }
      if (m.screen) {
        m.screen.tint = 1;
        m.screen.tintColor = st.state === 'processing' ? [0.35, 0.95, 1.0] : [0.28, 0.42, 0.55];
      }
      if (m.fault) {
        var isFault = st.state === 'fault';
        m.fault.visible = isFault;
        if (m.faultRing) m.faultRing.visible = isFault;
        if (isFault) {
          var pulse = 0.55 + 0.85 * Math.abs(Math.sin(elapsed * 2.6));
          m.fault.mesh.emitScale = pulse;
          m.fault.rot[1] = elapsed * 1.4;
          if (m.faultRing) m.faultRing.mesh.emitScale = 0.45 + 0.55 * pulse;
        }
      }
      var running = st.state === 'processing';
      for (var s = 0; s < m.spinners.length; s++) {
        var sp = m.spinners[s];
        if (running) sp.angle += dt * sp.speed;
        if (sp.axis === 'x') sp.node.rot[0] = sp.angle;
        else if (sp.axis === 'y') sp.node.rot[1] = sp.angle;
        else sp.node.rot[2] = sp.angle;
        sp.node.visible = true;
      }
      for (var s2 = 0; s2 < m.sliders.length; s2++) {
        var sl = m.sliders[s2];
        var phase = elapsed * sl.speed * (running ? 2.2 : 0.25);
        var off = Math.sin(phase) * sl.travel;
        if (sl.axis === 'x') sl.node.pos[0] = sl.base[0] + off;
        else if (sl.axis === 'z') sl.node.pos[2] = sl.base[2] + off;
        else sl.node.pos[1] = sl.base[1] + off * 0.3;
      }
      m.state = st.state; m.progress = st.progress;
    }

    // 缓存料箱实例
    if (this.binInst) {
      var idx = 0;
      for (var b = 0; b < this.bins.length; b++) {
        var bin = this.bins[b];
        var lvl = state.bufferLevel(bin.id);
        var shown = Math.min(3, Math.max(0, Math.ceil(lvl / 4)));
        for (var lv = 0; lv < 3; lv++) {
          if (lv >= shown) continue;
          var mm = M4.identity(_instM);
          mm[12] = bin.x; mm[13] = bin.y + lv * 0.34; mm[14] = bin.z;
          this.r.setInstance(this.binInst, idx++, mm);
        }
      }
      this.binInst.instanceCount = idx;
      this.binInst.dirty = true;
    }

    // AMR
    for (var a = 0; a < this.amrs.length; a++) {
      var amr = this.amrs[a];
      var st2 = state.amr(a);
      if (!st2) { amr.node.visible = false; continue; }
      amr.node.visible = true;
      amr.node.pos[0] = st2.x; amr.node.pos[1] = 0; amr.node.pos[2] = st2.z;
      // 朝向平滑插值
      var target = st2.heading;
      var diff = ((target - amr.heading + Math.PI * 3) % (Math.PI * 2)) - Math.PI;
      amr.heading += diff * Math.min(1, dt * 9);
      amr.body.rot[1] = amr.heading;
      var speed = st2.speed || 0;
      for (var w = 0; w < amr.wheels.length; w++) {
        amr.wheels[w].node.rot[2] -= speed / 0.115 * dt;
      }
      // 举升动作：取放货时抬起
      var liftTarget = st2.service ? 0.62 : 0.42;
      amr.lift.pos[1] += (liftTarget - amr.lift.pos[1]) * Math.min(1, dt * 6);
      amr.lidar.rot[1] += dt * 11;
      amr.cargo.visible = st2.loaded;
      // 状态灯带
      var c = [0.75, 0.85, 0.95], glow = 1;
      if (st2.status === 'charging') { c = [0.2, 1.0, 0.45]; glow = 0.7 + 0.5 * Math.sin(elapsed * 4); }
      else if (st2.service) { c = [1.0, 0.72, 0.1]; glow = 1.3; }
      else if (st2.failed) { c = [1.0, 0.2, 0.15]; glow = 0.5 + 0.6 * Math.abs(Math.sin(elapsed * 6)); }
      if (amr.fault) {
        amr.fault.visible = !!st2.failed;
        if (amr.fault.visible) {
          amr.fault.mesh.emitScale = 0.7 + 0.9 * Math.abs(Math.sin(elapsed * 3.2));
          amr.fault.rot[1] = elapsed * 1.9;
        }
      }
      else if (speed > 0.05) { c = [0.35, 0.85, 1.0]; glow = 1.15; }
      else if (st2.status === 'idle') { c = [0.55, 0.65, 0.75]; glow = 0.6; }
      amr.strip.tint = 1;
      amr.strip.tintColor = c;
      amr.strip.emitScale = glow;
    }

    // 选中环
    if (this.selNode) {
      if (this.selection) {
        this.selNode.visible = true;
        var pos = this.selectionPos || [0, 0, 0];
        this.selNode.pos = [pos[0], 0.03, pos[2]];
        this.selNode.mesh.emitScale = 1.1;
      } else this.selNode.visible = false;
    }
    // 路线预览
    if (this.routeInst) {
      var count = 0;
      if (this.routeCells && this.routeCells.length) {
        for (var r = 0; r < this.routeCells.length && r < 32; r++) {
          var cell = this.routeCells[r];
          var mm2 = M4.identity(_instM2);
          var ang = Math.atan2(cell[3], cell[2]);
          var cs = Math.cos(ang), sn = Math.sin(ang);
          mm2[0] = cs; mm2[2] = -sn; mm2[8] = sn; mm2[10] = cs;
          mm2[12] = cell[0] * S + S / 2; mm2[13] = 0.06 + r * 0.001; mm2[14] = cell[1] * S + S / 2;
          this.r.setInstance(this.routeInst, count++, mm2);
        }
      }
      this.routeInst.instanceCount = count;
      this.routeInst.dirty = true;
    }
  };

  Workshop.prototype.flatten = function () {
    var out = this.dynamic;
    out.length = 0;
    (function walk(node) {
      if (!node.visible) return;
      if (node.mesh) out.push(node.mesh);
      for (var i = 0; i < node.children.length; i++) walk(node.children[i]);
    })(this.root);
    return out;
  };

  var _instM = M4.create(), _instM2 = M4.create();

  WS.Node = Node;
  WS.Workshop = Workshop;
})(window);
