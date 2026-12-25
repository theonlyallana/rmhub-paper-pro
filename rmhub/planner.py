"""A linked year planner: year, month, week and day pages that open each other on tap."""

from __future__ import annotations

import calendar
import os
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.colors import black
from reportlab.pdfgen.canvas import Canvas

from . import layout as L
from .render import GREY, RULE, fonts

LEFT, RIGHT, TOP = L.MARGIN, L.PAGE_W - L.MARGIN, L.PAGE_H - L.MARGIN
W = RIGHT - LEFT
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
HOURS = range(7, 22)


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


class _Planner:
    def __init__(self, year: int, out: Path):
        self.year = year
        self.c = Canvas(str(out), pagesize=(L.PAGE_W, L.PAGE_H))
        self.c.setTitle(f"Planner {year}")
        self.c.setAuthor("rmhub")
        self.reg, self.bold = fonts()
        first, last = date(year, 1, 1), date(year, 12, 31)
        self.days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        self.weeks = sorted({_monday(d) for d in self.days})

    # destinations; None for a day outside the year, which has no page
    def day(self, d: date) -> str | None:
        return f"d{d.isoformat()}" if d.year == self.year else None

    def text(self, x, y, s, size, bold=False, color=black, align="left", dest=None, pad=8):
        """Text, tappable if dest is given; pad makes the target big enough for a finger."""
        c, font = self.c, self.bold if bold else self.reg
        c.setFont(font, size)
        c.setFillColor(color)
        w = c.stringWidth(s, font, size)
        x0 = {"left": x, "center": x - w / 2, "right": x - w}[align]
        c.drawString(x0, y, s)
        c.setFillColor(black)
        if dest:
            c.linkAbsolute(s, dest, Rect=(x0 - pad, y - pad, x0 + w + pad, y + size + pad - 2), thickness=0)

    def line(self, x0, y0, x1, y1, width=0.8):
        self.c.setStrokeColor(RULE)
        self.c.setLineWidth(width)
        self.c.line(x0, y0, x1, y1)

    def rules(self, x0, x1, top, bottom, step=26):
        y = top - step
        while y >= bottom:
            self.line(x0, y, x1, y)
            y -= step

    def page(self, dest: str, title: str, crumbs: list[tuple[str, str]], prev: str | None, nxt: str | None):
        self.c.bookmarkPage(dest)
        self.text(LEFT, TOP - 20, title, 19, bold=True)
        x = RIGHT
        for label, d in ((("›", nxt), ("‹", prev))):
            if d:
                self.text(x - 6, TOP - 20, label, 24, dest=d, align="right", pad=10)
            x -= 34
        for label, d in reversed(crumbs):
            self.text(x, TOP - 18, label, 13, color=GREY, align="right", dest=d)
            x -= self.c.stringWidth(label, self.reg, 13) + 20
        self.line(LEFT, TOP - 34, RIGHT, TOP - 34, 1.2)

    def grid(self, month: int, x: float, top: float, w: float, row: float, size: float):
        """A small month: day numbers open the day."""
        cw = w / 7
        for i, n in enumerate(DAYS):
            self.text(x + cw * (i + 0.5), top, n[0], size - 1, color=GREY, align="center")
        for r, wk in enumerate(calendar.Calendar().monthdatescalendar(self.year, month), 1):
            for i, d in enumerate(wk):
                if d.month == month:
                    self.text(x + cw * (i + 0.5), top - r * row, str(d.day), size, align="center", dest=self.day(d), pad=3)

    def year_page(self):
        self.page("year", str(self.year), [], None, "m1")
        cw, rh = (W - 2 * 20) / 3, 142
        for m in range(1, 13):
            x, top = LEFT + (m - 1) % 3 * (cw + 20), TOP - 62 - (m - 1) // 3 * rh
            self.text(x + 2, top, calendar.month_name[m], 13, bold=True, dest=f"m{m}")
            self.grid(m, x, top - 18, cw, 16, 9)
        self.c.showPage()

    def month_page(self, m: int):
        self.page(f"m{m}", f"{calendar.month_name[m]} {self.year}", [("Year", "year")],
                  f"m{m - 1}" if m > 1 else "year", f"m{m + 1}" if m < 12 else None)
        weeks = calendar.Calendar().monthdatescalendar(self.year, m)
        left, top, bottom = LEFT + 30, TOP - 62, 160
        cw, rh = (RIGHT - left) / 7, (top - 8 - bottom) / len(weeks)
        for i, n in enumerate(DAYS):
            self.text(left + cw * (i + 0.5), top, n, 11, color=GREY, align="center")
        for r in range(len(weeks) + 1):
            self.line(left, top - 8 - r * rh, RIGHT, top - 8 - r * rh)
        for i in range(8):
            self.line(left + i * cw, top - 8, left + i * cw, bottom)
        for r, wk in enumerate(weeks):
            y = top - 8 - r * rh
            self.text(LEFT + 2, y - rh / 2, f"W{wk[0].isocalendar().week}", 10, color=GREY, dest=f"w{wk[0].isoformat()}")
            for i, d in enumerate(wk):
                if d.month == m:
                    self.text(left + i * cw + 5, y - 16, str(d.day), 13, bold=True)
                    # the number only, so writing in the rest of the box never turns the page
                    self.c.linkAbsolute(str(d), self.day(d), thickness=0,
                                        Rect=(left + i * cw, y - 26, left + i * cw + 34, y))
        self.text(LEFT, bottom - 22, "Notes", 12, color=GREY)
        self.rules(LEFT, RIGHT, bottom - 26, 30)
        self.c.showPage()

    def week_page(self, k: int):
        mon = self.weeks[k]
        sun = mon + timedelta(days=6)
        inside = mon if mon.year == self.year else sun
        link = lambda j: f"w{self.weeks[j].isoformat()}" if 0 <= j < len(self.weeks) else None
        span = f"{mon.day}–{sun.day} {sun:%b}" if mon.month == sun.month else f"{mon.day} {mon:%b} – {sun.day} {sun:%b}"
        self.page(f"w{mon.isoformat()}", f"Week {mon.isocalendar().week} · {span}",
                  [("Year", "year"), (f"{inside:%b}", f"m{inside.month}")], link(k - 1), link(k + 1))
        top, h = TOP - 34, (TOP - 34 - 28) / 7
        for i in range(7):
            d, y = mon + timedelta(days=i), top - i * h
            self.text(LEFT, y - 20, f"{DAYS[i]} {d.day}", 14, bold=True, dest=self.day(d), color=black if self.day(d) else GREY)
            self.rules(LEFT + 78, RIGHT, y, y - h + 14, 25)
            self.line(LEFT, y - h, RIGHT, y - h, 1.2)
        self.c.showPage()

    def day_page(self, d: date):
        one = timedelta(days=1)
        mon = _monday(d)
        self.page(self.day(d), f"{d:%A} {d.day} {d:%B}", [(f"{d:%b}", f"m{d.month}"), (f"W{d.isocalendar().week}", f"w{mon.isoformat()}")],
                  self.day(d - one), self.day(d + one))
        mid, top, bottom = LEFT + W * 0.52, TOP - 56, 28
        self.text(LEFT, top, "Schedule", 12, color=GREY)
        step = (top - 10 - bottom) / len(HOURS)
        for i, h in enumerate(HOURS):
            y = top - 10 - i * step
            self.line(LEFT, y, mid - 14, y)
            self.text(LEFT, y - 15, f"{h:02d}", 11, color=GREY)
        self.text(mid, top, "To do", 12, color=GREY)
        for i in range(8):
            y = top - 34 - i * 27
            self.c.setStrokeColor(GREY)
            self.c.rect(mid, y, 13, 13)
            self.line(mid + 20, y - 2, RIGHT, y - 2)
        notes = top - 34 - 8 * 27 - 4
        self.text(mid, notes, "Notes", 12, color=GREY)
        self.rules(mid, RIGHT, notes - 2, bottom)
        self.c.showPage()

    def build(self):
        self.year_page()
        for m in range(1, 13):
            self.month_page(m)
        for k in range(len(self.weeks)):
            self.week_page(k)
        for d in self.days:
            self.day_page(d)
        self.c.save()


def write_planner(year: int, out: Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    try:
        _Planner(year, tmp).build()
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
