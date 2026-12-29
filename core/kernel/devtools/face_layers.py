# -*- coding: utf-8 -*-
"""叠在一起的面: 找出隔得太近、会抢着显示(闪)的, 把它们推开一点。移植与修复共用(port_java_pack.SeparatePackLayers)。纯 Python 2.7
(转换器自带的那份没有第三方库)。从女仆工程的 scripts/tlm_port/layers.py 改来: 那边的模型是固定的, 推到 0.05 像素再逐个看过; 这边什么模型都有,
只推真正分不出前后的, 顺序保证不变(藏在脸后面、用动画往前挪 1 像素才露出来的表情, 推多了会被脸盖住)。

为什么要推: Java 的顶点是单精度, 贴图层隔 0.001 像素就分得出前后; 基岩的顶点按半精度浮点存(实体按骨骼里的像素存, 8～16 像素处一档
0.0078、32 像素以外一档 0.03; 方块按区块里的格存, 8～16 格处一档 0.125 像素), 隔不到一档的两层会舍入到同一处, 镜头一动就来回变
(2026-12-29 在安卓版引擎上量的)。

四种情况:
- 同向(SAME): 两块的面朝同一边、隔不到 gap、都看得见而且颜色不同。外面那层往外推到隔 gap; 一样远的, 后画的(Java 的顺序: 父骨骼先画、
  同一骨骼按文件里的先后)算外面那层。只推这一个面(改 origin / size), 别的面不动, 所以一个方块在这边是外层、在那边是里层也推得开。
  两根骨骼上的小块(眼珠、高光)离得近也当叠着: 它们会互相滑过去(SWAY)。
- 薄片(SHEET): 厚度为 0 的方块正反两个面重合。两面颜色不同, 或者片是斜的 / 平的(实体着色按法线上下算明暗, 正反不一样亮)时会闪: 往两边
  各加厚 gap / 2, 朝镜头的那面就总在前面。
- 透过去(THROUGH): 贴在外面的图案画在朝里那面上、朝外那面是透明的(材质不剔除背面, 隔着透明的看得见): 薄片, 或者只画了那一面的方块。
  整块往外挪。
- 接缝(SEAM): 两块背对背贴着, 平时被它们自己的侧面挡住看不见; 有一块没封死(少画了面、贴图有透明的地方)时看得进去, 一面亮一面暗: 小的
  那块伸进另一块 gap 深, 从哪边看都是朝着镜头的那面在前。
会动的模型(posed): 头会低会抬、睡觉时整个躺平, 静止时竖着的片也会歪过来, 正反两面按歪 30 度时的明暗比。

坐标是几何文件的(像素, y 向上); 旋转按引擎的约定(先 x 再 y 再 z, x、z 两个角取反)。
"""
from __future__ import division

import copy
import math
import struct
import zlib

GAP = 0.01           # 作者惯用的间距, 够这么多的不动: 9 格以内分得出前后, 再远那几层在屏幕上也只剩几个像素
STEPS = 1.5          # 离骨骼枢轴远的, 至少隔这么多档
SWAY, SMALL = 1.5, 1.5  # 两根骨骼上同向的两块, 有一块半径不到 SMALL 像素(眼珠、高光): 离得不到 SWAY 像素也当叠着, 它们会动, 推完前后不能颠倒
MIN_AREA, MIN_WIDTH = 0.24, 0.15  # 重叠不到这么多平方像素、或者窄得只剩这么宽一条的不管(推完检查时放宽, 见 Overlaps 的 least)
COLOR = 16           # 两面颜色差不到这么多(0～255, 含明暗)看不出在变
THIN = 0.1           # 厚度不到这么多像素的算薄片
ENOUGH = 0.9         # 推到该隔的九成就算够(取整、两个面差一点点不平行都会少一丁点)
ROUNDS = 6           # 最多推几遍(多数一遍就够)
TURNS = 40           # 来回推不开的, 两边各让一半最多让几遍
LIMIT = 0.3          # 一叠好多层时最外面那层最多推这么多, 每层之间就隔得小一点
LIGHT = 0.55         # 实体着色: 朝上的面比朝下的亮这么多(乘在贴图颜色上)
TILT = 0.5           # 会动的模型歪 30 度时法线的上下分量
SAMPLES = 9          # 重叠的地方每边取几个点比颜色
PHASE = 0.4783       # 点落在小格里的位置: 避开贴图像素的边界(两个解释器的三角函数末位不同, 落在边界上会取到不同的像素)
_EPSILON = 1e-5      # 比距离时留的余地, 同一个原因
_SLACK = 0.05        # 归堆时离原点的距离差多留这么多(两个面差一点点不平行时, 重叠处才量得准)
_SPOTS = [(k + PHASE) / SAMPLES for k in sorted(range(SAMPLES), key=lambda k: abs(k - SAMPLES // 2))]  # 先看中间
_KEY = 2000.0        # 法线按 1/2000 归堆(约 0.03 度), 偏移错开归堆的边界

SAME, SHEET, THROUGH, SEAM = "同向", "薄片", "透过去", "接缝"

# 面 → (轴, 0 小 / 1 大); 基岩几何里 east 在 x 小的一侧、west 在 x 大的一侧
SIDES = (("down", 1, 0), ("up", 1, 1), ("north", 2, 0), ("south", 2, 1), ("west", 0, 1), ("east", 0, 0))
# 四个角(每个轴取小 / 大), 贴图角依次是 (u1, v0) (u0, v0) (u0, v1) (u1, v1)
_CORNERS = {
    "down": ((1, 0, 0), (0, 0, 0), (0, 0, 1), (1, 0, 1)), "up": ((1, 1, 1), (0, 1, 1), (0, 1, 0), (1, 1, 0)),
    "north": ((1, 1, 0), (0, 1, 0), (0, 0, 0), (1, 0, 0)), "south": ((0, 1, 1), (1, 1, 1), (1, 0, 1), (0, 0, 1)),
    "west": ((1, 1, 1), (1, 1, 0), (1, 0, 0), (1, 0, 1)), "east": ((0, 1, 0), (0, 1, 1), (0, 0, 1), (0, 0, 0)),
}
_IDENTITY = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def Round(value, digits):
    """四舍五入到 digits 位小数(不用内置的 round: Python 2 / 3 取整规则不同)"""
    scale = 10 ** digits
    return math.floor(value * scale + 0.5) / scale


def _Mul(a, b):
    return tuple(tuple(a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] for j in range(3)) for i in range(3))


def _Apply(m, p):
    return (m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2], m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2],
            m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2])


def _Dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _Sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _Length(a):
    return math.sqrt(_Dot(a, a))


def Rotation(angles):
    """欧拉角(度)→ 文件坐标里的旋转矩阵"""
    if not angles or not any(angles):
        return _IDENTITY
    x, y, z = -math.radians(angles[0]), math.radians(angles[1]), -math.radians(angles[2])
    cx, sx, cy, sy, cz, sz = math.cos(x), math.sin(x), math.cos(y), math.sin(y), math.cos(z), math.sin(z)
    return _Mul(((cz, -sz, 0.0), (sz, cz, 0.0), (0.0, 0.0, 1.0)),
                _Mul(((cy, 0.0, sy), (0.0, 1.0, 0.0), (-sy, 0.0, cy)), ((1.0, 0.0, 0.0), (0.0, cx, -sx), (0.0, sx, cx))))


def _Turn(matrix, pivot):
    """绕 pivot 转 → (矩阵, 平移)"""
    moved = _Apply(matrix, pivot)
    return matrix, _Sub(pivot, moved)


def _Chain(outer, inner):
    """先 inner 再 outer"""
    moved = _Apply(outer[0], inner[1])
    return _Mul(outer[0], inner[0]), (moved[0] + outer[1][0], moved[1] + outer[1][1], moved[2] + outer[1][2])


def BoneMatrices(bones):
    """骨骼名(小写)→ (矩阵, 平移)"""
    table = dict((bone["name"].lower(), bone) for bone in bones)
    out = {}

    def matrix(name):
        if name not in out:
            bone = table[name]
            own = _Turn(Rotation(bone.get("rotation")), bone.get("pivot") or (0, 0, 0))
            parent = (bone.get("parent") or "").lower()
            out[name] = _Chain(matrix(parent), own) if parent in table and parent != name else own
        return out[name]

    for name in table:
        matrix(name)
    return out


class Face(object):
    """画出来的一个面: 哪个方块(骨骼序号, 方块序号)的哪一面、朝外的法线、离原点多远、四个角、贴图矩形、半精度在这里多少像素一档、
    方块沿这个方向多厚、同一个方块的全部面、贴图上有没有不透明 / 透明的地方(用到才查)"""

    __slots__ = ("cube", "side", "axis", "high", "normal", "offset", "points", "corners", "order", "step", "thick", "mates", "has", "middle", "radius",
                 "flip", "along", "heap")

    def __init__(self, cube, side, axis, high, normal, points, corners, order, step, thick, mates):
        self.cube, self.side, self.axis, self.high, self.order = cube, side, axis, high, order
        self.step, self.thick, self.mates, self.has = step, thick, mates, {True: None, False: None}
        self.normal, self.points, self.corners = normal, points, corners
        self.offset = _Dot(normal, points[0])
        self.middle = tuple((points[0][k] + points[2][k]) / 2.0 for k in range(3))
        self.radius = _Length(_Sub(points[0], points[2])) / 2.0
        # 平行的面归一堆(heap), 朝向相反的也在一起: 沿同一条轴 along 比先后, flip = 朝着轴的反方向
        x, y, z = normal
        self.flip = x < -1e-6 or (abs(x) <= 1e-6 and (y < -1e-6 or (abs(y) <= 1e-6 and z < 0)))
        self.along = (-x, -y, -z) if self.flip else normal
        self.heap = tuple(int(math.floor(v * _KEY + 0.3819)) for v in self.along)

    def Twin(self):
        """对面那个面; 不画的是 None"""
        return next((face for face in self.mates if face.axis == self.axis and face.high != self.high), None)


def _BoxRects(uv, size):
    """盒式 UV 展开图里六个面的矩形(尺寸向零截断, 同引擎; 高度截断成 0 时只有上下两面)"""
    dx, dy, dz = int(size[0]), int(size[1]), int(size[2])
    u, v = int(uv[0]), int(uv[1])
    rects = {"down": (u + dz + dx, v + dz, u + dz + 2 * dx, v), "up": (u + dz, v, u + dz + dx, v + dz)}
    if dy > 0:
        top, low = v + dz, v + dz + dy
        rects.update({"east": (u, top, u + dz, low), "north": (u + dz, top, u + dz + dx, low),
                      "west": (u + dz + dx, top, u + 2 * dz + dx, low), "south": (u + 2 * dz + dx, top, u + 2 * dz + 2 * dx, low)})
    return rects


def _Rects(cube):
    """面 → (u0, v0, u1, v1, 转几个 90 度); 不画的面没有"""
    uv, size = cube.get("uv") or (0, 0), cube["size"]
    if not isinstance(uv, dict):
        return dict((name, rect + (0,)) for name, rect in _BoxRects(uv, size).items())
    rects = {}
    for name, axis, _high in SIDES:
        entry = uv.get(name)
        if entry is None:
            continue
        wide, tall = [(2, 1), (0, 2), (0, 1)][axis]
        width, height = entry.get("uv_size") or (size[wide], size[tall])
        u, v = entry["uv"]
        rects[name] = (u, v, u + width, v + height, int(entry.get("uv_rotation") or 0) // 90)
    return rects


def _DrawOrder(bones):
    """Java 画骨骼的先后: 父骨骼的方块先画, 再按文件里的先后画子骨骼 → 每根骨骼排第几"""
    index = dict((bone["name"].lower(), i) for i, bone in enumerate(bones))
    children, roots = {}, []
    for i, bone in enumerate(bones):
        parent = index.get((bone.get("parent") or "").lower())
        if parent is None or parent == i:
            roots.append(i)
        else:
            children.setdefault(parent, []).append(i)
    order, stack = {}, list(reversed(roots))
    while stack:
        i = stack.pop()
        order[i] = len(order)
        stack.extend(reversed(children.get(i, ())))
    return order


def Faces(bones, known=None, changed=None):
    """几何 → 画出来的面(静止姿态)。没有面积的面(薄片的侧边)不算。known、changed: 上一遍的面、之后动过的方块, 只重算动过的"""
    matrices, order, faces = BoneMatrices(bones), _DrawOrder(bones), []
    if known is not None:
        faces = [face for face in known if face.cube not in changed]
    for i, bone in enumerate(bones):
        if not bone.get("cubes") or i not in order:
            continue
        outer, hinge = matrices[bone["name"].lower()], bone.get("pivot") or (0, 0, 0)
        for j, cube in enumerate(bone["cubes"]):
            if known is not None and (i, j) not in changed:
                continue
            inflate = cube.get("inflate", bone.get("inflate")) or 0
            low = [cube["origin"][k] - inflate for k in range(3)]
            high = [cube["origin"][k] + cube["size"][k] + inflate for k in range(3)]
            whole, turn = outer, None
            if cube.get("rotation") and any(cube["rotation"]):
                pivot = cube.get("pivot") or [cube["origin"][k] + cube["size"][k] / 2.0 for k in range(3)]
                turn = _Turn(Rotation(cube["rotation"]), pivot)
                whole = _Chain(outer, turn)
            step = _Step(low, high, turn, hinge)
            corner = {}
            for x in (0, 1):
                for y in (0, 1):
                    for z in (0, 1):
                        p = _Apply(whole[0], (high[0] if x else low[0], high[1] if y else low[1], high[2] if z else low[2]))
                        corner[x, y, z] = (p[0] + whole[1][0], p[1] + whole[1][1], p[2] + whole[1][2])
            mirror = cube.get("mirror", bone.get("mirror")) is True
            rects, mates = _Rects(cube), []
            for name, axis, side in SIDES:
                rect = rects.get(name)
                if rect is None or min(high[k] - low[k] for k in range(3) if k != axis) < 1e-6:
                    continue
                if mirror and axis == 0:
                    side = 1 - side
                points = [corner[(1 - c[0]) if mirror else c[0], c[1], c[2]] for c in _CORNERS[name]]
                u0, v0, u1, v1, quarter = rect
                corners = [(u1, v0), (u0, v0), (u0, v1), (u1, v1)]
                corners = [corners[(k + quarter) % 4] for k in range(4)]
                sign = 1.0 if side else -1.0
                normal = tuple(whole[0][k][axis] * sign for k in range(3))
                mates.append(Face((i, j), name, axis, side, normal, points, corners, (order[i], j), step, high[axis] - low[axis], mates))
            faces.extend(mates)
    return faces


def _Step(low, high, turn, hinge):
    """方块的顶点(离骨骼枢轴多远存多远)按半精度存, 离得最远的那个角一档是多少像素"""
    far = 0.0
    for x in (low[0], high[0]):
        for y in (low[1], high[1]):
            for z in (low[2], high[2]):
                p = (x, y, z)
                if turn is not None:
                    p = _Apply(turn[0], p)
                    p = (p[0] + turn[1][0], p[1] + turn[1][1], p[2] + turn[1][2])
                far = max(far, abs(p[0] - hinge[0]), abs(p[1] - hinge[1]), abs(p[2] - hinge[2]))
    return 2.0 ** (math.frexp(far)[1] - 11) if far else 0.0


# ---------------------------------------------------------------------------------------------- 找 ----


def _Signed(polygon):
    """有向面积(不用内置的 sum: 3.12 起它对浮点数另做补偿, 两个版本结果的末位不同)"""
    area = 0.0
    for k in range(len(polygon)):
        (ax, ay), (bx, by) = polygon[k - 1], polygon[k]
        area += ax * by - bx * ay
    return area / 2.0


def _Clip(subject, clipper):
    """两个凸多边形的交"""
    if _Signed(clipper) < 0:
        clipper = clipper[::-1]
    out = subject
    for k in range(len(clipper)):
        (ax, ay), (bx, by) = clipper[k - 1], clipper[k]
        ex, ey = bx - ax, by - ay
        points, out = out, []
        sides = [ex * (p[1] - ay) - ey * (p[0] - ax) for p in points]
        for m in range(len(points)):
            p, q, sp, sq = points[m - 1], points[m], sides[m - 1], sides[m]
            if (sp >= 0) != (sq >= 0):
                t = sp / (sp - sq)
                out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
            if sq >= 0:
                out.append(q)
        if len(out) < 3:
            return []
    return out


class Overlap(object):
    """叠着的两个面: 哪种情况、里层、外层、隔多远(外层在外是正的)、该隔多远、重叠面积、重叠处两面的颜色最多差多少、重叠处均匀取的点
    (隔得够的没有取)。THROUGH 的里层是朝外的那个面, 外层是贴在它外面的方块朝里的那面; SEAM 的外层是要伸进去的那个面, 隔多远 = 已经伸进去多深
    (中间有缝是负的)"""

    __slots__ = ("kind", "back", "front", "gap", "need", "area", "delta", "points")

    def __init__(self, kind, back, front, gap, need, area, delta, points):
        self.kind, self.back, self.front, self.gap, self.need = kind, back, front, gap, need
        self.area, self.delta, self.points = area, delta, points

    def Fights(self, share=1.0):
        """会闪: 隔得不够(够该隔的 share 就算够), 又看得出差别"""
        return self.gap < self.need * share - _EPSILON and self.delta >= COLOR


def Colors(face, points, image, width, height, cutoff):
    """面上这些点的颜色(透明的 → None)"""
    (ox, oy, oz), (ax, ay, az), (bx, by, bz) = face.points[1], face.points[0], face.points[2]
    ax, ay, az, bx, by, bz = ax - ox, ay - oy, az - oz, bx - ox, by - oy, bz - oz
    aa, bb, ab = ax * ax + ay * ay + az * az, bx * bx + by * by + bz * bz, ax * bx + ay * by + az * bz
    det = aa * bb - ab * ab
    scaleX, scaleY = image.width / float(width), image.height / float(height)
    (u, v), (ua, va), (ub, vb) = face.corners[1], face.corners[0], face.corners[2]
    u, ua, ub, v, va, vb = u * scaleX, (ua - u) * scaleX, (ub - u) * scaleX, v * scaleY, (va - v) * scaleY, (vb - v) * scaleY
    pixels, across, right, down, out = image.pixels, image.width, image.width - 1, image.height - 1, []
    for px, py, pz in points:
        px, py, pz = px - ox, py - oy, pz - oz
        ra, rb = px * ax + py * ay + pz * az, px * bx + py * by + pz * bz
        s, t = (bb * ra - ab * rb) / det, (aa * rb - ab * ra) / det
        s = 1e-4 if s < 1e-4 else 0.9999 if s > 0.9999 else s
        t = 1e-4 if t < 1e-4 else 0.9999 if t > 0.9999 else t
        x, y = int(u + ua * s + ub * t), int(v + va * s + vb * t)
        color = pixels[(0 if y < 0 else down if y > down else y) * across + (0 if x < 0 else right if x > right else x)]
        out.append(color if color[3] >= cutoff else None)
    return out


def _Lights(a, b, light, posed):
    """两面各多亮 → [(a, b)]; 会动的模型, 朝向相反的两面再按往两边各歪 30 度算"""
    ups = [(a.normal[1], b.normal[1])] + ([(TILT, -TILT), (-TILT, TILT)] if posed and _Dot(a.normal, b.normal) < 0 else [])
    return [tuple(light * up / 2.0 + 1.0 - light / 2.0 for up in pair) for pair in ups]


def _Difference(a, b, points, images, width, height, cutoff, light, posed=False, through=None):
    """重叠的地方两面最多差多少(0～255); 没有哪张贴图里两面同一处都看得见 → 0。through: b 是朝里的面时, 只看它朝外那面(through)透明的
    地方"""
    worst, lights = 0.0, _Lights(a, b, light, posed)
    for image in images:
        firsts = Colors(a, points, image, width, height, cutoff)
        if not any(firsts):
            continue
        covers = Colors(through, points, image, width, height, cutoff) if through is not None else [None] * len(points)
        shown = set((first, second) for first, second, cover in zip(firsts, Colors(b, points, image, width, height, cutoff), covers)
                    if first and second and not cover)  # 重复的颜色只比一次
        for first, second in shown:
            worst = max(worst, max(abs(first[k] * one - second[k] * two) for k in range(3) for one, two in lights))
    return worst


def _Has(face, opaque, images, width, height, cutoff):
    """面上有没有不透明的 / 透明的地方(按贴图均匀抽查, 几张换肤有一张就算)"""
    if face.has[opaque] is None:
        face.has[opaque] = any(_Found(face, opaque, image, width, height, cutoff) for image in images)
    return face.has[opaque]


def _Found(face, opaque, image, width, height, cutoff):
    us, vs = [c[0] for c in face.corners], [c[1] for c in face.corners]
    left, top, wide, tall = min(us), min(vs), max(us) - min(us), max(vs) - min(vs)
    columns = [min(max(int((left + wide * spot) * image.width / float(width)), 0), image.width - 1) for spot in _SPOTS]
    for spot in _SPOTS:
        row = min(max(int((top + tall * spot) * image.height / float(height)), 0), image.height - 1) * image.width
        for x in columns:
            if (image.pixels[row + x][3] >= cutoff) == opaque:
                return True
    return False


def _Decal(face, images, width, height, cutoff):
    """隔着朝外那面看得见它: 薄片朝外那面有透明的地方, 或者整个方块只画了这一面"""
    if images is None:
        return face.thick <= THIN and face.Twin() is None
    if face.thick <= THIN:
        return face.Twin() is None or _Has(face.Twin(), False, images, width, height, cutoff)
    return not any(mate is not face and _Has(mate, True, images, width, height, cutoff) for mate in face.mates)


def _Open(face, images, width, height, cutoff):
    """方块没封死(少画了别的面, 或者别的面上有透明的地方), 看得见 face 的里侧; 薄片不算"""
    if "open" not in face.has:
        others = [mate for mate in face.mates if mate is not face]
        face.has["open"] = face.thick > THIN and (len(others) < 5 or images is not None and any(
            _Has(mate, False, images, width, height, cutoff) for mate in others))
    return face.has["open"]


def _Extent(face):
    """面积(取整到小数点后 4 位, 一样大的方块转过角度也算得一样)"""
    return Round(_Length(_Sub(face.points[0], face.points[1])) * _Length(_Sub(face.points[2], face.points[1])), 4)


def Overlaps(faces, images, width, height, gap=GAP, reach=0.0, cutoff=26, culled=False, light=LIGHT, least=(MIN_AREA, MIN_WIDTH), only=None, posed=False, sway=0.0):
    """隔不到 gap 又叠在一起的面对 [Overlap](四种情况见模块注; 两块都封死的接缝看不见, 不算)。images: 几张贴图(换肤), 任一张里看得出差别就算;
    None = 手上没有贴图, 当作处处看得出。reach: 再远这么多的也给(颜色差记 0, 推外层时要接着往外让)。culled: 材质剔除背面(正反两面不会一起
    看见)。least: 重叠的面积、宽度到多少才算。only: 只看牵涉到这几个方块的。posed: 会动的模型。sway: 见 SWAY"""
    heaps = None if only is None else set(face.heap for face in faces if face.cube in only)
    groups = {}
    for face in faces:
        if heaps is None or face.heap in heaps:
            groups.setdefault(face.heap, []).append((-face.offset if face.flip else face.offset, face.flip, face, face.along))
    found = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda m: (round(m[0], 5), m[2].order))
        widest = max(gap, STEPS * max(m[2].step for m in members)) + reach + _SLACK
        for i, (where, flip, face, axis) in enumerate(members):
            for k in range(i + 1, len(members)):
                other, otherFlip, second, along = members[k]
                if other - where >= widest:
                    break
                if (flip != otherFlip and culled) or (only is not None and face.cube not in only and second.cube not in only):
                    continue
                spare = other - where - max(gap, STEPS * (face.step + second.step) / 2.0) - (reach if flip == otherFlip else 0.0)
                if spare >= _SLACK or (spare > 0 and abs(axis[0] - along[0]) + abs(axis[1] - along[1]) + abs(axis[2] - along[2]) < 1e-7):
                    continue  # 隔得够远了(两个面正好平行时不用留余地)
                slack = sway if flip == otherFlip and face.cube[0] != second.cube[0] and min(face.radius, second.radius) < SMALL else 0.0
                if _Length(_Sub(face.middle, second.middle)) >= face.radius + second.radius + 1.5 * slack:
                    continue
                if flip != otherFlip and face.cube != second.cube and not any(
                        look(f, images, width, height, cutoff) for look in (_Decal, _Open) for f in (face, second)):
                    continue  # 两块都封死的接缝
                found.extend(_Pairs(face, second, flip, otherFlip, gap, reach, images, width, height, cutoff, light, least, posed, slack))
    return found


def _Pairs(low, high, lowFlip, highFlip, gap, reach, images, width, height, cutoff, light, least, posed, slack=0.0):
    """沿堆的轴 low 在下、high 在上的两个面 → [Overlap]; 没叠着、隔得够远 → []。slack: low 的四边各放宽这么多再看叠没叠着(放宽出去的地方
    按边上的颜色比)"""
    o = low.points[1]
    a, b = _Sub(low.points[0], o), _Sub(low.points[2], o)
    la, lb = _Length(a), _Length(b)
    a, b = tuple(v / la for v in a), tuple(v / lb for v in b)
    flat = []
    for face in (low, high):
        rows = [_Sub(p, o) for p in face.points]
        flat.append([(_Dot(r, a), _Dot(r, b)) for r in rows])
    if slack:
        flat[0] = [(la + slack, -slack), (-slack, -slack), (-slack, lb + slack), (la + slack, lb + slack)]
    shared = _Clip(flat[0], flat[1])
    area = abs(_Signed(shared)) if len(shared) > 2 else 0.0
    if area < least[0] or area < least[1] * max(math.hypot(p[0] - q[0], p[1] - q[1]) for p in shared for q in shared):
        return []

    # 在重叠处量隔多远(两个面可能差一点点不平行)
    x, y = (shared[0][0] + shared[len(shared) // 2][0]) / 2.0, (shared[0][1] + shared[len(shared) // 2][1]) / 2.0
    centre = (o[0] + a[0] * x + b[0] * y, o[1] + a[1] * x + b[1] * y, o[2] + a[2] * x + b[2] * y)
    distance = _Dot(high.normal, _Sub(high.points[1], centre)) / _Dot(high.normal, low.normal) * (-1.0 if lowFlip else 1.0)
    need = max(gap, STEPS * (low.step + high.step) / 2.0)
    if abs(distance) >= need + reach - _EPSILON:
        return []
    kinds = []
    if low.cube == high.cube:
        kinds.append((SHEET, low, high, abs(distance), None))
    elif lowFlip == highFlip:
        outward = -distance if lowFlip else distance  # 沿它们的法线, high 比 low 远多少
        back, front = (low, high) if outward > 0 else (high, low)  # 外层是沿法线更远的那个
        if abs(distance) < 1e-4:  # 一样远: 后画的在外
            back, front = sorted((low, high), key=lambda f: f.order)
        kinds.append((SAME, back, front, abs(distance), None))
    elif abs(distance) < need - _EPSILON:
        for back, front in ((low, high), (high, low)):  # front: 贴在外面的方块朝里的面, back: 它贴着的面
            outward = _Dot(back.normal, _Sub(centre, back.points[1])) if front is low else -_Dot(back.normal, _Sub(centre, front.points[1]))
            if outward > -1e-4 and _Decal(front, images, width, height, cutoff):
                kinds.append((THROUGH, back, front, outward, front.Twin()))
        if not kinds and min(low.thick, high.thick) > THIN and any(_Open(f, images, width, height, cutoff) for f in (low, high)):
            back, front = sorted((low, high), key=lambda f: (-_Extent(f), f.order))  # 小的(一样大就是后画的)伸进去
            kinds.append((SEAM, back, front, distance if lowFlip else -distance, None))
    found, points = [], []
    for kind, back, front, outward, through in kinds:
        delta = 0.0
        if abs(distance) < need - _EPSILON:
            points = points or _Grid(shared, o, a, b)
            delta = 255.0 if images is None else _Difference(back, front, points, images, width, height, cutoff, light, posed, through)
        found.append(Overlap(kind, back, front, outward, need, area, delta, points))
    return found


def _Grid(polygon, o, a, b):
    """多边形里均匀取点(平面坐标 → 空间: 原点 o, 两条轴 a、b)"""
    if _Signed(polygon) < 0:
        polygon = polygon[::-1]
    edges = [(p[0], p[1], q[0] - p[0], q[1] - p[1]) for p, q in zip(polygon, polygon[1:] + polygon[:1])]
    if len(polygon) == 4 and all(abs(dx) < 1e-9 or abs(dy) < 1e-9 for _x, _y, dx, dy in edges):
        edges = []  # 正着的长方形: 取的点都在里面
    xs, ys = [p[0] for p in polygon], [p[1] for p in polygon]
    left, low, wide, tall = min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    spots = []
    for m in range(SAMPLES):
        x = left + wide * (m + PHASE) / SAMPLES
        for n in range(SAMPLES):
            y = low + tall * (n + PHASE) / SAMPLES
            for px, py, dx, dy in edges:
                if dx * (y - py) - dy * (x - px) < -1e-9:
                    break
            else:
                spots.append((x, y))
    return [(o[0] + a[0] * x + b[0] * y, o[1] + a[1] * x + b[1] * y, o[2] + a[2] * x + b[2] * y) for x, y in spots or [(xs[0], ys[0])]]


# ---------------------------------------------------------------------------------------------- 推开 ----


def Separate(bones, width, height, images, gap=GAP, cutoff=26, posed=True, sway=SWAY):
    """叠得太近的推开(就地改 bones 的方块) → 改了几个方块。推过的又贴上别的, 再推一两遍; 一个面两头都要让、来回推不开的, 从原样重来, 两边各让
    一半。posed: 会动的模型(见模块注)"""
    moved, stacked, before = set(), set(), copy.deepcopy([bone.get("cubes") for bone in bones])

    def loose(pairs):
        return [pair for pair in pairs if pair.back.cube not in stacked or pair.front.cube not in stacked]  # 太厚的那几叠只推一遍

    faces, changed = Faces(bones), None
    pairs = Overlaps(faces, images, width, height, gap, LIMIT, cutoff, posed=posed, sway=sway)
    for turn in range(ROUNDS + 1):
        if turn:
            faces = Faces(bones, faces, changed)
            if not any(pair.Fights(ENOUGH) for pair in loose(Overlaps(faces, images, width, height, gap, 0.0, cutoff, only=moved, posed=posed, sway=sway))):
                break
            if turn == ROUNDS:
                for bone, cubes in zip(bones, before):
                    if cubes:
                        bone["cubes"][:] = cubes
                return _Settle(bones, width, height, images, gap, cutoff, posed, sway)
            # 上一遍没动过的两块之间不会变, 只重看牵涉到动过的
            pairs = [pair for pair in pairs if pair.back.cube not in changed and pair.front.cube not in changed]
            pairs += Overlaps(faces, images, width, height, gap, LIMIT, cutoff, only=changed, posed=posed, sway=sway)
        grow, tall = _Pushes(faces, loose(pairs))
        changed = {}
        for (cube, axis, high), amount in grow.items():
            if abs(amount) > _EPSILON:
                changed.setdefault(cube, {})[axis, high] = amount
        for (i, j), sides in changed.items():
            _Grow(bones[i]["cubes"][j], sides)
        moved.update(changed)
        stacked.update(tall)
    return len(moved)


# 每种情况里层、外层各往哪边让(沿各自的法线, 往外是正的)
_WAYS = {SAME: (-1, 1), SHEET: (1, 1), THROUGH: (-1, -1), SEAM: (1, 1)}


def _Settle(bones, width, height, images, gap, cutoff, posed, sway=0.0):
    """每一对差多少两边各让一半, 几头的要求加在一起, 让到都够为止 → 改了几个方块"""
    moved, changed, faces = set(), None, Faces(bones)
    for _turn in range(TURNS):
        near, changed = changed, {}  # 上一遍没动过的两块之间不会变, 不用再看
        for pair in Overlaps(faces, images, width, height, gap, 0.0, cutoff, only=near, posed=posed, sway=sway):
            if pair.Fights(ENOUGH):
                for face, way in zip((pair.back, pair.front), _WAYS[pair.kind]):
                    sides = changed.setdefault(face.cube, {})
                    sides[face.axis, face.high] = sides.get((face.axis, face.high), 0.0) + way * (pair.need - pair.gap) / 2.0
        if not changed:
            break
        for (i, j), sides in changed.items():
            cube = bones[i]["cubes"][j]
            for axis in set(axis for axis, _high in sides):
                low, high = sides.get((axis, 0), 0.0), sides.get((axis, 1), 0.0)
                if cube["size"][axis] + low + high < 0:  # 没有厚度的片只推一面: 另一面跟着走
                    side = (axis, 0 if abs(low) < abs(high) else 1)
                    sides[side] = sides.get(side, 0.0) - (cube["size"][axis] + low + high)
            _Grow(cube, sides)
        moved.update(changed)
        faces = Faces(bones, faces, changed)
    return len(moved)


def _Key(face, twin=False):
    """哪个方块的哪一面; twin: 它对面那一面(不画的也有)"""
    return (face.cube, face.axis, 1 - face.high if twin else face.high)


def _Pushes(faces, pairs):
    """→ ({面(_Key): 往外推多少(整块挪时, 朝里那面是负的)}, 太厚的那几叠里的方块)。按离里层的先后一个个推, 推过头又贴上更外面的就接着
    推那一个; 一叠太厚的(连在一起的一堆面里最多要推的超过 LIMIT)整堆把间距按比例缩小"""
    behind, lifted, inner, entries = {}, {}, {}, {}
    for face in faces:
        entries[_Key(face)] = (round(face.offset, 5), face.order)  # offset 沿自己的法线量: 里层在前
    for pair in pairs:
        if pair.kind == SHEET:
            if pair.Fights():
                for face in (pair.back, pair.front):
                    inner[_Key(face)] = max(inner.get(_Key(face), 0.0), (pair.need - pair.gap) / 2.0)
        elif pair.kind == SEAM:
            if pair.Fights():
                inner[_Key(pair.front)] = max(inner.get(_Key(pair.front), 0.0), pair.need - pair.gap)
        elif pair.kind == SAME:
            if pair.gap >= pair.need - _EPSILON or pair.Fights():  # 看不出差别的不用分先后
                behind.setdefault(_Key(pair.front), []).append(pair)
        elif pair.Fights():
            outside = _Key(pair.front, True)
            lifted.setdefault(outside, []).append(pair)
            entries.setdefault(outside, (round(pair.front.thick - pair.front.offset, 5), pair.front.order))
    ordered = sorted(entries, key=lambda key: (entries[key], key))

    def push(scale):
        grow, root = dict(inner), {}
        for key in ordered:
            for pair in behind.get(key, ()):
                back = _Key(pair.back)
                need = pair.need * scale.get(back, 1.0) - pair.gap + grow.get(back, 0.0)
                if need > _EPSILON:
                    grow[key] = max(grow.get(key, 0.0), need)
                    root[key] = root.get(back, back)
            shift = 0.0
            for pair in lifted.get(key, ()):
                back = _Key(pair.back)
                shift = max(shift, pair.need * scale.get(back, 1.0) - pair.gap + grow.get(back, 0.0) + inner.get(_Key(pair.front), 0.0))
                root[key] = root.get(back, back)
            if shift > _EPSILON:  # 朝里那面离开它贴着的面, 朝外那面至少跟着挪这么多
                inside = (key[0], key[1], 1 - key[2])
                grow[key], grow[inside] = max(grow.get(key, 0.0), shift), inner.get(inside, 0.0) - shift
        return grow, root

    grow, root = push({})
    tall = {}
    for key, amount in grow.items():
        if amount > LIMIT:
            tall[root.get(key, key)] = max(tall.get(root.get(key, key), 0.0), amount)
    stacked = [key for key in set(grow) | set(tall) if root.get(key, key) in tall]
    if tall:
        grow, _root = push(dict((key, LIMIT / tall[root.get(key, key)]) for key in stacked))
    return grow, set(key[0] for key in stacked)


def _Number(value, digits=4):
    value = Round(value, digits)
    return int(value) if value == int(value) else value


def _Grow(cube, sides):
    """方块的几个面各往外推一点: 改 origin / size, 贴图坐标不动。盒式 UV 按截断成整数的尺寸铺, 推完整数部分变了的改用整体膨胀"""
    size = list(cube["size"])
    if cube.get("rotation") and "pivot" not in cube:
        cube["pivot"] = [_Number(cube["origin"][k] + size[k] / 2.0, 5) for k in range(3)]
    origin = list(cube["origin"])
    for (axis, high), amount in sides.items():
        size[axis] += amount
        if not high:
            origin[axis] -= amount
    if not isinstance(cube.get("uv"), dict) and any(int(size[k] + _EPSILON) != int(cube["size"][k]) for k in range(3)):
        cube["inflate"] = _Number((cube.get("inflate") or 0) + max(sides.values()))
        return
    cube["origin"], cube["size"] = [_Number(v) for v in origin], [_Number(v) for v in size]


# ---------------------------------------------------------------------------------------------- 贴图 ----


class TextureError(Exception):
    """这张贴图读不了(原因)"""


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
MAX_TEXTURE = 4096  # 边长超过这么多像素的不读


class Texture(object):
    """一张贴图。像素不逐个拆成元组(2048 × 2048 的要几百 MB), 留着解码后的字节, 取到哪个拆哪个: pixels[行 × 宽 + 列] → (r, g, b, a)"""

    def __init__(self, width, height, channels, data, table=None):
        self.width, self.height, self.channels, self.data, self.table = width, height, channels, data, table
        self.pixels = self

    def __getitem__(self, index):
        channels, data = self.channels, self.data
        if channels == 4:
            index *= 4
            return data[index], data[index + 1], data[index + 2], data[index + 3]
        if self.table is not None:
            return self.table[data[index]]
        if channels == 3:
            index *= 3
            return data[index], data[index + 1], data[index + 2], 255
        gray = data[index * channels]
        return gray, gray, gray, data[index * 2 + 1] if channels == 2 else 255


def ReadTexture(data):
    """PNG 文件内容 → Texture; 不是 PNG、隔行存的、16 位的、太大的 → TextureError"""
    data = bytes(data)
    if data[:8] != _PNG_SIGNATURE:
        raise TextureError(u"不是 PNG")
    header, palette, transparency, packed, pos = None, b"", b"", [], 8
    while pos + 8 <= len(data):
        length, tag = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", chunk[:13])
        elif tag == b"PLTE":
            palette = bytearray(chunk)
        elif tag == b"tRNS":
            transparency = bytearray(chunk)
        elif tag == b"IDAT":
            packed.append(chunk)
        elif tag == b"IEND":
            break
    if header is None:
        raise TextureError(u"文件头坏了")
    width, height, depth, color, _compression, _filter, interlace = header
    if max(width, height) > MAX_TEXTURE:
        raise TextureError(u"太大({} × {})".format(width, height))
    if interlace or color not in _PNG_CHANNELS or depth not in ((8, 4, 2, 1) if color in (0, 3) else (8,)):
        raise TextureError(u"存法不支持(颜色类型 {}、{} 位{})".format(color, depth, u"、隔行" if interlace else u""))
    channels = _PNG_CHANNELS[color]
    try:
        raw = bytearray(zlib.decompress(b"".join(packed)))
    except zlib.error:
        raise TextureError(u"数据坏了")
    stride = (width * channels * depth + 7) // 8
    if len(raw) < (stride + 1) * height:
        raise TextureError(u"数据不全")
    pixels = _Unfilter(raw, stride, height, max(1, channels * depth // 8))
    if depth < 8:
        pixels = _Unpack(pixels, width, height, stride, depth)
    table = None
    if color == 3:
        table = [(palette[k], palette[k + 1], palette[k + 2], transparency[k // 3] if k // 3 < len(transparency) else 255)
                 for k in range(0, len(palette) - 2, 3)]
        table += [(0, 0, 0, 0)] * (256 - len(table))
    elif color == 0 and depth < 8:
        top = (1 << depth) - 1
        table = [(k * 255 // top,) * 3 + (255,) for k in range(top + 1)]
    return Texture(width, height, channels, pixels, table)


def _Unfilter(raw, stride, height, step):
    """去掉每行的预测 → 整张图的字节"""
    out, above, pos = bytearray(), bytearray(stride), 0
    for _row in range(height):
        kind, line = raw[pos], raw[pos + 1:pos + 1 + stride]
        pos += stride + 1
        if kind == 1:
            for i in range(step, stride):
                line[i] = (line[i] + line[i - step]) & 255
        elif kind == 2:
            for i in range(stride):
                line[i] = (line[i] + above[i]) & 255
        elif kind == 3:
            for i in range(stride):
                line[i] = (line[i] + (((line[i - step] if i >= step else 0) + above[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                up = above[i]
                if i < step:
                    line[i] = (line[i] + up) & 255
                    continue
                left, corner = line[i - step], above[i - step]
                fromLeft, fromUp = up - corner, left - corner
                fromCorner = abs(fromLeft + fromUp)
                fromLeft, fromUp = abs(fromLeft), abs(fromUp)
                line[i] = (line[i] + (left if fromLeft <= fromUp and fromLeft <= fromCorner else up if fromUp <= fromCorner else corner)) & 255
        elif kind:
            raise TextureError(u"数据坏了")
        out += line
        above = line
    return out


def _Unpack(data, width, height, stride, depth):
    """一个字节里存着几个像素的(1 / 2 / 4 位)拆成一个像素一个字节"""
    out, each, mask = bytearray(), 8 // depth, (1 << depth) - 1
    for y in range(height):
        for x in range(width):
            out.append((data[y * stride + x // each] >> (8 - depth * (x % each + 1))) & mask)
    return out
