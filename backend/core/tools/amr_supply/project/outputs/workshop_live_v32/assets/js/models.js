/* =============================================================================
 * 齿轮车间交互式三维仿真 —— 设备与车辆精细模型
 * 所有模型都在"4m x 4m 机器地脚"本地坐标系里建模：
 *   +X = 东（工序出口方向）  +Z = 南（面向主通道的一侧）  +Y = 高度
 * ========================================================================== */
(function (global) {
  'use strict';
  var WS = global.WS || (global.WS = {});
  var Geo = WS.Geo, util = WS.util;

  /* ---------------------------------------------------------------- 调色板 */
  var C = {
    body: util.hex('#d7dce2'),
    bodyTop: util.hex('#e8edf2'),
    bodyDark: util.hex('#4a5560'),
    bodyDeep: util.hex('#2f3944'),
    steel: util.hex('#a9b3bd'),
    steelDark: util.hex('#6d7883'),
    chrome: util.hex('#cfd7df'),
    blue: util.hex('#2b5f90'),
    blueDark: util.hex('#1e4a70'),
    orange: util.hex('#d97b1e'),
    yellow: util.hex('#e8b41c'),
    hazard: util.hex('#f0b32a'),
    rubber: util.hex('#20242a'),
    glass: util.hex('#16242f'),
    glassLit: util.hex('#8fe3ff'),
    concrete: util.hex('#a9aeb3'),
    plinth: util.hex('#8b9095'),
    wood: util.hex('#a87c4f'),
    gearSteel: util.hex('#c3ccd6'),
    gearBrass: util.hex('#c9a24d'),
    white: util.hex('#f4f7fa'),
    green: util.hex('#2fa86a'),
    amber: util.hex('#f0a21e'),
    red: util.hex('#cf3b3b'),
    cyan: util.hex('#37cfee'),
    navy: util.hex('#26313d')
  };

  /** 多材质零件容器：把几何按材质分桶，最后一次性烘焙 */
  function Parts() { this.g = {}; }
  Parts.prototype.get = function (mat) {
    if (!this.g[mat]) this.g[mat] = new Geo();
    return this.g[mat];
  };
  Parts.prototype.all = function () { return this.g; };

  /* ------------------------------------------------------- 工段配色与机台 */
  // 各工段的机器主色（与界面图例一致），让三维场景里一眼区分工序
  var STAGE_TINT = [
    util.hex('#4a9be8'), util.hex('#57c07a'), util.hex('#a97fdd'),
    util.hex('#e0a34a'), util.hex('#43c2c2'), util.hex('#dd6f80')
  ];
  var BASE_BODY = util.hex('#d7dce2');
  var BASE_TOP = util.hex('#e8edf2');
  function applyStageTint(index) {
    var t = STAGE_TINT[index % STAGE_TINT.length];
    C.body = util.mixHex(BASE_BODY, t, 0.30);
    C.bodyTop = util.mixHex(BASE_TOP, t, 0.34);
    C.accent = t;
  }
  function resetTint() { C.body = BASE_BODY; C.bodyTop = BASE_TOP; }

  /** 机台通用装饰：分缝线 + 工段色带 + 底部裙边 + 角柱，让白盒子有工业细节 */
  function machineTrim(parts, cx, cy, cz, w, h, d, accent) {
    var g = parts.get('paint'), m = parts.get('metal');
    var seam = util.hex('#8f979f');
    var band = accent || C.blue;
    var hx = w / 2, hz = d / 2;
    // 底部深色裙边
    g.box(cx, cy - h / 2 + 0.09, cz, w + 0.03, 0.18, d + 0.03, util.hex('#39424b'));
    // 顶部工段色带
    g.box(cx, cy + h / 2 - 0.16, cz, w + 0.02, 0.14, d + 0.02, band);
    // 分缝线（左右与前后各两条）
    [-0.22, 0.12].forEach(function (t) {
      var y = cy + h * t;
      g.box(cx, y, cz + hz + 0.004, w * 0.94, 0.022, 0.012, seam);
      g.box(cx, y, cz - hz - 0.004, w * 0.94, 0.022, 0.012, seam);
      g.box(cx + hx + 0.004, y, cz, 0.012, 0.022, d * 0.94, seam);
      g.box(cx - hx - 0.004, y, cz, 0.012, 0.022, d * 0.94, seam);
    });
    // 四角立柱与散热格栅
    for (var sx = -1; sx <= 1; sx += 2) for (var sz = -1; sz <= 1; sz += 2) {
      m.box(cx + sx * (hx - 0.02), cy, cz + sz * (hz - 0.02), 0.05, h * 0.96, 0.05, util.hex('#aeb6be'));
    }
    for (var i = 0; i < 6; i++) {
      m.box(cx - hx * 0.55 + i * 0.06, cy - h * 0.28, cz + hz + 0.006, 0.028, 0.16, 0.008, util.hex('#6f7881'));
    }
  }

  /** 观察窗：深色玻璃 + 内侧亮面（机器内部照明），避免出现一块死黑板 */
  function windowPane(parts, x, y, z, w, h, glow) {
    parts.get('glass').box(x, y, z, w, h, 0.03, C.glass);
    // 亮面放在玻璃前面一点，才能被看到（本渲染器不做透明混合）
    parts.get('emit').box(x, y, z + 0.026, w * 0.84, h * 0.76, 0.01, glow || util.hex('#3f8fb4'));
    parts.get('paint').box(x, y + h / 2 + 0.03, z + 0.01, w + 0.06, 0.06, 0.05, util.hex('#9aa3ab'));
    parts.get('paint').box(x, y - h / 2 - 0.03, z + 0.01, w + 0.06, 0.06, 0.05, util.hex('#9aa3ab'));
  }

  /* ---------------------------------------------------------------- 通用件 */
  /** 设备铭牌（浅色凸起板 + 色条） */
  function namePlate(g, x, y, z, w, h, accent) {
    g.box(x, y, z, w, h, 0.03, C.white);
    g.box(x - w * 0.34, y, z + 0.02, w * 0.16, h * 0.62, 0.02, accent || C.blue);
    for (var i = 0; i < 3; i++) {
      g.box(x + w * 0.06 + i * w * 0.12, y + h * 0.16, z + 0.02, w * 0.08, h * 0.1, 0.02, C.steelDark);
      g.box(x + w * 0.06 + i * w * 0.12, y - h * 0.14, z + 0.02, w * 0.08, h * 0.09, 0.02, C.steelDark);
    }
  }

  /** 三色报警灯塔：灯罩几何单独返回，便于按状态染色 */
  function stackLight(parts, x, y, z, high) {
    var g = parts.get('paint'), lamp = new Geo();
    var poleH = high || 0.42;
    g.cylinder(x, y + poleH / 2, z, 0.018, poleH, 8, C.steelDark, 'y');
    g.cylinder(x, y + poleH, z, 0.052, 0.03, 12, C.bodyDeep, 'y');
    var baseY = y + poleH + 0.02;
    lamp.cylinder(x, baseY + 0.045, z, 0.045, 0.085, 12, C.white, 'y');
    lamp.cylinder(x, baseY + 0.135, z, 0.045, 0.085, 12, C.white, 'y');
    lamp.cylinder(x, baseY + 0.225, z, 0.045, 0.085, 12, C.white, 'y');
    g.cylinder(x, baseY + 0.29, z, 0.048, 0.025, 12, C.bodyDeep, 'y');
    return lamp;
  }

  /** HMI 控制面板：悬臂 + 屏幕（屏幕单独返回用于发光） */
  function controlPanel(parts, x, y, z, w, rot) {
    var g = parts.get('paint'), m = parts.get('metal'), screen = new Geo();
    rot = rot || 0;
    g.push(); g.translate(x, y, z); g.rotY(rot);
    g.box(0, 0.9, 0, 0.05, 1.8, 0.05, C.steelDark);               // 立柱
    g.box(0.16, 1.78, 0, 0.34, 0.05, 0.05, C.steelDark);          // 悬臂
    g.chamferBox(0.42, 1.72, 0, 0.52, 0.42, 0.16, 0.03, C.bodyDeep);
    screen.box(0.44, 1.74, 0.085, 0.40, 0.28, 0.02, C.cyan);
    // 按钮排
    var btn = [C.green, C.red, C.amber];
    for (var i = 0; i < 3; i++) {
      screen.box(0.28 + i * 0.13, 1.56, 0.1, 0.05, 0.05, 0.03, btn[i]);
    }
    m.cylinder(0.42, 1.72, 0.06, 0.02, 0.1, 8, C.chrome, 'z');
    g.pop();
    return screen;
  }

  /** 输送到本机的电缆槽（沿设备顶部走向主通道） */
  function cableTray(parts, len, y) {
    var g = parts.get('paint');
    g.box(0, y, 0, 0.26, 0.07, len, C.steelDark);
    for (var i = -len / 2; i <= len / 2; i += 0.6) {
      g.box(0, y - 0.05, i, 0.3, 0.04, 0.03, C.steelDark);
    }
  }

  /* ==================================================================== 机台 */
  // 每台机器都带：机架、门/观察窗、状态灯、脚杯、铭牌；不同工序差异在外形与主轴

  /** 0 数控车床：斜床身 + 全封闭防护 + 观察窗里的卡盘 */
  function buildTurning(p) {
    var g = p.get('paint'), m = p.get('metal'), gl = p.get('glass');
    var spin = new Geo(), spin2 = new Geo();
    // 地脚 + 床身
    g.chamferBox(0, 0.16, 0, 3.5, 0.32, 2.9, 0.06, C.bodyDark);
    for (var sx = -1; sx <= 1; sx += 2) for (var sz = -1; sz <= 1; sz += 2) {
      m.cylinder(sx * 1.45, 0.05, sz * 1.15, 0.09, 0.1, 10, C.steelDark, 'y');
    }
    // 主防护罩（斜顶）
    g.chamferBox(0, 1.28, 0, 3.3, 1.9, 2.6, 0.1, C.body, { top: C.bodyTop });
    g.box(0, 2.26, 0, 3.05, 0.08, 2.3, C.steel);
    // 正面推拉门 + 观察窗
    g.box(-0.55, 1.28, 1.32, 1.55, 1.62, 0.06, C.bodyTop);
    windowPane(p, -0.55, 1.45, 1.37, 1.25, 0.85);
    m.cylinder(0.15, 1.28, 1.37, 0.035, 0.5, 8, C.chrome, 'y');       // 门把手
    g.box(0.16, 1.28, 1.38, 0.06, 1.5, 0.05, C.bodyDark);
    for (var i = 0; i < 4; i++) g.box(-0.55, 0.62 + i * 0.03, 1.36, 1.3, 0.012, 0.02, C.bodyDark);
    // 主轴箱 + 卡盘（内部可视）
    m.chamferBox(1.05, 1.3, 0.25, 0.85, 1.1, 1.1, 0.05, C.steel);
    m.cylinder(0.55, 1.3, 0.25, 0.24, 0.36, 16, C.chrome, 'x');
    // 卡盘：随加工旋转
    spin.push(); spin.translate(0.32, 1.3, 0.25); spin.rotZ(Math.PI / 2);
    spin.cylinder(0, 0, 0, 0.26, 0.12, 20, C.steelDark, 'y');
    for (var j = 0; j < 3; j++) {
      var a = j / 3 * Math.PI * 2;
      spin.box(Math.cos(a) * 0.13, 0.07, Math.sin(a) * 0.13, 0.07, 0.1, 0.07, C.steel);
    }
    spin.pop();
    // 工件（齿轮毛坯）——另一路旋转
    spin2.push(); spin2.translate(0.16, 1.3, 0.25); spin2.rotZ(Math.PI / 2);
    spin2.gear(0, 0, 0, 0.13, 0.1, 18, 0.09, C.gearBrass, 'y', C.steelDark);
    spin2.pop();
    // 尾座 + 导轨
    m.box(-1.15, 1.05, 0.25, 0.4, 0.5, 0.55, C.steelDark);
    m.cylinder(-0.98, 1.3, 0.25, 0.09, 0.5, 12, C.chrome, 'x');
    // 排屑机（北侧）
    g.chamferBox(-0.9, 0.42, -1.62, 1.5, 0.75, 0.5, 0.04, C.bodyDark);
    g.box(-0.9, 0.2, -1.62, 1.2, 0.28, 0.34, C.steelDark);
    m.cylinder(0.55, 1.55, -1.45, 0.1, 1.1, 12, C.steelDark, 'x');     // 冷却液管
    m.cylinder(-1.35, 0.75, -1.42, 0.16, 0.5, 12, C.blueDark, 'y');    // 液压站
    // 顶部电缆槽 + 铭牌 + 机台装饰
    cableTray(p, 2.4, 2.42);
    namePlate(g, -1.15, 0.72, 1.36, 0.7, 0.22, C.blue);
    machineTrim(p, 0, 1.28, 0, 3.3, 1.9, 2.6, C.blue);
    var lamp = stackLight(p, 1.35, 2.32, -0.9);
    var screen = controlPanel(p, 1.62, 0.4, 1.05, 0.5, -Math.PI / 2);
    return { spinners: [{ geo: spin, mat: 'steel', axis: 'x', speed: 2.6 }, { geo: spin2, mat: 'metal', axis: 'x', speed: 2.6 }], lamp: lamp, screen: screen };
  }

  /** 1 滚齿机：立柱 + 刀架 + 回转工作台 */
  function buildHobbing(p) {
    var g = p.get('paint'), m = p.get('metal'), gl = p.get('glass');
    var spin = new Geo(), spin2 = new Geo();
    g.chamferBox(0, 0.22, 0, 3.4, 0.44, 2.8, 0.07, C.bodyDark);
    for (var sx = -1; sx <= 1; sx += 2) for (var sz = -1; sz <= 1; sz += 2) {
      m.cylinder(sx * 1.4, 0.06, sz * 1.1, 0.1, 0.12, 10, C.steelDark, 'y');
    }
    // 下床身 + 工作台
    g.chamferBox(-0.15, 0.78, 0.15, 2.6, 0.62, 2.0, 0.05, C.body);
    m.cylinder(-0.15, 1.14, 0.15, 0.42, 0.14, 22, C.steel, 'y');
    m.cylinder(-0.15, 1.22, 0.15, 0.34, 0.06, 22, C.chrome, 'y');
    // 立柱
    g.chamferBox(1.18, 1.72, -0.62, 1.05, 2.5, 1.35, 0.08, C.body, { top: C.bodyTop });
    g.box(1.18, 2.98, -0.62, 1.1, 0.08, 1.4, C.steel);
    // 刀架滑枕 + 滚刀主轴
    m.chamferBox(0.55, 2.05, -0.2, 0.9, 0.62, 0.7, 0.05, C.steelDark);
    m.cylinder(-0.05, 1.78, -0.2, 0.11, 0.7, 14, C.chrome, 'x');
    // 滚刀：高速旋转
    spin.push(); spin.translate(-0.42, 1.78, -0.2); spin.rotZ(Math.PI / 2);
    spin.gear(0, 0, 0, 0.15, 0.12, 14, 0.12, C.gearSteel, 'y', C.steelDark);
    spin.pop();
    // 工件齿轮：慢速旋转
    spin2.push(); spin2.translate(-0.15, 1.3, 0.15);
    spin2.gear(0, 0, 0, 0.29, 0.23, 22, 0.11, C.gearBrass, 'y', C.steelDark);
    spin2.cylinder(0, 0.1, 0, 0.1, 0.1, 12, C.steel, 'y');
    spin2.pop();
    // 防护门（北侧检修门）+ 前方挡板
    gl.box(-0.15, 1.5, 1.16, 1.9, 0.9, 0.03, C.glass);
    p.get('emit').box(-0.15, 1.5, 1.182, 1.7, 0.74, 0.012, util.hex('#4f9ec2'));
    g.box(-0.15, 2.0, 1.16, 2.0, 0.1, 0.06, C.bodyDark);
    g.box(-0.15, 1.0, 1.16, 2.0, 0.1, 0.06, C.bodyDark);
    // 排屑/冷却
    m.cylinder(-1.25, 0.55, -1.3, 0.18, 0.6, 14, C.blueDark, 'y');
    m.cylinder(1.55, 1.9, 0.1, 0.09, 1.6, 12, C.steelDark, 'y');
    g.chamferBox(-1.25, 0.35, -1.5, 1.0, 0.7, 0.42, 0.04, C.bodyDark);
    cableTray(p, 2.2, 3.08);
    namePlate(g, -1.3, 0.8, 1.17, 0.66, 0.2, C.blue);
    machineTrim(p, -0.15, 0.78, 0.15, 2.6, 0.62, 2.0, C.blue);
    var lamp = stackLight(p, 1.18, 3.06, -1.05);
    var screen = controlPanel(p, 1.72, 0.4, 0.95, 0.5, -Math.PI / 2);
    return { spinners: [{ geo: spin, mat: 'metal', axis: 'x', speed: 5.5 }, { geo: spin2, mat: 'metal', axis: 'y', speed: 0.55 }], lamp: lamp, screen: screen };
  }

  /** 2 拉削工位：长行程拉刀 + 立柱 */
  function buildBroaching(p) {
    var g = p.get('paint'), m = p.get('metal');
    var ram = new Geo();
    g.chamferBox(0, 0.24, 0, 3.5, 0.48, 1.9, 0.06, C.bodyDark);
    m.box(0, 0.56, 0, 3.3, 0.22, 0.85, C.steel);               // 床身导轨
    m.box(0, 0.68, 0.42, 3.3, 0.04, 0.08, C.chrome);
    m.box(0, 0.68, -0.42, 3.3, 0.04, 0.08, C.chrome);
    // 立柱 + 液压缸
    g.chamferBox(-1.5, 1.55, 0, 0.75, 2.6, 1.5, 0.07, C.body, { top: C.bodyTop });
    m.cylinder(-1.5, 0.95, 0.2, 0.17, 1.2, 14, C.steel, 'x');
    m.cylinder(-0.2, 1.0, 0, 0.075, 2.4, 12, C.chrome, 'x');     // 活塞杆
    // 拉刀滑台（动作件）
    ram.chamferBox(0, 0.72, 0, 1.0, 0.3, 0.72, 0.03, C.orange);
    ram.box(0, 0.92, 0, 0.9, 0.1, 0.3, C.bodyDark);
    // 拉刀（细长齿条）
    m.box(0.4, 0.72, 0.3, 2.2, 0.06, 0.12, C.gearSteel);
    m.box(0.4, 0.72, -0.3, 2.2, 0.06, 0.12, C.gearSteel);
    for (var i = 0; i < 16; i++) m.box(-0.6 + i * 0.13, 0.77, 0.3, 0.03, 0.05, 0.12, C.steelDark);
    // 护罩
    g.box(0.2, 1.25, 0, 3.0, 0.06, 0.9, C.bodyTop);
    m.cylinder(1.55, 1.2, 0.55, 0.1, 1.2, 12, C.steelDark, 'y');
    // 液压站 + 电控柜
    g.chamferBox(0.55, 0.85, -1.35, 1.5, 1.7, 0.55, 0.05, C.body);
    g.box(0.55, 1.2, -1.08, 1.1, 0.5, 0.02, C.bodyDark);
    for (var k = 0; k < 4; k++) g.box(0.55, 1.9 - k * 0.22, -1.06, 1.0, 0.015, 0.02, C.steelDark);
    m.cylinder(-0.6, 0.45, 0.85, 0.14, 0.35, 12, C.blueDark, 'y');
    cableTray(p, 1.6, 2.9);
    namePlate(g, 0.5, 0.85, 0.96, 0.7, 0.2, C.orange);
    machineTrim(p, -1.5, 1.55, 0, 0.75, 2.6, 1.5, C.orange);
    var lamp = stackLight(p, 1.45, 1.35, -1.05);
    var screen = controlPanel(p, 1.15, 0.4, 1.15, 0.5, -Math.PI / 2);
    return { spinners: [], sliders: [{ geo: ram, mat: 'paint', axis: 'x', travel: 1.0, speed: 0.55 }], lamp: lamp, screen: screen };
  }

  /** 3 去毛刺工位：工作台 + 旋转刷 + 集尘罩 */
  function buildDeburring(p) {
    var g = p.get('paint'), m = p.get('metal');
    var brush = new Geo(), ductLamp = null;
    g.chamferBox(0, 0.42, 0, 2.4, 0.84, 1.7, 0.06, C.body, { top: C.bodyTop });
    // 台面 + 夹具
    m.box(0, 0.86, 0, 2.2, 0.05, 1.5, C.steel);
    m.chamferBox(-0.3, 0.98, 0.1, 0.7, 0.2, 0.7, 0.03, C.steelDark);
    // 旋转刷头
    m.cylinder(-0.3, 1.25, 0.1, 0.05, 0.5, 10, C.chrome, 'y');
    brush.push(); brush.translate(-0.3, 1.42, 0.1);
    brush.cylinder(0, 0, 0, 0.19, 0.11, 18, C.orange, 'y');
    for (var i = 0; i < 12; i++) {
      var a = i / 12 * Math.PI * 2;
      brush.box(Math.cos(a) * 0.19, 0, Math.sin(a) * 0.19, 0.05, 0.09, 0.05, C.yellow);
    }
    brush.pop();
    // 集尘罩 + 风机
    g.chamferBox(-0.3, 1.85, 0.1, 1.2, 0.7, 1.0, 0.08, C.bodyDark);
    gl_glass(p, -0.3, 1.85, 0.62, 0.85, 0.45, 0.03);
    m.cylinder(-0.3, 2.5, 0.1, 0.16, 0.7, 14, C.steel);
    m.cylinder(-0.3, 2.9, 0.1, 0.19, 0.08, 14, C.steelDark);
    // 电控柜 + 抽屉
    g.chamferBox(1.05, 0.95, -0.9, 0.55, 1.9, 0.7, 0.05, C.body);
    for (var k = 0; k < 5; k++) g.box(1.05, 1.6 - k * 0.24, -0.53, 0.42, 0.16, 0.02, C.bodyTop);
    for (var k2 = 0; k2 < 5; k2++) m.box(1.05, 1.6 - k2 * 0.24, -0.51, 0.16, 0.02, 0.02, C.steelDark);
    // 工具车
    m.box(-0.85, 0.62, 0.95, 0.5, 0.05, 0.4, C.steel);
    for (var w = 0; w < 4; w++) m.cylinder(-1.02 + (w % 2) * 0.34, 0.52, 0.8 + Math.floor(w / 2) * 0.3, 0.05, 0.05, 8, C.rubber, 'z');
    cableTray(p, 1.4, 2.55);
    namePlate(g, 0.55, 0.6, 0.87, 0.6, 0.18, C.green);
    machineTrim(p, 1.05, 0.95, -0.9, 0.55, 1.9, 0.7, C.green);
    var lamp = stackLight(p, 1.05, 1.92, -0.9);
    var screen = controlPanel(p, 1.28, 0.4, 0.7, 0.5, -Math.PI / 2);
    return { spinners: [{ geo: brush, mat: 'rubber', axis: 'y', speed: -9.0 }], lamp: lamp, screen: screen };
  }

  /** 4 清洗干燥室：隧道式机柜 + 双开门 + 排风管 */
  function buildWashing(p) {
    var g = p.get('paint'), m = p.get('metal');
    g.chamferBox(0, 0.14, 0, 3.7, 0.28, 3.4, 0.05, C.bodyDark);
    // 主机柜
    g.chamferBox(0, 1.55, -0.2, 3.4, 2.5, 2.9, 0.1, util.hex('#2b5f90'), { top: C.bodyTop });
    g.box(0, 2.86, -0.2, 3.2, 0.1, 2.7, C.steel);
    // 双开门 + 观察窗
    for (var d = 0; d < 2; d++) {
      var x = -0.72 + d * 1.44;
      g.box(x, 1.5, 1.32, 1.34, 2.0, 0.07, util.hex('#3878ae'));
      gl_glass(p, x, 1.62, 1.37, 1.0, 0.85, 0.03);
      p.get('emit').box(x, 1.62, 1.392, 0.9, 0.75, 0.012, util.hex('#4f9ec2'));
      m.cylinder(x + (d === 0 ? 0.55 : -0.55), 1.5, 1.4, 0.03, 0.4, 8, C.chrome, 'y');
    }
    // 顶部排风 + 管路
    m.cylinder(0.9, 3.3, -0.9, 0.28, 0.9, 16, C.steel);
    m.cylinder(0.9, 3.8, -0.9, 0.34, 0.12, 16, C.steelDark);
    m.cylinder(0.9, 4.1, -0.9, 0.3, 0.06, 16, C.steelDark);
    m.cylinder(-1.1, 2.1, 1.2, 0.11, 1.9, 12, C.steelDark, 'y');
    for (var i = 0; i < 3; i++) m.cylinder(-1.1 + i * 0.0, 1.3 + i * 0.55, 1.2, 0.13, 0.06, 12, C.steel, 'y');
    // 控制柜 + 压力表
    g.chamferBox(1.32, 0.95, 1.28, 0.62, 1.9, 0.5, 0.04, C.body);
    m.disc(1.32, 1.5, 1.54, 0.11, 16, C.white, 'z', 1);
    m.disc(1.32, 1.5, 1.545, 0.09, 16, C.bodyDeep, 'z', 1);
    m.box(1.32, 1.5, 1.55, 0.015, 0.07, 0.01, C.red);
    cableTray(p, 2.0, 3.0);
    namePlate(g, -1.2, 2.55, 1.33, 0.85, 0.24, C.blue);
    machineTrim(p, 0, 1.55, -0.2, 3.4, 2.5, 2.9, C.blue);
    var lamp = stackLight(p, 1.55, 2.85, -0.55);
    var screen = controlPanel(p, 1.55, 0.05, 1.15, 0.5, -Math.PI / 2);
    return { spinners: [], lamp: lamp, screen: screen };
  }

  /** 5 检验工位：花岗岩平台 + 龙门测量头 */
  function buildInspection(p) {
    var g = p.get('paint'), m = p.get('metal');
    var head = new Geo();
    // 台架
    for (var sx = -1; sx <= 1; sx += 2) for (var sz = -1; sz <= 1; sz += 2) {
      m.box(sx * 0.85, 0.35, sz * 0.55, 0.12, 0.7, 0.12, C.steelDark);
    }
    m.box(0, 0.16, 0, 2.1, 0.08, 1.4, C.steelDark);
    // 花岗岩台面（细碎颗粒感的浅灰）
    g.chamferBox(0, 0.78, 0, 2.2, 0.14, 1.5, 0.02, util.hex('#cfd3d6'), { top: util.hex('#e2e5e8') });
    // 龙门
    m.box(-0.8, 1.42, -0.55, 0.1, 1.3, 0.1, C.steel);
    m.box(0.8, 1.42, -0.55, 0.1, 1.3, 0.1, C.steel);
    m.box(0, 2.06, -0.55, 1.72, 0.12, 0.14, C.steel);
    // 测量头（沿横梁移动）
    head.chamferBox(0, 1.9, -0.55, 0.28, 0.26, 0.24, 0.03, C.bodyDeep);
    head.cylinder(0, 1.72, -0.55, 0.03, 0.16, 8, C.chrome, 'y');
    head.disc(0, 1.62, -0.55, 0.05, 10, C.cyan, 'y', -1);
    // 工件 + 夹具
    m.cylinder(0, 0.9, 0.15, 0.2, 0.1, 16, C.steel);
    m.gear(0, 0.97, 0.15, 0.18, 0.14, 20, 0.06, C.gearBrass, 'y', C.steelDark);
    // 显示器
    m.box(0.62, 1.35, 0.42, 0.05, 1.0, 0.05, C.steelDark);
    g.chamferBox(0.62, 1.9, 0.42, 0.6, 0.4, 0.06, 0.02, C.bodyDeep);
    var scr = new Geo();
    scr.box(0.62, 1.9, 0.46, 0.52, 0.32, 0.02, C.cyan);
    // 目视检测灯条
    g.box(-0.9, 2.2, 0.1, 0.05, 0.05, 1.0, C.bodyDark);
    // 工件暂存盘
    m.box(-1.0, 0.88, 0.55, 0.5, 0.06, 0.4, C.steelDark);
    cableTray(p, 1.2, 2.2);
    namePlate(g, 0.9, 0.7, 0.86, 0.55, 0.16, C.amber);
    var lamp = stackLight(p, -1.0, 2.12, -0.4);
    return { spinners: [], sliders: [{ geo: head, mat: 'metal', axis: 'x', travel: 0.85, speed: 0.7 }], lamp: lamp, screen: scr };
  }

  /** 玻璃批次的小工具（放在 Parts 之外，避免样板函数太长） */
  function gl_glass(p, x, y, z, w, h, t) {
    p.get('glass').box(x, y, z, w, h, t, C.glass);
  }

  var BUILDERS = [buildTurning, buildHobbing, buildBroaching, buildDeburring, buildWashing, buildInspection];

  // 仓库门：stage 7
  BUILDERS[7] = function (p) {
    var g = p.get('paint'), m = p.get('metal');
    for (var sx = -1; sx <= 1; sx += 2) {
      g.box(sx * 0.42, 1.1, 0, 0.12, 2.2, 0.12, C.steelDark);
    }
    g.box(0, 2.25, 0, 0.96, 0.16, 0.16, C.steelDark);
    g.box(0, 1.05, 0, 0.8, 2.0, 0.04, C.bodyDark);
    return p;
  };

  // 仓库货架（V21 专用）：stage 6
  BUILDERS[6] = function (p) {
    var g = p.get('paint'), m = p.get('metal');
    var W = 12.0, H = 3.2, D = 2.0;
    for (var sx = -1; sx <= 1; sx += 2) for (var sz = -1; sz <= 1; sz += 2) {
      g.box(sx * (W / 2 - 0.1), H / 2, sz * (D / 2 - 0.1), 0.14, H, 0.14, C.steelDark);
    }
    for (var l = 0; l < 4; l++) {
      var y = 0.4 + l * (H - 0.6) / 3;
      m.box(0, y, 0, W - 0.2, 0.08, D - 0.1, C.steel);
      for (var b = 0; b < 6; b++) {
        g.box(-W / 2 + 1 + b * 2, y + 0.28, 0, 1.1, 0.55, D - 0.35, C.bodyDark);
      }
    }
    return p;
  };

  /* =============================================================== 缓存货架 */
  /** 工位输入/输出缓存位：料箱架 + 视向标识 */
  function bufferRack(side, accent) {
    var p = new Parts();
    var g = p.get('paint'), m = p.get('metal');
    g.chamferBox(0, 0.06, 0, 1.5, 0.12, 1.1, 0.03, C.bodyDark);
    // 四根立柱 + 两层隔板
    for (var sx = -1; sx <= 1; sx += 2) for (var sz = -1; sz <= 1; sz += 2) {
      m.box(sx * 0.66, 0.42, sz * 0.45, 0.06, 0.72, 0.06, C.steelDark);
    }
    m.box(0, 0.72, 0, 1.4, 0.05, 1.0, C.steel);
    // 台面只留一条窄色条，避免整块高饱和色板
    m.box(0, 0.755, -0.42, 1.34, 0.012, 0.1, accent);
    m.box(0, 0.755, 0.42, 1.34, 0.012, 0.1, accent);
    g.box(0, 0.756, 0, 1.36, 0.01, 0.08, util.hex('#4a5560'));
    // 侧向导辊（便于 AMR 对位）
    for (var i = 0; i < 4; i++) {
      m.cylinder(-0.5 + i * 0.34, 0.16, 0.52, 0.03, 0.14, 8, C.chrome, 'x');
    }
    return p;
  }

  /** 周转料箱（带齿轮毛坯），缓存区实例化复用 */
  function binGeo() {
    var p = new Parts();
    var g = p.get('paint'), m = p.get('metal');
    g.chamferBox(0, 0.11, 0, 0.86, 0.22, 0.66, 0.03, util.hex('#3c4653'), { top: util.hex('#2b333d') });
    g.box(0, 0.23, 0, 0.78, 0.03, 0.58, util.hex('#4a5560'));
    m.box(0, 0.225, 0.3, 0.82, 0.05, 0.03, C.steel);
    m.box(0, 0.225, -0.3, 0.82, 0.05, 0.03, C.steel);
    // 三个齿轮毛坯
    p.get('metal').gear(0, 0.3, 0, 0.13, 0.1, 16, 0.07, C.gearBrass, 'y', C.steelDark);
    p.get('metal').gear(-0.24, 0.3, 0.16, 0.14, 0.11, 16, 0.07, C.gearSteel, 'y', C.steelDark);
    p.get('metal').gear(0.22, 0.3, -0.16, 0.12, 0.09, 16, 0.07, C.gearBrass, 'y', C.steelDark);
    return p;
  }

  /* ================================================================== AMR */
  /** 潜伏举升式 AMR：车体 + 麦轮 + 举升平台 + 激光雷达 + 状态灯带 */
  function buildAMR() {
    var p = new Parts();
    var g = p.get('paint'), m = p.get('metal'), gl = p.get('glass');
    var wheels = [], lift, cargo = null, lidarCap, strip;

    // 底盘 + 车身（倒角，石墨灰 + 青色装饰，在浅色地坪上显眼）
    g.chamferBox(0, 0.30, 0, 1.78, 0.24, 1.12, 0.06, util.hex('#2f3944'), { top: util.hex('#3d4a57'), bottom: util.hex('#1d242b') });
    g.chamferBox(0, 0.13, 0, 1.7, 0.12, 1.04, 0.05, C.bodyDeep);
    g.box(0, 0.335, 0.575, 1.5, 0.03, 0.02, C.cyan);
    g.box(0, 0.335, -0.575, 1.5, 0.03, 0.02, C.cyan);
    // 前后保险杠
    g.box(0.89, 0.22, 0, 0.1, 0.13, 0.98, C.rubber);
    g.box(-0.89, 0.22, 0, 0.1, 0.13, 0.98, C.rubber);
    // 四个麦轮
    for (var i = 0; i < 4; i++) {
      var sx = i < 2 ? 1 : -1, sz = (i % 2) ? 1 : -1;
      var w = new Geo();
      w.cylinder(0, 0, 0, 0.115, 0.14, 14, C.rubber, 'z', C.steelDark);
      w.cylinder(0, 0, 0, 0.055, 0.15, 10, C.steel, 'z', C.steelDark);
      for (var r = 0; r < 8; r++) {         // 麦轮辊子
        var a = r / 8 * Math.PI * 2;
        w.box(0, Math.cos(a) * 0.1, Math.sin(a) * 0.1, 0.15, 0.035, 0.035, C.steelDark);
      }
      wheels.push({ geo: w, x: sx * 0.6, y: 0.115, z: sz * 0.5 });
    }
    // 举升平台（可升降）
    lift = new Geo();
    lift.chamferBox(0, 0, 0, 1.5, 0.06, 0.94, 0.02, util.hex('#c9d3dc'), { top: util.hex('#e4ebf1') });
    lift.box(0, 0.045, 0, 0.36, 0.03, 0.3, C.steelDark);
    // 举升导柱（静态）
    for (var k = 0; k < 4; k++) {
      m.cylinder(-0.55 + (k % 2) * 1.1, 0.5, -0.3 + Math.floor(k / 2) * 0.6, 0.035, 0.22, 8, C.chrome, 'y');
    }
    // 激光雷达
    m.cylinder(0, 0.46, 0.34, 0.085, 0.09, 14, C.bodyDeep, 'y');
    lidarCap = new Geo();
    lidarCap.cylinder(0, 0.02, 0, 0.082, 0.05, 14, util.hex('#1d242c'), 'y');
    lidarCap.disc(0, 0.046, 0, 0.084, 14, C.cyan, 'y', 1);
    // 安全扫描窗（前后对角）
    gl.box(0.72, 0.2, 0.46, 0.16, 0.09, 0.03, C.glass);
    gl.box(0.72, 0.2, -0.46, 0.16, 0.09, 0.03, C.glass);
    // 状态灯带（沿车体两侧，单独染色）
    strip = new Geo();
    strip.box(0, 0.245, 0.566, 1.42, 0.05, 0.012, C.white);
    strip.box(0, 0.245, -0.566, 1.42, 0.05, 0.012, C.white);
    strip.box(0.9, 0.34, 0, 0.012, 0.1, 0.3, C.white);
    // 天线 + 铭牌
    m.cylinder(-0.82, 0.55, -0.42, 0.008, 0.34, 6, C.steelDark, 'y');
    m.box(-0.82, 0.72, -0.42, 0.03, 0.03, 0.03, C.cyan);
    g.box(0.0, 0.3, 0.565, 0.5, 0.1, 0.012, util.hex('#2b333d'));
    for (var n = 0; n < 4; n++) g.box(-0.18 + n * 0.12, 0.3, 0.573, 0.06, 0.05, 0.008, util.hex('#d7dce2'));
    // 电量显示（顶部四条）
    strip.box(-0.3, 0.425, 0.2, 0.5, 0.008, 0.06, C.white);

    // 载货托盘
    var cp = new Parts();
    var cg = cp.get('paint'), cm = cp.get('metal');
    cg.chamferBox(0, 0.055, 0, 1.15, 0.11, 0.85, 0.02, C.wood, { top: util.hex('#b98a5a') });
    for (var b = 0; b < 3; b++) cg.box(-0.3 + b * 0.3, 0.115, 0, 0.08, 0.03, 0.8, util.hex('#8f6740'));
    cm.gear(0, 0.18, 0, 0.21, 0.16, 20, 0.07, C.gearSteel, 'y', C.steelDark);
    cm.gear(-0.3, 0.18, 0.18, 0.19, 0.14, 20, 0.07, C.gearBrass, 'y', C.steelDark);
    cm.gear(0.3, 0.18, -0.18, 0.18, 0.13, 20, 0.07, C.gearSteel, 'y', C.steelDark);
    cargo = cp;

    return { parts: p, wheels: wheels, lift: lift, lidar: lidarCap, strip: strip, cargo: cargo };
  }

  /* ================================================================ 充电桩 */
  function buildCharger() {
    var p = new Parts();
    var g = p.get('paint'), m = p.get('metal');
    g.chamferBox(0, 0.55, 0, 0.5, 1.1, 0.42, 0.05, C.bodyDark);
    g.chamferBox(0, 1.22, 0, 0.56, 0.34, 0.48, 0.05, util.hex('#2b5f90'));
    var scr = new Geo();
    scr.box(0, 1.24, 0.25, 0.4, 0.22, 0.02, C.cyan);
    // 受电刷头
    m.box(0.42, 0.42, 0, 0.36, 0.1, 0.6, C.chrome);
    m.box(0.6, 0.5, 0, 0.06, 0.1, 0.5, C.steelDark);
    // 电缆
    m.torus(0, 1.0, -0.3, 0.12, 0.02, 12, 6, C.rubber, 'y');
    // 底座 + 防撞柱
    g.box(0, 0.04, 0, 0.7, 0.08, 0.6, C.plinth);
    for (var i = 0; i < 2; i++) {
      m.cylinder(-0.55 + i * 1.1, 0.42, 0.42, 0.07, 0.84, 10, C.hazard, 'y');
      m.cylinder(-0.55 + i * 1.1, 0.84, 0.42, 0.075, 0.06, 10, C.bodyDeep, 'y');
    }
    return { parts: p, screen: scr };
  }

  /* ============================================================ 仓储/货架 */
  /** 立体货架：立柱 + 横撑 + 层板 */
  function rackGeo(w, h, d, levels, accent) {
    var p = new Parts();
    var g = p.get('paint'), m = p.get('metal');
    for (var sx = -1; sx <= 1; sx += 2) for (var sz = -1; sz <= 1; sz += 2) {
      g.box(sx * (w / 2 - 0.05), h / 2, sz * (d / 2 - 0.05), 0.09, h, 0.09, accent || C.blue);
    }
    for (var l = 0; l < levels; l++) {
      var y = 0.35 + l * (h - 0.5) / Math.max(1, levels - 1);
      m.box(0, y, 0, w - 0.1, 0.05, d - 0.1, C.steel);
      for (var sz2 = -1; sz2 <= 1; sz2 += 2) m.box(0, y - 0.03, sz2 * (d / 2 - 0.08), w - 0.1, 0.04, 0.05, C.steelDark);
    }
    for (var b = 0; b < 2; b++) {
      g.box(-w / 2 + 0.05, (b + 1) * h / 3, 0, 0.06, 0.05, d - 0.1, accent || C.blue);
      g.box(w / 2 - 0.05, (b + 1) * h / 3, 0, 0.06, 0.05, d - 0.1, accent || C.blue);
    }
    return p;
  }

  /* ============================================================ 车间结构件 */
  /** 门式刚架（工字钢立柱 + 桁架梁 + 檩条），构成厂房上部结构 */
  function trussGeo(spanX, spanZ, height, spacing) {
    var p = new Parts();
    var g = p.get('metal');
    var topY = height, chord = 0.5;
    // 沿 X 方向等距的门式刚架
    for (var x = 0; x <= spanX + 0.1; x += spacing) {
      for (var zi = 0; zi <= 1; zi++) {
        var z = zi * spanZ;
        g.box(x, topY / 2, z, 0.34, topY, 0.34, C.steelDark);
        g.box(x, 0.16, z, 0.62, 0.32, 0.62, C.steelDark);
        g.box(x, topY - 0.05, z, 0.44, 0.1, 0.44, C.steelDark);
      }
      // 横梁：上下弦 + 腹杆
      g.box(x, topY, spanZ / 2, 0.24, 0.24, spanZ, C.steelDark);
      g.box(x, topY - chord, spanZ / 2, 0.18, 0.14, spanZ, C.steelDark);
      for (var z2 = 1.5; z2 < spanZ; z2 += 3.0) {
        var up = (Math.round(z2 / 3.0) % 2 === 0);
        g.quad([x, up ? topY - chord : topY, z2], [x, up ? topY - chord : topY, z2 + 3.0],
          [x, up ? topY : topY - chord, z2 + 3.0], [x, up ? topY : topY - chord, z2], C.steelDark, [1, 0, 0]);
        g.quad([x, up ? topY - chord : topY, z2], [x, up ? topY - chord : topY, z2 + 3.0],
          [x, up ? topY : topY - chord, z2 + 3.0], [x, up ? topY : topY - chord, z2], C.steelDark, [-1, 0, 0]);
      }
    }
    // 纵向檩条
    for (var zc = 0; zc <= spanZ + 0.1; zc += spanZ / 4) {
      g.box(spanX / 2, topY + 0.22, zc, spanX + 0.3, 0.12, 0.12, C.steelDark);
    }
    // 端部纵向系杆
    g.box(spanX / 2, topY - chord, 0, spanX + 0.3, 0.1, 0.1, C.steelDark);
    g.box(spanX / 2, topY - chord, spanZ, spanX + 0.3, 0.1, 0.1, C.steelDark);
    return p;
  }

  /** 顶部 LED 灯带 */
  function ceilingLampGeo(len) {
    var p = new Parts();
    var g = p.get('paint');
    var e = new Geo();
    g.box(0, 0, 0, len, 0.1, 0.22, C.bodyDeep);
    e.box(0, -0.07, 0, len - 0.1, 0.03, 0.16, C.white);
    g.box(0, 0.08, 0, 0.04, 0.16, 0.04, C.steelDark);
    return { parts: p, glow: e };
  }

  WS.models = {
    C: C, Parts: Parts,
    machine: function (stageIndex, rot, scale) {
      if (!BUILDERS[stageIndex]) return null;
      applyStageTint(stageIndex);
      var p = new Parts();
      var res = BUILDERS[stageIndex](p);
      res.parts = p;
      if (rot) { for (var rk in p.all()) p.all()[rk].rotY(rot); }
      if (scale && scale !== 1) { for (var sk in p.all()) p.all()[sk].scale(scale); }
      resetTint();
      res.tint = STAGE_TINT[stageIndex % STAGE_TINT.length];
      return res;
    },
    bufferRack: bufferRack,
    bin: binGeo,
    amr: buildAMR,
    charger: buildCharger,
    rack: rackGeo,
    truss: trussGeo,
    ceilingLamp: ceilingLampGeo,
    stackLight: stackLight
  };
})(window);
