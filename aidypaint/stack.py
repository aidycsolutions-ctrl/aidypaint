"""Orden de las figuras dentro de una capa.

La capa sigue siendo una imagen, pero al lado se recuerda de qué figuras está
hecha: un ``base`` (el papel) y objetos encima, de atrás hacia delante, cada uno
con su dibujo completo aunque otro lo tape. Así se puede enviar una figura
atrás, volver a sacarla entera y distinguir dos que se tocan.

Todo es inmutable: cada cambio devuelve un ``Stack`` nuevo, y deshacer solo
guarda la referencia. Si algo cambia la imagen por otro camino (abrir, recortar,
brillo…), ``Stack.matches`` lo nota y ``peel`` la vuelve a leer desde cero.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from functools import cached_property

import cairo

from . import cutting
from .cutting import Figure, mask_surface

RGB = tuple[int, int, int]

# Más borde que esto es una foto o un degradado: no merece limpiarse píxel a píxel.
_MAX_RING = 200_000


def pixels(surface: cairo.ImageSurface) -> bytes:
    """BGRA seguido, sin relleno al final de cada fila."""
    surface.flush()
    w, h, stride = surface.get_width(), surface.get_height(), surface.get_stride()
    data = surface.get_data()
    if stride == w * 4:
        return bytes(data[: w * h * 4])
    return b"".join(bytes(data[y * stride : y * stride + w * 4]) for y in range(h))


def clone(surface: cairo.ImageSurface) -> cairo.ImageSurface:
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, surface.get_width(), surface.get_height())
    _paint(out, surface, 0, 0, cairo.OPERATOR_SOURCE)
    return out


def blank(w: int, h: int) -> cairo.ImageSurface:
    return cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)


def _paint(target: cairo.ImageSurface, source: cairo.ImageSurface, x: int, y: int, operator=cairo.OPERATOR_OVER) -> None:
    ctx = cairo.Context(target)
    ctx.set_operator(operator)
    ctx.set_source_surface(source, x, y)
    ctx.paint()


def _int(mask: bytes) -> int:
    return int.from_bytes(mask, "little")


def both(a: bytes, b: bytes) -> bytes:
    return (_int(a) & _int(b)).to_bytes(len(a), "little")


def either(a: bytes, b: bytes) -> bytes:
    return (_int(a) | _int(b)).to_bytes(len(a), "little")


def without(a: bytes, b: bytes) -> bytes:
    """Lo que está en ``a`` y no en ``b``."""
    return (_int(a) & ~_int(b)).to_bytes(len(a), "little")


def crop_mask(mask: bytes, w: int, h: int, x: int, y: int, cw: int, ch: int) -> bytes:
    """Ventana (x, y, cw, ch) de una máscara; lo que cae fuera vale 0."""
    left, right = max(0, x), min(w, x + cw)
    if left >= right:
        return bytes(cw * ch)
    before, after = bytes(left - x), bytes(x + cw - right)
    empty = bytes(cw)
    return b"".join(
        before + mask[row * w + left : row * w + right] + after if 0 <= row < h else empty
        for row in range(y, y + ch)
    )


def _grow_open(mask: bytes, w: int, h: int) -> bytes:
    """Crece 1 px sin exigir margen vacío alrededor."""
    padded = crop_mask(mask, w, h, -1, -1, w + 2, h + 2)
    return crop_mask(cutting._grow(padded, w + 2), w + 2, h + 2, 1, 1, w, h)


def _alpha(surface: cairo.ImageSurface) -> bytes:
    return pixels(surface)[3::4].translate(cutting._NONZERO)


def changed(before: cairo.ImageSurface, after: cairo.ImageSurface) -> bytes:
    """Máscara de los píxeles distintos."""
    a, b = pixels(before), pixels(after)
    diff = (_int(a) ^ _int(b)).to_bytes(len(a), "little")
    merged = 0
    for channel in range(4):
        merged |= _int(diff[channel::4].translate(cutting._NONZERO))
    return merged.to_bytes(len(a) // 4, "little")


def masked(source: cairo.ImageSurface, mask: bytes, x: int = 0, y: int = 0) -> cairo.ImageSurface:
    """Copia de ``source`` donde lo dice la máscara (del mismo tamaño)."""
    w, h = source.get_width(), source.get_height()
    out = blank(w, h)
    ctx = cairo.Context(out)
    ctx.set_source_surface(source, x, y)
    ctx.mask_surface(mask_surface(mask, w, h), 0, 0)
    return out


def _erase(surface: cairo.ImageSurface, mask: bytes) -> cairo.ImageSurface:
    out = clone(surface)
    ctx = cairo.Context(out)
    ctx.set_operator(cairo.OPERATOR_DEST_OUT)
    ctx.mask_surface(mask_surface(mask, out.get_width(), out.get_height()), 0, 0)
    return out


def _replace(
    surface: cairo.ImageSurface, source: cairo.ImageSurface, mask: bytes, x: int = 0, y: int = 0
) -> cairo.ImageSurface:
    """``surface`` con los píxeles de ``source`` donde lo dice la máscara."""
    out = _erase(surface, mask)
    ctx = cairo.Context(out)
    ctx.set_operator(cairo.OPERATOR_ADD)
    ctx.set_source_surface(source, x, y)
    ctx.mask_surface(mask_surface(mask, out.get_width(), out.get_height()), 0, 0)
    return out


def _soften(surface: cairo.ImageSurface, ink: bytes, ring: bytes, paper: RGB) -> None:
    """Devuelve la transparencia al borde suavizado, que venía mezclado con el
    papel: sin esto cada figura arrastra un halo del color del fondo."""
    if ring.count(1) > _MAX_RING:
        return
    surface.flush()
    w, h, stride = surface.get_width(), surface.get_height(), surface.get_stride()
    data = surface.get_data()
    source = pixels(surface)
    back = (paper[2], paper[1], paper[0])
    solid = without(ink, ring)
    near = sorted(
        ((dx, dy) for dx in range(-2, 3) for dy in range(-2, 3) if dx or dy),
        key=lambda d: d[0] * d[0] + d[1] * d[1],
    )
    pos = ring.find(1)
    while pos >= 0:
        y, x = divmod(pos, w)
        pixel = source[pos * 4 : pos * 4 + 4]
        delta = [pixel[c] - back[c] for c in range(3)]
        best, best_size = None, 0
        for dx, dy in near:
            nx, ny = x + dx, y + dy
            if not (0 <= nx < w and 0 <= ny < h):
                continue
            other = ny * w + nx
            if not ink[other]:
                continue
            toward = [source[other * 4 + c] - back[c] for c in range(3)]
            size = sum(v * v for v in toward)
            if solid[other] and size:
                best, best_size = toward, size
                break
            if size > best_size:
                best, best_size = toward, size
        alpha = 1.0
        if best is not None and best_size:
            alpha = sum(d * t for d, t in zip(delta, best)) / best_size
        alpha = 0.0 if alpha < 0.06 else 1.0 if alpha > 0.94 else alpha
        offset = y * stride + x * 4
        level = int(round(alpha * 255))
        for c in range(3):
            value = pixel[c] - (1.0 - alpha) * back[c]
            data[offset + c] = max(0, min(level, int(round(value))))
        data[offset + 3] = level
        pos = ring.find(1, pos + 1)
    surface.mark_dirty()


class Placed:
    """Una figura en su sitio. ``free`` es dibujo a mano o leído de la imagen:
    puede juntar varias manchas y cada una se toma por separado."""

    def __init__(self, surface: cairo.ImageSurface, x: int, y: int, *, free: bool = False) -> None:
        self.surface, self.x, self.y, self.free = surface, x, y, free
        self.w, self.h = surface.get_width(), surface.get_height()

    @classmethod
    def trimmed(cls, surface: cairo.ImageSurface, x: int = 0, y: int = 0, *, free: bool = False) -> "Placed | None":
        w, h = surface.get_width(), surface.get_height()
        box = cutting._bounds(_alpha(surface), w, h)
        if box is None:
            return None
        bx, by, bw, bh = box
        if (bx, by, bw, bh) == (0, 0, w, h):
            return cls(clone(surface), x, y, free=free)
        out = blank(bw, bh)
        _paint(out, surface, -bx, -by, cairo.OPERATOR_SOURCE)
        return cls(out, x + bx, y + by, free=free)

    @cached_property
    def ink(self) -> bytes:
        # El borde casi transparente no cuenta: uniría figuras que solo se rozan.
        table = bytes(1 if value > 40 else 0 for value in range(256))
        return pixels(self.surface)[3::4].translate(table)

    @cached_property
    def figure(self) -> Figure | None:
        """El objeto entero como una sola figura, en coordenadas del lienzo."""
        return self._globally(cutting._figure_from(self.ink, self.w, self.h))

    def _globally(self, figure: Figure | None) -> Figure | None:
        if figure is not None:
            figure.x += self.x
            figure.y += self.y
        return figure

    def hits(self, x: float, y: float) -> bool:
        px, py = int(math.floor(x)) - self.x, int(math.floor(y)) - self.y
        return 0 <= px < self.w and 0 <= py < self.h and bool(self.ink[py * self.w + px])

    def figure_at(self, x: float, y: float) -> Figure | None:
        """Figura bajo el punto, contando el hueco de las que son solo contorno."""
        if not self.free:
            return self.figure if self.figure is not None and self.figure.contains(x, y) else None
        # Un píxel de margen: un hueco pegado al borde del recorte no es fondo.
        w, h = self.w + 2, self.h + 2
        ink = crop_mask(self.ink, self.w, self.h, -1, -1, w, h)
        figure = cutting.figure_at(ink, w, h, x - self.x + 1, y - self.y + 1)
        if figure is not None:
            figure.x -= 1
            figure.y -= 1
        return self._globally(figure)

    def crossed(self, start: cutting.Point, end: cutting.Point, *, holes: bool) -> list[Figure]:
        if self.free:
            a = (start[0] - self.x, start[1] - self.y)
            b = (end[0] - self.x, end[1] - self.y)
            found = cutting.figures_crossed(self.ink, self.w, self.h, a, b, holes=holes)
            return [figure for figure in map(self._globally, found) if figure is not None]
        steps = max(1, int(math.ceil(math.hypot(end[0] - start[0], end[1] - start[1]))))
        dx, dy = (end[0] - start[0]) / steps, (end[1] - start[1]) / steps
        touched = any(self.hits(start[0] + dx * i, start[1] + dy * i) for i in range(steps + 1))
        if not touched and holes and self.figure is not None:
            touched = self.figure.contains((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
        return [self.figure] if touched and self.figure is not None else []

    def extract(self, figure: Figure) -> tuple[cairo.ImageSurface, "Placed | None"]:
        """El dibujo de ``figure`` (de su tamaño) y lo que queda del objeto sin ella."""
        content = blank(figure.w, figure.h)
        ctx = cairo.Context(content)
        ctx.set_source_surface(self.surface, self.x - figure.x, self.y - figure.y)
        if not self.free:
            ctx.paint()
            return (content, None)
        ctx.mask_surface(mask_surface(figure.solid, figure.w, figure.h), 0, 0)
        local = crop_mask(figure.solid, figure.w, figure.h, self.x - figure.x, self.y - figure.y, self.w, self.h)
        return (content, Placed.trimmed(_erase(self.surface, local), self.x, self.y, free=True))

    def joined(self, stroke: "Placed") -> "Placed":
        """Este objeto con otro dibujado encima."""
        x, y = min(self.x, stroke.x), min(self.y, stroke.y)
        w = max(self.x + self.w, stroke.x + stroke.w) - x
        h = max(self.y + self.h, stroke.y + stroke.h) - y
        out = blank(w, h)
        _paint(out, self.surface, self.x - x, self.y - y)
        _paint(out, stroke.surface, stroke.x - x, stroke.y - y)
        return Placed(out, x, y, free=self.free)

    def on_canvas(self, mask: bytes, w: int, h: int) -> bytes:
        """Una máscara de este objeto llevada al tamaño del lienzo."""
        return crop_mask(mask, self.w, self.h, -self.x, -self.y, w, h)

    def solid_on_canvas(self, w: int, h: int) -> bytes:
        figure = self.figure
        if figure is None:
            return bytes(w * h)
        return crop_mask(figure.solid, figure.w, figure.h, -figure.x, -figure.y, w, h)

    def meets(self, other: "Placed") -> bool:
        return (
            self.x < other.x + other.w
            and other.x < self.x + self.w
            and self.y < other.y + other.h
            and other.y < self.y + self.h
        )


class Stack:
    def __init__(self, base: cairo.ImageSurface, objects: Iterable[Placed] = ()) -> None:
        self.base, self.objects = base, tuple(objects)
        self.w, self.h = base.get_width(), base.get_height()

    @cached_property
    def paper(self) -> RGB | None:
        return cutting.layer_background(self.base)

    @property
    def is_photo(self) -> bool:
        """El fondo es una imagen llena, sin papel del que separar figuras."""
        return self.paper is None and b"\0" not in _alpha(self.base)

    # ── Dibujar ──────────────────────────────────────────────────────────

    def render(self) -> cairo.ImageSurface:
        return self.below(len(self.objects))

    def below(self, level: int) -> cairo.ImageSurface:
        """El papel y los objetos que quedan detrás de ``level``."""
        out = clone(self.base)
        self._stamp(out, self.objects[:level])
        return out

    def above(self, level: int) -> cairo.ImageSurface:
        """Solo los objetos por delante de ``level``."""
        out = blank(self.w, self.h)
        self._stamp(out, self.objects[level:])
        return out

    @staticmethod
    def _stamp(out: cairo.ImageSurface, objects: Iterable[Placed]) -> None:
        ctx = cairo.Context(out)
        for item in objects:
            ctx.set_source_surface(item.surface, item.x, item.y)
            ctx.paint()

    def matches(self, surface: cairo.ImageSurface) -> bool:
        if (surface.get_width(), surface.get_height()) != (self.w, self.h):
            return False
        return pixels(self.render()) == pixels(surface)

    # ── Cambiar ──────────────────────────────────────────────────────────

    def with_objects(self, objects: Iterable[Placed]) -> "Stack":
        return Stack(self.base, objects)

    def insert(self, level: int, *items: Placed) -> "Stack":
        return self.with_objects(self.objects[:level] + items + self.objects[level:])

    def replace(self, index: int, *items: Placed) -> "Stack":
        return self.with_objects(self.objects[:index] + items + self.objects[index + 1 :])

    def lift_photo(self) -> "Stack":
        """Convierte la foto de fondo en un objeto más."""
        return Stack(blank(self.w, self.h), (Placed(self.base, 0, 0), *self.objects))

    def drawn(self, stroke: Placed) -> "Stack":
        """Un trazo a mano: se une a la figura sobre la que está, si es una sola."""
        amount = stroke.ink.count(1)
        for index in range(len(self.objects) - 1, -1, -1):
            item = self.objects[index]
            if not item.meets(stroke):
                continue
            solid = crop_mask(
                item.solid_on_canvas(self.w, self.h), self.w, self.h, stroke.x, stroke.y, stroke.w, stroke.h
            )
            if amount and both(solid, stroke.ink).count(1) * 2 >= amount:
                return self.replace(index, item.joined(stroke))
            if both(solid, stroke.ink).count(1):
                break  # toca esta, pero casi todo queda fuera: es otra cosa
        if self.objects and self.objects[-1].free:
            return self.replace(len(self.objects) - 1, self.objects[-1].joined(stroke))
        return self.insert(len(self.objects), Placed(stroke.surface, stroke.x, stroke.y, free=True))

    def erased(self, mask: bytes, surface: cairo.ImageSurface) -> "Stack":
        """En ``mask`` la capa pasa a ser ``surface`` y ya no hay nada debajo."""
        objects = []
        for item in self.objects:
            local = crop_mask(mask, self.w, self.h, item.x, item.y, item.w, item.h)
            if 1 not in local:
                objects.append(item)
                continue
            rest = Placed.trimmed(_erase(item.surface, local), item.x, item.y, free=item.free)
            if rest is not None and 1 in rest.ink:
                objects.append(rest)
        return Stack(_replace(self.base, surface, mask), objects)

    def filled(self, mask: bytes, surface: cairo.ImageSurface) -> "Stack":
        """Cubo de pintura: cada parte del color queda en la figura que la recibe."""
        w, h = self.w, self.h
        objects = list(self.objects)
        rest = mask
        for index in range(len(objects) - 1, -1, -1):
            item = objects[index]
            mine = both(rest, item.on_canvas(item.ink, w, h))
            if 1 in mine:
                local = crop_mask(mine, w, h, item.x, item.y, item.w, item.h)
                objects[index] = Placed(
                    _replace(item.surface, surface, local, -item.x, -item.y), item.x, item.y, free=item.free
                )
                rest = without(rest, mine)
        for index in range(len(objects) - 1, -1, -1):
            item = objects[index]
            mine = both(rest, item.solid_on_canvas(w, h)) if 1 in rest else b""
            if 1 not in mine:
                continue
            # Dentro de un contorno: el color va por debajo de la línea y se mete
            # un poco bajo ella, para que no quede un hilo claro entre los dos.
            wide = both(_grow_open(_grow_open(mine, w, h), w, h), item.solid_on_canvas(w, h))
            color = _color_in(surface, mine)
            paint = blank(item.w, item.h)
            ctx = cairo.Context(paint)
            ctx.set_source_rgba(*color)
            local = crop_mask(wide, w, h, item.x, item.y, item.w, item.h)
            ctx.mask_surface(mask_surface(local, item.w, item.h), 0, 0)
            _paint(paint, item.surface, 0, 0)
            objects[index] = Placed(paint, item.x, item.y, free=item.free)
            rest = without(rest, mine)
        if 1 not in rest:
            return self.with_objects(objects)
        # El papel: también detrás de las figuras, para que al moverlas no asome
        # el color de antes.
        covered = bytes(w * h)
        for item in objects:
            covered = either(covered, _grow_open(item.on_canvas(item.ink, w, h), w, h))
        around = cutting._figure_from(rest, w, h)
        wide = _grow_open(_grow_open(rest, w, h), w, h)
        if around is not None:
            wide = either(wide, crop_mask(around.solid, around.w, around.h, -around.x, -around.y, w, h))
        base = _replace(self.base, surface, rest)
        ctx = cairo.Context(base)
        ctx.set_source_rgba(*_color_in(surface, rest))
        ctx.mask_surface(mask_surface(without(both(wide, covered), rest), w, h), 0, 0)
        return Stack(base, objects)


def _color_in(surface: cairo.ImageSurface, mask: bytes) -> tuple[float, float, float, float]:
    y, x = divmod(mask.find(1), surface.get_width())
    surface.flush()
    offset = y * surface.get_stride() + x * 4
    b, g, r, a = surface.get_data()[offset : offset + 4]
    if not a:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(1.0, r / a), min(1.0, g / a), min(1.0, b / a), a / 255.0)


def peel(surface: cairo.ImageSurface) -> Stack:
    """Lee una imagen plana: el papel por un lado y todo lo dibujado por otro."""
    w, h = surface.get_width(), surface.get_height()
    paper = cutting.layer_background(surface)
    if paper is None:
        if b"\0" not in _alpha(surface):
            return Stack(clone(surface))
        drawing = Placed.trimmed(surface, free=True)
        return Stack(blank(w, h), (drawing,) if drawing else ())
    ink = cutting.ink_mask(surface, paper)
    if 1 not in ink:
        return Stack(clone(surface))
    wide = _grow_open(ink, w, h)
    ring = both(wide, _grow_open(ink.translate(cutting._INVERT), w, h))
    drawing_surface = masked(surface, wide)
    _soften(drawing_surface, ink, ring, paper)
    base = clone(surface)
    ctx = cairo.Context(base)
    ctx.set_source_rgb(*(value / 255.0 for value in paper))
    ctx.mask_surface(mask_surface(wide, w, h), 0, 0)
    drawing = Placed.trimmed(drawing_surface, free=True)
    return Stack(base, (drawing,) if drawing else ())


def detach(surface: cairo.ImageSurface, paper: RGB | None) -> tuple[Placed | None, bytes]:
    """Separa lo dibujado en un recorte del papel que lo rodea.

    Devuelve el objeto (en coordenadas del recorte) y la máscara del papel
    sobrante. El interior claro de las figuras se queda con ellas.
    """
    w, h = surface.get_width(), surface.get_height()
    if paper is None:
        return (Placed.trimmed(surface), bytes(w * h))
    ink = cutting.ink_mask(surface, paper)
    figure = cutting._figure_from(ink, w, h)
    if figure is None:
        return (None, _alpha(surface))
    solid = crop_mask(figure.solid, figure.w, figure.h, -figure.x, -figure.y, w, h)
    outside = solid.translate(cutting._INVERT)
    ring = both(solid, _grow_open(_grow_open(outside, w, h), w, h))
    out = masked(surface, solid)
    _soften(out, ink, ring, paper)
    return (Placed.trimmed(out), both(outside, _alpha(surface)))
