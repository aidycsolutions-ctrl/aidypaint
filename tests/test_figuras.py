"""Tomar, girar y ordenar figuras."""

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cairo  # noqa: E402

from aidypaint import stack as stacks  # noqa: E402
from aidypaint.canvas import CanvasModel, PaintColor, Selection, Tool, _read_pixel  # noqa: E402

RED, BLUE, SKY = "#ED1C24", "#3F48CC", "#99D9EA"
WHITE = (255, 255, 255, 255)


def rgb(value):
    c = PaintColor.from_hex(value)
    return (round(c.r * 255), round(c.g * 255), round(c.b * 255), 255)


def drag(m, tool, x0, y0, x1, y1, *, color=None, filled=True, shift=False):
    m.tool = tool
    m.filled_shapes = filled
    if color:
        m.color = PaintColor.from_hex(color)
    m.begin_stroke(x0, y0)
    m.continue_stroke((x0 + x1) / 2, (y0 + y1) / 2, shift=shift)
    m.continue_stroke(x1, y1, shift=shift)
    m.end_stroke(x1, y1)


def click(m, x, y, tool=Tool.SELECT):
    m.tool = tool
    m.begin_stroke(x, y)
    m.end_stroke(x, y)


def seen(m, x, y):
    return _read_pixel(m.composite(), x, y)


def two(m=None):
    """Rojo debajo, azul encima, con el solape en (150..200, 150..200)."""
    m = m or CanvasModel(400, 300)
    m.brush_size = 4
    drag(m, Tool.RECT, 100, 100, 200, 200, color=RED)
    drag(m, Tool.RECT, 150, 150, 250, 250, color=BLUE)
    return m


class FiguresTest(unittest.TestCase):
    def test_click_takes_only_that_figure_even_when_touching(self):
        m = two()
        click(m, 230, 230)
        self.assertTrue(m.selection.figure)
        m.nudge_selection(100, 0)
        self.assertEqual(seen(m, 175, 175), rgb(RED))
        self.assertEqual(seen(m, 230, 230), WHITE)

    def test_send_back_and_forward_loses_nothing(self):
        for back, front in (("back", "front"), ("backward", "forward")):
            m = two()
            click(m, 230, 230)
            self.assertTrue(m.reorder_selection(back))
            self.assertEqual(seen(m, 175, 175), rgb(RED))  # ya se ve sin soltarla
            m.clear_selection()
            self.assertEqual(_read_pixel(m.surface, 175, 175), rgb(RED))
            self.assertEqual(_read_pixel(m.surface, 230, 230), rgb(BLUE))
            click(m, 230, 230)
            self.assertTrue(m.reorder_selection(front))
            m.clear_selection()
            self.assertEqual(_read_pixel(m.surface, 175, 175), rgb(BLUE))

    def test_figure_keeps_its_place_when_moved(self):
        m = two()
        click(m, 110, 110)
        m.nudge_selection(20, 20)
        self.assertEqual(seen(m, 175, 175), rgb(BLUE))
        m.clear_selection()
        self.assertEqual(_read_pixel(m.surface, 175, 175), rgb(BLUE))

    def test_order_can_be_undone_and_redone(self):
        m = two()
        click(m, 230, 230)
        m.reorder_selection("back")
        m.clear_selection()
        m.undo()
        self.assertEqual(_read_pixel(m.surface, 175, 175), rgb(BLUE))
        m.redo()
        self.assertEqual(_read_pixel(m.surface, 175, 175), rgb(RED))
        click(m, 110, 110)
        m.nudge_selection(-90, 0)
        self.assertEqual(seen(m, 175, 175), rgb(BLUE))

    def test_flat_image_separates_what_does_not_touch(self):
        m = CanvasModel(400, 300)
        ctx = cairo.Context(m.surface)
        ctx.set_source_rgb(1, 0, 0)
        ctx.arc(100, 100, 40, 0, 7)
        ctx.fill()
        ctx.set_source_rgb(0, 0, 1)
        ctx.arc(250, 100, 40, 0, 7)
        ctx.fill()
        click(m, 100, 100)
        m.nudge_selection(120, 0)
        self.assertTrue(m.reorder_selection("back"))
        m.clear_selection()
        self.assertEqual(_read_pixel(m.surface, 230, 100), (0, 0, 255, 255))
        # Sin halo claro: junto al borde azul, sobre rojo, no queda nada blanquecino.
        for x in range(205, 216):
            r, g, b, _a = _read_pixel(m.surface, x, 100)
            self.assertLess(g, 60, x)

    def test_recolor_belongs_to_the_figure(self):
        m = two()
        m.tool = Tool.FILL
        m.color = PaintColor.from_hex("#22B14C")
        m.begin_stroke(230, 230)
        click(m, 230, 230)
        m.nudge_selection(100, 0)
        self.assertEqual(seen(m, 330, 230), rgb("#22B14C"))
        self.assertEqual(seen(m, 175, 175), rgb(RED))

    def test_filled_outline_moves_with_its_color(self):
        m = CanvasModel(400, 300)
        drag(m, Tool.ELLIPSE, 100, 100, 200, 200, color="#000000", filled=False)
        m.tool = Tool.FILL
        m.color = PaintColor.from_hex(RED)
        m.begin_stroke(150, 150)
        self.assertEqual(_read_pixel(m.surface, 150, 150), rgb(RED))
        click(m, 150, 150)
        m.nudge_selection(120, 0)
        self.assertEqual(seen(m, 270, 150), rgb(RED))
        self.assertEqual(seen(m, 150, 150), WHITE)

    def test_filled_background_shows_when_figure_leaves(self):
        m = two()
        m.tool = Tool.FILL
        m.color = PaintColor.from_hex(SKY)
        m.begin_stroke(5, 5)
        click(m, 110, 110)
        m.nudge_selection(0, -90)
        m.clear_selection()
        self.assertEqual(_read_pixel(m.surface, 120, 160), rgb(SKY))

    def test_eraser_also_erases_what_is_hidden(self):
        m = two()
        m.brush_size = 10
        drag(m, Tool.ERASER, 175, 160, 175, 190)
        click(m, 230, 230)
        m.nudge_selection(120, 0)
        self.assertEqual(seen(m, 175, 175), WHITE)
        self.assertEqual(seen(m, 160, 160), rgb(RED))

    def test_brush_detail_travels_with_its_figure(self):
        m = two()
        m.brush_size = 6
        drag(m, Tool.BRUSH, 210, 230, 230, 230, color="#000000")
        click(m, 240, 200)
        m.nudge_selection(0, -100)
        self.assertEqual(seen(m, 220, 130), rgb("#000000"))
        self.assertEqual(seen(m, 220, 230), WHITE)

    def test_rectangle_moves_several_as_a_group(self):
        m = two()
        m.selection = Selection(80, 80, 190, 190)
        m.tool = Tool.SELECT
        m.nudge_selection(100, 0)
        m.clear_selection()
        click(m, 210, 110)
        m.nudge_selection(0, -70)
        self.assertEqual(seen(m, 330, 160), rgb(BLUE))

    def test_delete_floating_does_not_touch_neighbours(self):
        m = two()
        click(m, 230, 230)
        self.assertTrue(m.delete_selection())
        self.assertEqual(_read_pixel(m.surface, 175, 175), rgb(RED))
        self.assertEqual(_read_pixel(m.surface, 230, 230), WHITE)

    def test_saving_keeps_the_figure_selectable(self):
        m = two()
        click(m, 230, 230)
        m.export_flat_surface()
        m.nudge_selection(100, 0)
        self.assertEqual(seen(m, 175, 175), rgb(RED))

    def test_order_without_selection_explains(self):
        m = two()
        self.assertFalse(m.reorder_selection("back"))
        self.assertTrue(m.cut_message)

    def test_order_works_on_transparent_layer(self):
        m = CanvasModel(400, 300)
        m.add_layer()
        two(m)
        click(m, 230, 230)
        m.reorder_selection("back")
        m.clear_selection()
        self.assertEqual(_read_pixel(m.surface, 175, 175), rgb(RED))
        self.assertEqual(_read_pixel(m.surface, 10, 10)[3], 0)

    def test_quarter_turns_are_exact(self):
        m = two()
        click(m, 230, 230)
        before = stacks.pixels(m.selection.floating)
        for _ in range(4):
            m.rotate_selection(90)
        self.assertEqual(stacks.pixels(m.selection.floating), before)

    def test_many_small_turns_do_not_blur_or_grow(self):
        m = two()
        click(m, 230, 230)
        size = (m.selection.w, m.selection.h)
        before = stacks.pixels(m.selection.floating)
        for _ in range(36):
            m.rotate_selection(10)
        self.assertEqual((m.selection.w, m.selection.h), size)
        self.assertEqual(stacks.pixels(m.selection.floating), before)

    def test_drag_handle_rotates_around_center(self):
        m = CanvasModel(400, 300)
        drag(m, Tool.RECT, 150, 130, 250, 160, color=RED)
        click(m, 200, 145)
        cx, cy = m.selection.x + m.selection.w / 2, m.selection.y + m.selection.h / 2
        hx, hy = m.selection.rotate_handle(m.pointer_slop)
        m.begin_stroke(hx, hy)
        m.continue_stroke(cx + 80, cy + 3, shift=True)
        m.end_stroke(cx + 80, cy + 3)
        self.assertEqual(m.selection.angle, 90)
        self.assertGreater(m.selection.h, m.selection.w)
        self.assertAlmostEqual(m.selection.x + m.selection.w / 2, cx, delta=1)
        self.assertAlmostEqual(m.selection.y + m.selection.h / 2, cy, delta=1)

    def test_rotated_rectangle_selection_leaves_no_white_sheet(self):
        m = two()
        m.selection = Selection(140, 210, 130, 60)  # parte de la azul, con papel
        m.tool = Tool.SELECT
        m.rotate_selection(45)
        self.assertEqual(_read_pixel(m.selection.floating, 0, 0)[3], 0)

    def test_image_always_equals_its_figures(self):
        """Pase lo que pase, la capa y sus figuras dicen lo mismo."""
        rng = random.Random(7)
        m = CanvasModel(240, 180)
        colors = (RED, BLUE, SKY, "#000000", "#FFF200")

        def spot():
            return (rng.randrange(-5, 245), rng.randrange(-5, 185))

        for step in range(250):
            action = rng.choice(
                ("shape", "shape", "brush", "erase", "fill", "click", "click", "move", "turn", "order", "order",
                 "rect", "cut", "divide", "undo", "redo", "delete", "size", "perforate", "layer")
            )
            m.brush_size = rng.choice((2, 6, 12))
            if action == "shape":
                tool = rng.choice((Tool.RECT, Tool.ELLIPSE, Tool.TRIANGLE, Tool.LINE))
                drag(m, tool, *spot(), *spot(), color=rng.choice(colors), filled=rng.random() < 0.5)
            elif action == "brush":
                drag(m, Tool.BRUSH, *spot(), *spot(), color=rng.choice(colors))
            elif action == "erase":
                drag(m, Tool.ERASER, *spot(), *spot())
            elif action == "fill":
                m.color = PaintColor.from_hex(rng.choice(colors))
                m.tool = Tool.FILL
                m.begin_stroke(*spot())
            elif action == "click":
                click(m, *spot())
            elif action == "move":
                m.nudge_selection(rng.randrange(-40, 40), rng.randrange(-40, 40))
            elif action == "turn":
                m.rotate_selection(rng.choice((90, 30, -45)))
            elif action == "order":
                m.reorder_selection(rng.choice(("back", "backward", "forward", "front")))
            elif action == "rect":
                drag(m, Tool.SELECT, *spot(), *spot())
            elif action == "cut":
                drag(m, Tool.CUT, *spot(), *spot())
            elif action == "divide":
                m.divide_slices(rng.randrange(2, 6))
            elif action == "undo":
                m.undo()
            elif action == "redo":
                m.redo()
            elif action == "delete":
                m.delete_selection()
            elif action == "size":
                m.scale_selection(rng.choice((0.7, 1.2)))
            elif action == "perforate":
                m.perforate_selection()
            elif action == "layer" and len(m.layers) < 3:
                m.add_layer()
            m.paint_to_context(cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 240, 180)))
            layer = m.active_layer
            with self.subTest(step=step, action=action):
                self.assertTrue(layer.stack is None or layer.stack.matches(layer.surface))


if __name__ == "__main__":
    unittest.main()
