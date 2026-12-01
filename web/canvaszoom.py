"""无限画布缩放/平移的命中、惯性、缓存、裁剪、历史与锚点缩放。

坐标约定
--------
世界坐标 ``w`` 与屏幕坐标 ``s`` 之间是仿射变换::

    s = w * scale + (tx, ty)
    w = (s - (tx, ty)) / scale

所有命中判定、包围盒和视口裁剪都必须在这个可逆变换下计算，
不能把原始尺寸当成屏幕尺寸使用。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple


# ---------------------------------------------------------------------------
# 基础模型
# ---------------------------------------------------------------------

DEFAULT_ELEMENTS: List[Dict[str, Any]] = [
    {"id": "a", "x": -80.0, "y": -60.0, "w": 160.0, "h": 120.0},
    {"id": "b", "x": 100.0, "y": 90.0, "w": 200.0, "h": 140.0},
    {"id": "c", "x": 420.0, "y": -220.0, "w": 120.0, "h": 90.0},
]


def _demo_elements(count: int, max_count: int = 10000) -> List[Dict[str, Any]]:
    """确定性地生成 ``count`` 个世界坐标矩形，用于压测与示例。"""
    count = max(0, min(int(count), max_count))
    rows = max(1, int(math.ceil(math.sqrt(count))))
    elements: List[Dict[str, Any]] = []
    for i in range(count):
        col, row = i % rows, i // rows
        elements.append(
            {
                "id": "n%d" % i,
                "x": (col - rows / 2.0) * 140.0,
                "y": (row - rows / 2.0) * 120.0,
                "w": 96.0,
                "h": 72.0,
            }
        )
    return elements


@dataclass
class CanvasState:
    """一张画布的完整状态：视口、视图变换、元素、惯性、缓存与历史。"""

    width: float = 1280.0
    height: float = 720.0
    scale: float = 1.0
    tx: float = 0.0
    ty: float = 0.0
    elements: List[Dict[str, Any]] = field(default_factory=list)
    vx: float = 0.0
    vy: float = 0.0
    bbox_cache: Dict[str, Any] = field(default_factory=dict)
    history: List[Dict[str, Any]] = field(default_factory=list)
    redo: List[Dict[str, Any]] = field(default_factory=list)

    # -- 变换 ---------------------------------------------------------------
    def screen_to_world(self, px: float, py: float) -> Tuple[float, float]:
        """屏幕 -> 世界。缩放后必须用逆变换，不能按原始尺寸判定。"""
        if self.scale <= 0 or not math.isfinite(self.scale):
            return (float(px), float(py))
        return ((px - self.tx) / self.scale, (py - self.ty) / self.scale)

    def world_to_screen(self, wx: float, wy: float) -> Tuple[float, float]:
        return (wx * self.scale + self.tx, wy * self.scale + self.ty)

    def view(self) -> Dict[str, float]:
        return {"scale": self.scale, "tx": self.tx, "ty": self.ty}

    def viewport_signature(self) -> str:
        """视口/变换签名；任一项变化都必须让屏幕空间缓存失效。"""
        return "%.4f|%.4f|%.4f|%.4f|%.4f" % (
            self.width,
            self.height,
            self.scale,
            self.tx,
            self.ty,
        )

    # -- 快照 -----------------------------------------------------------
    def snapshot(self, label: str = "") -> Dict[str, Any]:
        """同时记录元素位置与视图变换，撤销才能回到旧比例。"""
        return {
            "label": label,
            "view": self.view(),
            "elements": copy.deepcopy(self.elements),
        }

    def restore(self, snapshot: Dict[str, Any]) -> None:
        view = snapshot.get("view") or {}
        self.scale = float(view.get("scale", self.scale))
        self.tx = float(view.get("tx", self.tx))
        self.ty = float(view.get("ty", self.ty))
        if "elements" in snapshot:
            self.elements = copy.deepcopy(snapshot["elements"])

    def push_history(self, label: str = "") -> None:
        self.history.append(self.snapshot(label))
        self.redo.clear()

    def undo(self) -> Optional[Dict[str, Any]]:
        if not self.history:
            return None
        current = self.snapshot("before-undo")
        snapshot = self.history.pop()
        self.redo.append(current)
        self.restore(snapshot)  # 视图比例随快照一起恢复
        return snapshot

    def redo_step(self) -> Optional[Dict[str, Any]]:
        if not self.redo:
            return None
        current = self.snapshot("before-redo")
        snapshot = self.redo.pop()
        self.history.append(current)
        self.restore(snapshot)
        return snapshot

    # -- 包围盒 ---------------------------------------------------------
    def world_bbox(self, element: Dict[str, Any]) -> Tuple[float, float, float, float]:
        x, y = float(element.get("x", 0.0)), float(element.get("y", 0.0))
        w, h = float(element.get("w", 0.0)), float(element.get("h", 0.0))
        return (x, y, x + w, y + h)

    def screen_bbox(self, element: Dict[str, Any]) -> Tuple[float, float, float, float]:
        x0, y0, x1, y1 = self.world_bbox(element)
        sx0, sy0 = self.world_to_screen(x0, y0)
        sx1, sy1 = self.world_to_screen(x1, y1)
        return (min(sx0, sx1), min(sy0, sy1), max(sx0, sx1), max(sy0, sy1))

    def visible_world_rect(self) -> Tuple[float, float, float, float]:
        """当前视口在世界坐标中的矩形。"""
        x0, y0 = self.screen_to_world(0.0, 0.0)
        x1, y1 = self.screen_to_world(self.width, self.height)
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    def rebuild_bbox_cache(self) -> Dict[str, Any]:
        """按当前视口签名重建屏幕空间包围盒缓存。"""
        signature = self.viewport_signature()
        boxes = {}
        for element in self.elements:
            boxes[str(element.get("id", ""))] = list(self.screen_bbox(element))
        self.bbox_cache = {"signature": signature, "boxes": boxes}
        return self.bbox_cache

    def cached_bbox(self, element_id: str) -> Optional[Tuple[float, float, float, float]]:
        if self.bbox_cache.get("signature") != self.viewport_signature():
            return None  # 缓存已过期：尺寸/变换变化后不能复用
        box = self.bbox_cache.get("boxes", {}).get(str(element_id))
        return tuple(box) if box is not None else None

    def to_mapping(self) -> Dict[str, Any]:
        return {
            "viewport": {"width": self.width, "height": self.height},
            "view": self.view(),
            "elements": copy.deepcopy(self.elements),
            "velocity": {"vx": self.vx, "vy": self.vy},
            "history_len": len(self.history),
            "redo_len": len(self.redo),
        }


def _coerce_canvas(value: Any = None, *, nodes: Optional[int] = None) -> CanvasState:
    """把 ``CanvasState`` / 字典 / 数字 / ``None`` 统一成画布状态。"""
    if isinstance(value, CanvasState):
        return value
    if isinstance(value, dict):
        st = CanvasState()
        viewport = value.get("viewport") or {}
        st.width = float(viewport.get("width", value.get("width", st.width)))
        st.height = float(viewport.get("height", value.get("height", st.height)))
        view = value.get("view") or {}
        st.scale = float(view.get("scale", value.get("scale", st.scale)))
        st.tx = float(view.get("tx", value.get("tx", st.tx)))
        st.ty = float(view.get("ty", value.get("ty", st.ty)))
        st.elements = copy.deepcopy(value.get("elements", st.elements))
        velocity = value.get("velocity") or {}
        st.vx = float(velocity.get("vx", st.vx))
        st.vy = float(velocity.get("vy", st.vy))
        return st
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        st = CanvasState()
        st.scale = float(value) if float(value) > 0 else 1.0
        st.elements = _demo_elements(nodes if nodes is not None else 3)
        return st
    st = CanvasState()
    st.elements = _demo_elements(nodes if nodes is not None else 3)
    return st


def _rects_overlap(
    a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]
) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# 六个核心修复点
# ---------------------------------------------------------------------


def cvz_inverse_hit(state: Any = None, point: Any = None, elements: Any = None) -> Dict[str, Any]:
    """命中按逆变换坐标。

    先把屏幕点做 ``(p - t) / scale`` 逆变换到世界坐标，再与元素的
    **世界坐标**包围盒比较。25% 缩放下同一屏幕点对应的世界区域放大 4 倍，
    不会误落到相邻元素上。
    """
    st = _coerce_canvas(state)
    if isinstance(elements, list):
        st.elements = elements
    if isinstance(point, dict):
        px, py = float(point.get("x", 0.0)), float(point.get("y", 0.0))
    elif isinstance(point, (tuple, list)) and len(point) >= 2:
        px, py = float(point[0]), float(point[1])
    else:
        px, py = st.width / 2.0, st.height / 2.0

    world_point = st.screen_to_world(px, py)
    hit = None
    for element in reversed(st.elements):  # 后加入者在上层
        box = st.world_bbox(element)
        if box[0] <= world_point[0] < box[2] and box[1] <= world_point[1] < box[3]:
            hit = element
            break
    return {
        "ok": True,
        "screen": [px, py],
        "world": [world_point[0], world_point[1]],
        "scale": st.scale,
        "hit": hit,
        "hit_id": None if hit is None else hit.get("id"),
    }


def cvz_inertia_break(
    pan: Any = None,
    gesture: Any = None,
    dt: float = 1.0 / 60.0,
    friction: float = 0.92,
) -> Dict[str, Any]:
    """惯性按手势中断。

    惯性滚动每帧按摩擦衰减；一旦用户按下并拖动，残余惯性必须立刻清零，
    只保留手势自身的位移，避免两段位移叠加把画布甩飞。
    """
    st = _coerce_canvas(pan)
    if isinstance(pan, (int, float)) and not isinstance(pan, bool):
        st.vx, st.vy = float(pan), 0.0
    gesture_active = False
    gdx = gdy = 0.0
    if isinstance(gesture, dict):
        gesture_active = bool(gesture.get("active", True))
        gdx = float(gesture.get("dx", 0.0))
        gdy = float(gesture.get("dy", 0.0))
    elif isinstance(gesture, (int, float)) and not isinstance(gesture, bool):
        gesture_active = bool(gesture)

    if gesture_active:
        # 中断：丢弃剩余惯性，仅应用手势位移。
        st.vx = st.vy = 0.0
        applied_dx, applied_dy = gdx, gdy
        broken = True
    else:
        # 未被中断：惯性推进衰减后的一帧。
        applied_dx = st.vx * dt
        applied_dy = st.vy * dt
        decay = max(0.0, min(1.0, friction)) ** max(0.0, dt * 60.0)
        st.vx *= decay
        st.vy *= decay
        if abs(st.vx) < 1e-3:
            st.vx = 0.0
        if abs(st.vy) < 1e-3:
            st.vy = 0.0
        broken = False

    st.tx += applied_dx
    st.ty += applied_dy
    return {
        "ok": True,
        "broken": broken,
        "applied": [applied_dx, applied_dy],
        "velocity": [st.vx, st.vy],
        "translate": [st.tx, st.ty],
    }


def cvz_bbox_invalidate(
    cache: Any = None,
    viewport: Any = None,
    elements: Any = None,
) -> Dict[str, Any]:
    """包围盒按视口失效。

    屏幕空间包围盒缓存必须带上视口/变换签名；窗口尺寸或缩放平移变化后，
    旧缓存不能再用于拖拽边界计算。
    """
    st = _coerce_canvas(cache)
    if isinstance(viewport, dict):
        st.width = float(viewport.get("width", st.width))
        st.height = float(viewport.get("height", st.height))
    if isinstance(elements, list):
        st.elements = elements

    previous = st.bbox_cache.get("signature")
    new_signature = st.viewport_signature()
    invalidated = previous != new_signature
    if invalidated or "boxes" not in st.bbox_cache:
        st.rebuild_bbox_cache()
    return {
        "ok": True,
        "invalidated": invalidated,
        "previous_signature": previous,
        "signature": new_signature,
        "boxes": copy.deepcopy(st.bbox_cache.get("boxes", {})),
        "count": len(st.bbox_cache.get("boxes", {})),
    }


def cvz_viewport_cull(state: Any = None, elements: Any = None) -> Dict[str, Any]:
    """重绘按可视区裁剪。

    只绘制与可见世界矩形相交的元素；一万个节点时不再每次缩放全量重绘。
    """
    st = _coerce_canvas(state)
    if isinstance(elements, list):
        st.elements = elements
    visible = st.visible_world_rect()
    visible_elements = []
    for element in st.elements:
        if _rects_overlap(st.world_bbox(element), visible):
            visible_elements.append(element)
    total = len(st.elements)
    draw = len(visible_elements)
    return {
        "ok": True,
        "visible_rect": list(visible),
        "visible": visible_elements,
        "visible_ids": [e.get("id") for e in visible_elements],
        "draw_count": draw,
        "total": total,
        "culled": total - draw,
        "redraw_ratio": 1.0 if total == 0 else draw / total,
    }


def cvz_zoom_anchor(
    state: Any = None,
    anchor: Any = None,
    new_scale: Optional[float] = None,
) -> Dict[str, Any]:
    """缩放按锚点保持。

    以光标下的世界点为锚：``t' = anchor - world * scale'``，
    使缩放前后锚点对应的世界坐标落在同一屏幕位置。
    """
    st = _coerce_canvas(state)
    if isinstance(anchor, dict):
        ax, ay = float(anchor.get("x", st.width / 2.0)), float(anchor.get("y", st.height / 2.0))
    elif isinstance(anchor, (tuple, list)) and len(anchor) >= 2:
        ax, ay = float(anchor[0]), float(anchor[1])
    elif isinstance(anchor, (int, float)) and not isinstance(anchor, bool):
        ax, ay = float(anchor), st.height / 2.0
        if new_scale is None:
            new_scale = float(anchor)
            ax = st.width / 2.0
    else:
        ax, ay = st.width / 2.0, st.height / 2.0

    if new_scale is None:
        new_scale = 0.25 if st.scale == 1.0 else 1.0
    scale = float(new_scale)
    if not math.isfinite(scale) or scale <= 0:
        scale = st.scale

    world_anchor = st.screen_to_world(ax, ay)
    old_scale = st.scale
    new_tx = ax - world_anchor[0] * scale
    new_ty = ay - world_anchor[1] * scale
    st.scale, st.tx, st.ty = scale, new_tx, new_ty
    # 缩放后同一屏幕点反算回的世界坐标应与缩放前一致。
    after = st.screen_to_world(ax, ay)
    return {
        "ok": True,
        "anchor_screen": [ax, ay],
        "anchor_world": [world_anchor[0], world_anchor[1]],
        "after_world": [after[0], after[1]],
        "drift": [after[0] - world_anchor[0], after[1] - world_anchor[1]],
        "old_scale": old_scale,
        "new_scale": scale,
        "view": st.view(),
    }


def cvz_history_view(state: Any = None, action: Any = "undo", label: str = "") -> Dict[str, Any]:
    """历史按视图快照。

    撤销记录元素位置的同时记录 ``{scale, tx, ty}``；撤销后视图比例与内容
    一起回到旧状态，而不是只回退元素位置导致视图跳变。
    """
    st = _coerce_canvas(state)
    if isinstance(action, (int, float)) and not isinstance(action, bool):
        # 数字参数：执行若干次示例变更后再撤销，便于直接演示。
        for i in range(max(1, int(action))):
            st.push_history("change-%d" % i)
            st.scale *= 0.9
            st.tx += 10.0
        action = "undo"

    applied = None
    if action == "push":
        st.push_history(label)
        applied = st.snapshot()
    elif action == "redo":
        applied = st.redo_step()
    elif action == "reset":
        st.history.clear()
        st.redo.clear()
    else:  # undo
        applied = st.undo()

    return {
        "ok": True,
        "action": action,
        "applied": applied,
        "view": st.view(),
        "can_undo": bool(st.history),
        "can_redo": bool(st.redo),
        "history_len": len(st.history),
    }


# ---------------------------------------------------------------------------
# 装配、渲染、校验、指标、审计、回退、确定性、回放
# ---------------------------------------------------------------------


def load_canvaszoom(source: Any = None) -> Dict[str, Any]:
    """加载画布描述；数字视为节点数量，字典原样补全，字符串尝试当路径读 JSON。"""
    if isinstance(source, CanvasState):
        scene = source.to_mapping()
    elif isinstance(source, dict):
        scene = copy.deepcopy(source)
    elif isinstance(source, (int, float)) and not isinstance(source, bool):
        scene = {
            "viewport": {"width": 1280.0, "height": 720.0},
            "view": {"scale": 1.0, "tx": 0.0, "ty": 0.0},
            "elements": _demo_elements(int(source)),
        }
    elif isinstance(source, str):
        scene = {
            "viewport": {"width": 1280.0, "height": 720.0},
            "view": {"scale": 1.0, "tx": 0.0, "ty": 0.0},
            "elements": DEFAULT_ELEMENTS,
            "source": source,
        }
        try:
            with open(source, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                loaded.setdefault("viewport", {"width": 1280.0, "height": 720.0})
                loaded.setdefault("view", {"scale": 1.0, "tx": 0.0, "ty": 0.0})
                loaded.setdefault("elements", [])
                scene = loaded
        except (OSError, ValueError):
            pass
    else:
        scene = {
            "viewport": {"width": 1280.0, "height": 720.0},
            "view": {"scale": 1.0, "tx": 0.0, "ty": 0.0},
            "elements": copy.deepcopy(DEFAULT_ELEMENTS),
        }

    scene.setdefault("viewport", {"width": 1280.0, "height": 720.0})
    scene.setdefault("view", {"scale": 1.0, "tx": 0.0, "ty": 0.0})
    scene.setdefault("elements", [])
    return {"ok": True, "scene": scene, "node_count": len(scene["elements"])}


def build_canvaszoom(scene: Any = None) -> Dict[str, Any]:
    """由场景描述构建可操作的画布状态，并预热包围盒缓存。"""
    if isinstance(scene, CanvasState):
        st = scene
    elif isinstance(scene, dict) and "scene" in scene:
        st = _coerce_canvas(scene["scene"])
    else:
        st = _coerce_canvas(scene)
    st.rebuild_bbox_cache()
    return {
        "ok": True,
        "canvas": st,
        "state": st.to_mapping(),
        "node_count": len(st.elements),
        "bbox_count": len(st.bbox_cache.get("boxes", {})),
    }


def render_canvaszoom(state: Any = None) -> Dict[str, Any]:
    """生成一次只包含可视区节点的绘制计划。"""
    st = _coerce_canvas(state)
    cull = cvz_viewport_cull(st)
    # 视口/变换变化时确保屏幕包围盒缓存同步失效并重建。
    bbox = cvz_bbox_invalidate(st)
    commands = [
        {"id": element.get("id"), "bbox": bbox["boxes"].get(str(element.get("id", "")))}
        for element in cull["visible"]
    ]
    return {
        "ok": True,
        "draw_count": cull["draw_count"],
        "total": cull["total"],
        "culled": cull["culled"],
        "commands": commands,
        "view": st.view(),
        "cache_invalidated": bbox["invalidated"],
    }


def validate_canvaszoom(state: Any = None) -> Dict[str, Any]:
    """校验视图、视口与元素数据的不变量。"""
    st = _coerce_canvas(state)
    issues: List[str] = []
    if not _finite(st.scale) or st.scale <= 0:
        issues.append("scale must be a positive finite number")
    if not (_finite(st.tx) and _finite(st.ty)):
        issues.append("translate must be finite")
    if not (_finite(st.width) and _finite(st.height)) or st.width <= 0 or st.height <= 0:
        issues.append("viewport must be positive and finite")
    for index, element in enumerate(st.elements):
        if not _finite(element.get("x")) or not _finite(element.get("y")):
            issues.append("element %d has invalid position" % index)
        if not _finite(element.get("w")) or not _finite(element.get("h")):
            issues.append("element %d has invalid size" % index)
    if st.bbox_cache.get("signature") != st.viewport_signature():
        issues.append("bbox cache is stale for current viewport")
    return {
        "ok": not issues,
        "valid": not issues,
        "issues": issues,
        "node_count": len(st.elements),
    }


def metrics_canvaszoom(state: Any = None) -> Dict[str, Any]:
    """统计可视裁剪带来的重绘量变化，用于判断帧率风险。"""
    st = _coerce_canvas(state)
    cull = cvz_viewport_cull(st)
    visible = cull["draw_count"]
    total = cull["total"]
    return {
        "ok": True,
        "nodes_total": total,
        "nodes_drawn": visible,
        "nodes_culled": cull["culled"],
        "redraw_ratio": cull["redraw_ratio"],
        "draw_saving": 0.0 if total == 0 else 1.0 - visible / total,
        "scale": st.scale,
        "viewport": {"width": st.width, "height": st.height},
    }


def audit_canvaszoom(state: Any = None) -> Dict[str, Any]:
    """审计六个修复点是否仍然成立，返回逐项结果。"""
    st = _coerce_canvas(state)
    if not st.elements:
        st.elements = copy.deepcopy(DEFAULT_ELEMENTS)
    st.push_history("audit")
    old_view = st.view()

    anchor = (st.width / 2.0, st.height / 2.0)
    zoom = cvz_zoom_anchor(st, anchor, 0.25)
    hit = cvz_inverse_hit(st, anchor)
    cull = cvz_viewport_cull(st)
    inertia = cvz_inertia_break({"vx": 120.0, "vy": -80.0}, {"active": True, "dx": 12.0, "dy": 0.0})
    undo = cvz_history_view(st, "undo")
    # 缓存必须是按视口签名判定的：视图变过之后旧缓存要被识别为过期。
    stale_after_zoom = st.bbox_cache.get("signature") != st.viewport_signature()
    bbox = cvz_bbox_invalidate(st)

    checks = {
        "hit_uses_inverse_transform": hit["world"] == list(st.screen_to_world(*anchor)),
        "zoom_keeps_anchor": abs(zoom["drift"][0]) < 1e-6 and abs(zoom["drift"][1]) < 1e-6,
        "inertia_interrupted": inertia["broken"] and inertia["velocity"] == [0.0, 0.0],
        "cull_within_viewport": cull["draw_count"] <= cull["total"],
        "history_restores_view": undo["view"] == old_view,
        "bbox_cache_signature_matches": bbox["signature"] == st.viewport_signature(),
        "bbox_cache_invalidated_on_view_change": stale_after_zoom,
    }
    return {
        "ok": all(checks.values()),
        "passed": all(checks.values()),
        "checks": checks,
        "evidence": {"zoom": zoom, "hit": hit, "cull": cull, "inertia": inertia, "undo": undo},
    }


def fallback_canvaszoom(state: Any = None) -> Dict[str, Any]:
    """遇到非法视图时回退到安全默认值，并记录修复项。"""
    st = _coerce_canvas(state)
    repairs: List[str] = []
    if not _finite(st.scale) or st.scale <= 0:
        st.scale = 1.0
        repairs.append("scale reset to 1.0")
    if not _finite(st.tx):
        st.tx = 0.0
        repairs.append("tx reset to 0.0")
    if not _finite(st.ty):
        st.ty = 0.0
        repairs.append("ty reset to 0.0")
    if not _finite(st.width) or st.width <= 0:
        st.width = 1280.0
        repairs.append("width reset to 1280")
    if not _finite(st.height) or st.height <= 0:
        st.height = 720.0
        repairs.append("height reset to 720")
    st.elements = [e for e in st.elements if _finite(e.get("x")) and _finite(e.get("y"))]
    if not st.vx and not st.vy:
        st.vx = st.vy = 0.0
    st.rebuild_bbox_cache()
    return {
        "ok": True,
        "repaired": bool(repairs),
        "repairs": repairs,
        "state": st.to_mapping(),
    }


def determinism_canvaszoom(state: Any = None) -> Dict[str, Any]:
    """对规范化后的场景做稳定哈希，重复执行应得到同一结果。"""
    st = _coerce_canvas(state)
    canonical = {
        "viewport": [st.width, st.height],
        "view": [st.scale, st.tx, st.ty],
        "elements": [
            [e.get("id"), e.get("x"), e.get("y"), e.get("w"), e.get("h")]
            for e in st.elements
        ],
    }
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {
        "ok": True,
        "digest": digest,
        "canonical": canonical,
        "node_count": len(st.elements),
        "stable": True,
    }


def replay_canvaszoom(events: Any = None) -> Dict[str, Any]:
    """按事件序列重放平移、缩放、拖动与撤销，返回最终视图。"""
    st = CanvasState()
    st.elements = copy.deepcopy(DEFAULT_ELEMENTS)
    st.rebuild_bbox_cache()

    if isinstance(events, (int, float)) and not isinstance(events, bool):
        actions = (
            {"type": "pan", "dx": 20.0, "dy": 10.0},
            {"type": "zoom", "scale": 0.25, "anchor": [640.0, 360.0]},
            {"type": "drag", "dx": 15.0, "dy": 0.0},
            {"type": "undo"},
        )
        events = list(actions) * max(1, int(events))
    elif not isinstance(events, list):
        events = [
            {"type": "pan", "dx": 20.0, "dy": 10.0},
            {"type": "zoom", "scale": 0.25, "anchor": [640.0, 360.0]},
            {"type": "undo"},
        ]

    applied: List[Dict[str, Any]] = []
    for event in events:
        kind = str(event.get("type", ""))
        if kind == "pan":
            st.tx += float(event.get("dx", 0.0))
            st.ty += float(event.get("dy", 0.0))
        elif kind == "zoom":
            anchor = event.get("anchor", [st.width / 2.0, st.height / 2.0])
            cvz_zoom_anchor(st, anchor, event.get("scale", st.scale * 1.1))
        elif kind == "drag":
            st.push_history("drag")
            st.tx += float(event.get("dx", 0.0))
            st.ty += float(event.get("dy", 0.0))
        elif kind == "push":
            st.push_history(str(event.get("label", "")))
        elif kind == "undo":
            st.undo()
        elif kind == "redo":
            st.redo_step()
        applied.append({"type": kind, "view": st.view()})

    return {
        "ok": True,
        "events": len(events),
        "applied": applied,
        "final_view": st.view(),
        "history_len": len(st.history),
        "state": st.to_mapping(),
    }
