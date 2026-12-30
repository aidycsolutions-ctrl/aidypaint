"""Cortes y divisiones. Ejecutar con: python3 -m unittest discover tests"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cairo  # noqa: E402

from aidypaint import cutting  # noqa: E402
from aidypaint.canvas import CanvasModel, PaintColor, Selection, Tool, _read_pixel  # noqa: E402

RED = PaintColor.from_hex("#ED1C24")
WHITE = (255, 255, 255, 255)


def model(width=400, height=300):
    m = CanvasModel(width, height)
    m.color = RED
    m.brush_size = 4
    return m


def drag(m, tool, x0, y0, x1, y1, *, filled=False):
    m.tool = tool
    m.filled_shapes = filled
    m.begin_stroke(x0, y0)
    m.continue_stroke(x1, y1)
    m.end_stroke(x1, y1)


def click(m, x, y):
    m.tool = Tool.CUT
    m.begin_stroke(x, y)
    m.end_stroke(x, y)


def pieces(m):
    """Cajas de las figuras separadas que hay en la capa activa."""
    w, h = m.width, m.height
    ink = bytearray(cutting.ink_mask(m.surface, cutting.layer_background(m.surface)))
    found = []
    while (pos := ink.find(1)) >= 0:
        blob = cutting._flood(bytes(ink), w, h, pos % w, pos // w, diagonal=True)
        found.append(cutting._bounds(blob, w, h))
        ink = bytearray(a & (1 - b) for a, b in zip(ink, blob))
    return sorted(found)


def pixels(m):
    m.surface.flush()
    return bytes(m.surface.get_data())


class CutTest(unittest.TestCase):
    def test_line_splits_filled_shape_and_undo_restores(self):
        m = model()
        drag(m, Tool.RECT, 100, 100, 200, 200, filled=True)
        before = pixels(m)
        drag(m, Tool.CUT, 150, 80, 150, 220)
        found = pieces(m)
        self.assertEqual(len(found), 2)
        self.assertEqual(found[1][0] - (found[0][0] + found[0][2]), m.cut_gap)
        m.undo()
        self.assertEqual(pixels(m), before)

    def test_line_reaches_across_when_drawn_short(self):
        m = model()
        drag(m, Tool.RECT, 100, 100, 200, 200, filled=True)
        drag(m, Tool.CUT, 90, 150, 130, 150)
        self.assertEqual(len(pieces(m)), 2)

    def test_diagonal_cut_of_every_shape(self):
        for tool in (Tool.RECT, Tool.ROUNDED, Tool.ELLIPSE, Tool.TRIANGLE, Tool.DIAMOND):
            for filled in (True, False):
                with self.subTest(tool=tool, filled=filled):
                    m = model()
                    drag(m, tool, 100, 80, 260, 220, filled=filled)
                    drag(m, Tool.CUT, 90, 90, 270, 200)
                    self.assertEqual(len(pieces(m)), 2)

    def test_line_cuts_all_crossed_and_leaves_the_rest(self):
        m = model()
        drag(m, Tool.RECT, 50, 100, 100, 150, filled=True)
        drag(m, Tool.RECT, 200, 100, 250, 150, filled=True)
        drag(m, Tool.RECT, 200, 220, 250, 260, filled=True)
        drag(m, Tool.CUT, 30, 125, 300, 125)
        self.assertEqual(len(pieces(m)), 5)

    def test_missed_cut_changes_nothing(self):
        m = model()
        drag(m, Tool.RECT, 100, 100, 200, 200, filled=True)
        before, undo = pixels(m), len(m._undo)
        drag(m, Tool.CUT, 10, 10, 300, 20)
        click(m, 10, 10)
        self.assertEqual((pixels(m), len(m._undo)), (before, undo))
        self.assertIsNone(m.selection)
        self.assertTrue(m.cut_message)

    def test_hollow_shape_is_closed_along_the_cut(self):
        for close in (True, False):
            m = model()
            m.cut_close = close
            drag(m, Tool.RECT, 100, 100, 200, 200)
            drag(m, Tool.CUT, 150, 80, 150, 220)
            left = pieces(m)[0]
            edge = _read_pixel(m.surface, left[0] + left[2] - 2, 150)
            self.assertEqual(edge != WHITE, close)

    def test_piece_can_be_picked_and_moved(self):
        m = model()
        drag(m, Tool.ELLIPSE, 100, 100, 200, 200)
        drag(m, Tool.CUT, 150, 80, 150, 220)
        click(m, 120, 150)  # dentro del hueco
        self.assertEqual(m.tool, Tool.SELECT)
        self.assertIsNotNone(m.selection.floating)
        m.nudge_selection(-60, 0)
        m.clear_selection()
        found = pieces(m)
        self.assertEqual(len(found), 2)
        self.assertGreater(found[1][0] - (found[0][0] + found[0][2]), 60)

    def test_colored_background_is_kept(self):
        m = model()
        m.tool = Tool.FILL
        m.color = PaintColor.from_hex("#99D9EA")
        m.begin_stroke(5, 5)
        sky = _read_pixel(m.surface, 5, 5)
        m.color = RED
        drag(m, Tool.RECT, 100, 100, 200, 200, filled=True)
        drag(m, Tool.CUT, 150, 80, 150, 220)
        self.assertEqual(_read_pixel(m.surface, 150, 150), sky)

    def test_divisions(self):
        for name, args, expected in (
            ("divide_grid", (2, 1), 2),
            ("divide_grid", (2, 2), 4),
            ("divide_grid", (4, 3), 12),
            ("divide_slices", (2,), 2),
            ("divide_slices", (3,), 3),
            ("divide_slices", (8,), 8),
            ("divide_diagonal", (), 2),
        ):
            for filled in (True, False):
                with self.subTest(name=name, args=args, filled=filled):
                    m = model()
                    drag(m, Tool.ELLIPSE, 100, 60, 280, 240, filled=filled)
                    click(m, 190, 150)
                    self.assertTrue(getattr(m, name)(*args))
                    self.assertEqual(len(pieces(m)), expected)
                    self.assertIsNone(m.selection)

    def test_any_number_of_slices(self):
        for count in (5, 7, 13, 24, cutting.MAX_PARTS):
            for gap in (cutting.MIN_GAP, 8, 30):
                with self.subTest(count=count, gap=gap):
                    m = model(700, 700)
                    m.cut_gap = gap
                    drag(m, Tool.ELLIPSE, 100, 100, 600, 600, filled=True)
                    click(m, 350, 350)
                    self.assertTrue(m.divide_slices(count))
                    self.assertEqual(len(pieces(m)), count)

    def test_right_click_picks_figure_or_keeps_selection(self):
        m = model()
        drag(m, Tool.RECT, 100, 100, 200, 200, filled=True)
        m.tool = Tool.SELECT
        self.assertFalse(m.select_for_menu(20, 20))
        self.assertTrue(m.select_for_menu(150, 150))
        picked = m.selection
        self.assertIsNotNone(picked.floating)
        self.assertTrue(m.select_for_menu(120, 120))
        self.assertIs(m.selection, picked)
        self.assertTrue(m.divide_slices(5))

    def test_divide_rectangle_selection_and_transparent_layer(self):
        m = model()
        m.add_layer()
        drag(m, Tool.RECT, 100, 100, 200, 200, filled=True)
        m.selection = Selection(80, 80, 150, 150)
        self.assertTrue(m.divide_grid(3, 3))
        self.assertEqual(len(pieces(m)), 9)

    def test_divide_without_selection_explains(self):
        m = model()
        self.assertFalse(m.divide_grid(2, 2))
        self.assertTrue(m.cut_message)

    def test_shape_at_canvas_edge_loses_nothing(self):
        m = model()
        drag(m, Tool.RECT, 10, 100, 90, 200, filled=True)
        click(m, 50, 150)
        m.nudge_selection(-8, 0)
        m.divide_grid(4, 1)
        found = pieces(m)
        self.assertEqual(len(found), 4)
        self.assertEqual(sum(box[2] for box in found), 84)

    def test_photo_filling_the_canvas_is_divided_in_place(self):
        m = model(300, 200)
        photo = cairo.ImageSurface(cairo.FORMAT_ARGB32, 300, 200)
        ctx = cairo.Context(photo)
        gradient = cairo.LinearGradient(0, 0, 300, 200)
        gradient.add_color_stop_rgb(0, 1, 0, 0)
        gradient.add_color_stop_rgb(1, 0, 0, 1)
        ctx.set_source(gradient)
        ctx.paint()
        m.load_surface(photo)
        corner = _read_pixel(m.surface, 0, 0)
        m.selection = Selection(0, 0, 300, 200)
        self.assertTrue(m.divide_grid(3, 2))
        self.assertEqual(len(pieces(m)), 6)
        self.assertEqual(_read_pixel(m.surface, 0, 0), corner)

    def test_large_canvas_stays_fast(self):
        m = model(4000, 3000)
        drag(m, Tool.ELLIPSE, 200, 200, 3800, 2800)
        started = time.monotonic()
        drag(m, Tool.CUT, 100, 100, 3900, 2900)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(cutting.layer_background(m.surface), (255, 255, 255))


if __name__ == "__main__":
    unittest.main()
