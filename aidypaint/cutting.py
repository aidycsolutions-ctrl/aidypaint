"""Cortes y divisiones: encontrar una figura en la capa y partirla en piezas.

El lienzo es de píxeles, así que una «figura» es una mancha de tinta conectada
(con sus huecos incluidos) sobre el fondo. Aquí solo hay geometría y máscaras;
``CanvasModel`` decide qué se corta y dónde quedan las piezas.

Las máscaras son ``bytes`` con 0/1 por píxel: ``find``, ``translate`` y los
enteros grandes hacen el trabajo pesado en C y no hace falta numpy.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

import cairo

Point = tuple[float, float]
Segment = tuple[Point, Point]

# Diferencia por canal que todavía cuenta como fondo (ruido de los JPEG).
BG_TOLERANCE = 16
# Separación mínima: con menos, las piezas volverían a leerse como una sola figura.
MIN_GAP = 3
MAX_GAP = 60
# Máximo de partes en cada división.
MAX_PARTS = 40
_FAR = 40000.0
_INVERT = bytes([1, 0]) + bytes(254)
_TO_ALPHA = bytes([0]) + bytes([255]) * 255
_NONZERO = bytes([0]) + bytes([1]) * 255


@dataclass
class Figure:
    """Figura recortada de una capa. ``x``/``y`` pueden quedar 1 px fuera del lienzo."""

    x: int
    y: int
    w: int
    h: int
    solid: bytes  # tinta + huecos interiores
    ink: bytes  # solo la tinta

    def contains(self, px: float, py: float) -> bool:
        cx, cy = int(math.floor(px)) - self.x, int(math.floor(py)) - self.y
        return 0 <= cx < self.w and 0 <= cy < self.h and bool(self.solid[cy * self.w + cx])

    @property
    def hollow(self) -> bool:
        """Dibujada solo con contorno: más hueco que tinta."""
        return self.ink.count(1) * 2 < self.solid.count(1)


@dataclass
class Piece:
    polygon: list[Point]
    dx: int = 0
    dy: int = 0


@dataclass
class CutPlan:
    pieces: list[Piece]
    lines: list[Segment] = field(default_factory=list)


# ── Máscaras ─────────────────────────────────────────────────────────────


def layer_background(surface: cairo.ImageSurface) -> tuple[int, int, int] | None:
    """Color de fondo (r, g, b) según el borde de la capa; None si es transparente
    o si el borde no tiene un color dominante (una foto)."""
    w, h, stride = surface.get_width(), surface.get_height(), surface.get_stride()
    surface.flush()
    data = surface.get_data()
    counts: Counter[bytes] = Counter()
    for y in {0, h - 1}:
        row = bytes(data[y * stride : y * stride + w * 4])
        counts.update(row[i : i + 4] for i in range(0, len(row), 4))
    for y in range(h):
        base = y * stride
        counts[bytes(data[base : base + 4])] += 1
        counts[bytes(data[base + w * 4 - 4 : base + w * 4])] += 1
    opaque = {pixel: n for pixel, n in counts.items() if pixel[3] == 255}
    if not opaque:
        return None
    pixel, amount = max(opaque.items(), key=lambda item: item[1])
    # Lo transparente no vota: puede ser el hueco que dejó mover una pieza.
    if amount * 5 < sum(opaque.values()) * 2 or amount * 10 < sum(counts.values()):
        return None
    return (pixel[2], pixel[1], pixel[0])


def ink_mask(surface: cairo.ImageSurface, background: tuple[int, int, int] | None) -> bytes:
    """1 donde hay dibujo, 0 donde se ve el fondo o es transparente."""
    w, h = surface.get_width(), surface.get_height()

    def channels(source: cairo.ImageSurface) -> bytes:
        source.flush()
        stride, data = source.get_stride(), source.get_data()
        if stride == w * 4:
            return bytes(data[: w * h * 4])
        return b"".join(bytes(data[y * stride : y * stride + w * 4]) for y in range(h))

    alpha = channels(surface)[3::4].translate(_NONZERO)
    if background is None:
        return alpha
    diff = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    ctx = cairo.Context(diff)
    ctx.set_source_surface(surface, 0, 0)
    ctx.paint()
    ctx.set_operator(cairo.OPERATOR_DIFFERENCE)
    ctx.set_source_rgb(*(value / 255.0 for value in background))
    ctx.paint()
    raw = channels(diff)
    table = bytes(1 if value > BG_TOLERANCE else 0 for value in range(256))
    merged = 0
    for channel in range(3):
        merged |= int.from_bytes(raw[channel::4].translate(table), "little")
    merged &= int.from_bytes(alpha, "little")
    return merged.to_bytes(w * h, "little")


def _flood(mask: bytes, w: int, h: int, x: int, y: int, *, diagonal: bool) -> bytearray:
    """Región conectada de ``mask`` con el mismo valor que (x, y)."""
    out = bytearray(w * h)
    value = mask[y * w + x]
    same, other = bytes([value]), bytes([1 - value])
    reach = 1 if diagonal else 0
    stack = [(x, y)]
    while stack:
        cx, cy = stack.pop()
        row = cy * w
        pos = row + cx
        if out[pos]:
            continue
        start = mask.rfind(other, row, pos) + 1 or row
        end = mask.find(other, pos, row + w)
        if end < 0:
            end = row + w
        out[start:end] = b"\1" * (end - start)
        for ny in (cy - 1, cy + 1):
            if not 0 <= ny < h:
                continue
            nrow = ny * w
            pos = max(nrow, start - row + nrow - reach)
            limit = min(nrow + w, end - row + nrow + reach)
            while True:
                pos = mask.find(same, pos, limit)
                if pos < 0:
                    break
                if not out[pos]:
                    stack.append((pos - nrow, ny))
                pos = mask.find(other, pos, limit)
                if pos < 0:
                    break
    return out


def _bounds(mask: bytes, w: int, h: int) -> tuple[int, int, int, int] | None:
    first, last = mask.find(1), mask.rfind(1)
    if first < 0:
        return None
    top, bottom = first // w, last // w
    left, right = w, -1
    for y in range(top, bottom + 1):
        a = mask.find(1, y * w, (y + 1) * w)
        if a < 0:
            continue
        left = min(left, a - y * w)
        right = max(right, mask.rfind(1, y * w, (y + 1) * w) - y * w)
    return (left, top, right - left + 1, bottom - top + 1)


def _grow(mask: bytes, w: int) -> bytes:
    """Un píxel más por lado, para llevarse el borde suavizado de la tinta.
    La máscara trae un margen vacío de 1 px, así que nada salta de fila."""
    size = len(mask)
    bits = int.from_bytes(mask, "little")
    bits |= (bits << 8) | (bits >> 8)
    bits |= (bits << (8 * w)) | (bits >> (8 * w))
    return (bits & ((1 << (8 * size)) - 1)).to_bytes(size, "little")


def _figure_from(ink: bytes, w: int, h: int) -> Figure | None:
    """Encierra la tinta de ``ink`` en una figura con sus huecos rellenos."""
    box = _bounds(ink, w, h)
    if box is None:
        return None
    bx, by, bw, bh = box
    # Dos píxeles de margen: uno para rodear la figura y otro para crecerla.
    pw, ph = bw + 4, bh + 4
    side = bytes(2)
    blank = bytes(pw)
    rows = [blank, blank]
    for y in range(by, by + bh):
        rows.append(side + bytes(ink[y * w + bx : y * w + bx + bw]) + side)
    rows += [blank, blank]
    padded = b"".join(rows)
    solid = bytes(_flood(padded, pw, ph, 0, 0, diagonal=False)).translate(_INVERT)
    return Figure(bx - 2, by - 2, pw, ph, _grow(solid, pw), _grow(padded, pw))


def figure_at(ink: bytes, w: int, h: int, x: float, y: float) -> Figure | None:
    """La figura bajo el punto; dentro de un hueco, la que lo encierra."""
    px, py = int(math.floor(x)), int(math.floor(y))
    if not (0 <= px < w and 0 <= py < h):
        return None
    if not ink[py * w + px]:
        hole = _flood(ink, w, h, px, py, diagonal=False)
        box = _bounds(hole, w, h)
        assert box is not None
        bx, by, bw, bh = box
        if bx == 0 or by == 0 or bx + bw == w or by + bh == h:
            return None  # es el fondo
        # Sobre el píxel más alto del hueco está siempre su contorno exterior.
        py = by - 1
        px = hole.find(1) - by * w
    return _figure_from(_flood(ink, w, h, px, py, diagonal=True), w, h)


def figures_crossed(ink: bytes, w: int, h: int, start: Point, end: Point) -> list[Figure]:
    """Figuras que toca el trazo de corte, sin repetir."""
    found: list[Figure] = []
    steps = max(1, int(math.ceil(math.hypot(end[0] - start[0], end[1] - start[1]))))
    for index in range(steps + 1):
        t = index / steps
        x = start[0] + (end[0] - start[0]) * t
        y = start[1] + (end[1] - start[1]) * t
        px, py = int(math.floor(x)), int(math.floor(y))
        if not (0 <= px < w and 0 <= py < h) or not ink[py * w + px]:
            continue
        if any(figure.contains(x, y) for figure in found):
            continue
        figure = figure_at(ink, w, h, x, y)
        if figure is not None:
            # Una figura mayor puede contener otra ya encontrada (venir de dentro).
            found = [old for old in found if not figure.contains(old.x + old.w / 2, old.y + old.h / 2)]
            found.append(figure)
    if not found:
        # Trazo entero dentro del hueco de una figura de solo contorno.
        figure = figure_at(ink, w, h, (start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
        if figure is not None:
            found.append(figure)
    return found


def figure_from_region(
    surface: cairo.ImageSurface, x: int, y: int, background: tuple[int, int, int] | None
) -> Figure | None:
    """Todo lo dibujado en ``surface`` como una sola figura colocada en (x, y)."""
    w, h = surface.get_width(), surface.get_height()
    figure = _figure_from(ink_mask(surface, background), w, h)
    if figure is not None:
        figure.x += x
        figure.y += y
    return figure


def mask_surface(mask: bytes, w: int, h: int) -> cairo.ImageSurface:
    out = cairo.ImageSurface(cairo.FORMAT_A8, w, h)
    stride, data = out.get_stride(), out.get_data()
    alpha = mask.translate(_TO_ALPHA)
    for y in range(h):
        data[y * stride : y * stride + w] = alpha[y * w : (y + 1) * w]
    out.mark_dirty()
    return out


def outline_style(figure: Figure, content: cairo.ImageSurface) -> tuple[tuple[float, float, float, float], float]:
    """Color y grosor del contorno, para cerrar las piezas con la misma línea."""
    content.flush()
    stride, data = content.get_stride(), content.get_data()
    colors: Counter[bytes] = Counter()
    runs: list[int] = []
    for y in range(0, figure.h, max(1, figure.h // 200)):
        base = y * figure.w
        start = figure.ink.find(1, base, base + figure.w)
        if start < 0:
            continue
        end = figure.ink.find(0, start, base + figure.w)
        end = base + figure.w if end < 0 else end
        runs.append(max(1, end - start - 2))  # sin el píxel crecido a cada lado
        middle = (start + end) // 2 - base
        colors[bytes(data[y * stride + middle * 4 : y * stride + middle * 4 + 4])] += 1
    if not runs:
        return ((0.0, 0.0, 0.0, 1.0), 2.0)
    b, g, r, a = colors.most_common(1)[0][0]
    alpha = max(1, a)
    width = float(min(64, sorted(runs)[len(runs) // 4]))  # las filas casi horizontales miden de más
    return ((min(1.0, r / alpha), min(1.0, g / alpha), min(1.0, b / alpha), a / 255.0), width)


# ── Planes de corte (coordenadas del lienzo) ─────────────────────────────


def plan_line(start: Point, end: Point, gap: int) -> CutPlan:
    """Dos mitades a cada lado de la recta que pasa por el trazo."""
    length = math.hypot(end[0] - start[0], end[1] - start[1]) or 1.0
    ux, uy = (end[0] - start[0]) / length, (end[1] - start[1]) / length
    nx, ny = -uy, ux
    a = (start[0] - ux * _FAR, start[1] - uy * _FAR)
    b = (start[0] + ux * _FAR, start[1] + uy * _FAR)
    total = (int(round(nx * gap)), int(round(ny * gap)))
    plus = (total[0] // 2, total[1] // 2)
    minus = (plus[0] - total[0], plus[1] - total[1])

    def side(sign: float, move: tuple[int, int]) -> Piece:
        ox, oy = nx * _FAR * sign, ny * _FAR * sign
        return Piece([a, b, (b[0] + ox, b[1] + oy), (a[0] + ox, a[1] + oy)], *move)

    return CutPlan([side(1.0, plus), side(-1.0, minus)], [(a, b)])


def plan_grid(box: tuple[float, float, float, float], cols: int, rows: int, gap: int) -> CutPlan:
    x, y, w, h = box
    xs = [round(x + w * i / cols) for i in range(cols + 1)]
    ys = [round(y + h * i / rows) for i in range(rows + 1)]
    lines: list[Segment] = [((cx, y - _FAR), (cx, y + _FAR)) for cx in xs[1:-1]]
    lines += [((x - _FAR, cy), (x + _FAR, cy)) for cy in ys[1:-1]]
    # Las celdas de afuera se alargan para no perder el borde de la figura.
    xs[0], xs[-1] = xs[0] - 8, xs[-1] + 8
    ys[0], ys[-1] = ys[0] - 8, ys[-1] + 8
    ox, oy = (cols - 1) * gap // 2, (rows - 1) * gap // 2
    pieces = [
        Piece(
            [(xs[c], ys[r]), (xs[c + 1], ys[r]), (xs[c + 1], ys[r + 1]), (xs[c], ys[r + 1])],
            c * gap - ox,
            r * gap - oy,
        )
        for r in range(rows)
        for c in range(cols)
    ]
    return CutPlan(pieces, lines)


def plan_slices(box: tuple[float, float, float, float], count: int, gap: int) -> CutPlan:
    """Porciones de pizza desde el centro; la primera empieza arriba."""
    x, y, w, h = box
    cx, cy = x + w / 2.0, y + h / 2.0
    if count == 2:
        return plan_line((cx, cy + 1), (cx, cy), gap)
    step = 2 * math.pi / count
    # Alejarse del centro lo justo para que entre vecinas quede ``gap``.
    # Con muchas porciones eso las lanzaría lejos: se juntan más.
    spread = 1.0 / (2.0 * math.sin(step / 2.0))
    # Los 2 px extra cubren el redondeo de cada pieza a píxeles enteros.
    least = (MIN_GAP + 2) * spread
    away = max(least, min(gap * spread, min(w, h) / 8.0))
    pieces, lines = [], []
    for index in range(count):
        a0 = -math.pi / 2 + index * step
        polygon: list[Point] = [(cx, cy)]
        for part in range(5):
            angle = a0 + step * part / 4
            polygon.append((cx + math.cos(angle) * _FAR, cy + math.sin(angle) * _FAR))
        middle = a0 + step / 2
        pieces.append(Piece(polygon, int(round(math.cos(middle) * away)), int(round(math.sin(middle) * away))))
        lines.append(((cx, cy), (cx + math.cos(a0) * _FAR, cy + math.sin(a0) * _FAR)))
    return CutPlan(pieces, lines)


def visible_segment(line: Segment, box: tuple[float, float, float, float]) -> Segment:
    """Acorta un corte a los alrededores de la caja: en pantalla X11 no dibuja
    trazos de decenas de miles de píxeles."""
    (x0, y0), (x1, y1) = line
    x, y, w, h = box
    length = math.hypot(x1 - x0, y1 - y0) or 1.0
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    middle = (x + w / 2.0 - x0) * ux + (y + h / 2.0 - y0) * uy
    a, b = (max(middle - w - h, min(middle + w + h, t)) for t in (0.0, length))
    return ((x0 + ux * a, y0 + uy * a), (x0 + ux * b, y0 + uy * b))


# ── Partir ───────────────────────────────────────────────────────────────


def _polygon_path(ctx: cairo.Context, polygon: list[Point], ox: float, oy: float) -> None:
    ctx.new_path()
    for px, py in polygon:
        ctx.line_to(px - ox, py - oy)
    ctx.close_path()


def _strip_lines(ctx: cairo.Context, lines: list[Segment], ox: float, oy: float, width: float) -> None:
    ctx.set_line_width(width)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    for (x0, y0), (x1, y1) in lines:
        ctx.move_to(x0 - ox, y0 - oy)
        ctx.line_to(x1 - ox, y1 - oy)
    ctx.stroke()


def split_figure(
    figure: Figure,
    content: cairo.ImageSurface,
    plan: CutPlan,
    canvas: tuple[int, int],
    gap: int,
    *,
    close: bool,
) -> list[tuple[cairo.ImageSurface, int, int]] | None:
    """Piezas (superficie, x, y) o None si el corte no divide la figura.

    ``content`` es la figura ya recortada, del tamaño de ``figure``. Si las
    piezas separadas no caben en el lienzo (una foto que lo llena), se quedan en
    su sitio y la separación se abre entre ellas para no perder los bordes.
    """
    ox, oy, w, h = figure.x, figure.y, figure.w, figure.h
    solid = mask_surface(figure.solid, w, h)

    boxes: list[tuple[Piece, tuple[int, int, int, int]]] = []
    for piece in plan.pieces:
        probe = cairo.ImageSurface(cairo.FORMAT_A8, w, h)
        ctx = cairo.Context(probe)
        _polygon_path(ctx, piece.polygon, ox, oy)
        ctx.clip()
        ctx.mask_surface(solid, 0, 0)
        probe.flush()
        stride = probe.get_stride()
        # >50 % de cobertura: un roce de medio píxel no cuenta como pieza.
        table = bytes(1 if value > 127 else 0 for value in range(256))
        flat = bytes(probe.get_data()[: stride * h]).translate(table)
        box = _bounds(flat, stride, h)
        if box is not None and flat.count(1) >= 12:
            boxes.append((piece, box))
    if len(boxes) < 2:
        return None

    left = min(ox + b[0] + p.dx for p, b in boxes)
    top = min(oy + b[1] + p.dy for p, b in boxes)
    right = max(ox + b[0] + b[2] + p.dx for p, b in boxes)
    bottom = max(oy + b[1] + b[3] + p.dy for p, b in boxes)
    # El margen de 1 px de la figura puede asomar fuera sin perder nada.
    spread = right - left <= canvas[0] + 2 and bottom - top <= canvas[1] + 2
    shift_x = max(0, -1 - left) - max(0, right - canvas[0] - 1) if spread else 0
    shift_y = max(0, -1 - top) - max(0, bottom - canvas[1] - 1) if spread else 0

    base = content
    if close or not spread:
        base = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        ctx = cairo.Context(base)
        ctx.set_source_surface(content, 0, 0)
        ctx.paint()
        carve = 0.0 if spread else float(gap)
        if close:
            color, width = outline_style(figure, content)
            ctx.push_group()
            ctx.set_source_rgba(*color)
            _strip_lines(ctx, plan.lines, ox, oy, 2 * width + carve)
            ctx.pop_group_to_source()
            ctx.mask_surface(solid, 0, 0)
        if carve:
            ctx.set_operator(cairo.OPERATOR_DEST_OUT)
            ctx.set_source_rgba(0, 0, 0, 1)
            _strip_lines(ctx, plan.lines, ox, oy, carve)

    out = []
    for piece, (bx, by, bw, bh) in boxes:
        # 1 px extra: el corte en diagonal tiene borde suavizado.
        bx, by, bw, bh = bx - 1, by - 1, bw + 2, bh + 2
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, bw, bh)
        ctx = cairo.Context(surface)
        _polygon_path(ctx, piece.polygon, ox + bx, oy + by)
        ctx.clip()
        ctx.set_source_surface(base, -bx, -by)
        ctx.paint()
        dx, dy = (piece.dx + shift_x, piece.dy + shift_y) if spread else (0, 0)
        out.append((surface, ox + bx + dx, oy + by + dy))
    return out
