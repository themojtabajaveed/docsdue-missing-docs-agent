"""The product's symbol, "Completion D", in one place: an open geometric D whose missing square completes it. Approved by the founder on
16 Oct 2026. There is no vector master; the geometry below was measured from the 1024 x 1024 PNG master (units are that PNG's pixels) and is
used exactly as measured, never redrawn: see docs/brand/LOGO.md for the numbers as given and how the SVG was checked against them.

Every place that shows the symbol reads it from here: the public site's header (public.pages.layout), the review screen's rail (the {{symbol}}
slot in api/static/review/index.html, filled by api.shells.fill) and the favicon (public.pages.favicon). The symbol is decorative wherever it
appears next to the product's name, so it is aria-hidden and the name is the accessible text."""
from html import escape

COLOUR = "#24466B"              # the symbol's one colour
TILE = "#F6F4EF"                # the favicon's tile behind it (the site's paper colour); the symbol itself has no background
VIEWBOX = (277, 256, 469, 512)  # the symbol's tight bounds in the master: x 277..746, y 256..768
D_BODY = "M277 256 H555 V363 H384 V661 H512 C580 661 639 606 639 536 V469 H746 V546 C746 668 646 768 512 768 H277 Z"   # path A
SQUARE = (618, 256, 128, 128)   # rect B, the completing square: x 618..746, y 256..384 (a separate shape)


def shapes() -> str:
    """The two shapes, in the master's own coordinates, filled with COLOUR."""
    x, y, w, h = SQUARE
    return f'<path fill="{COLOUR}" d="{D_BODY}"/><rect fill="{COLOUR}" x="{x}" y="{y}" width="{w}" height="{h}"/>'


def symbol_svg(css_class: str | None = None) -> str:
    """The symbol alone, tight to its bounds, for inline use beside the product's name: decorative, so hidden from assistive technology and
    never focusable. Its size comes from CSS (the class)."""
    cls = f' class="{escape(css_class, quote=True)}"' if css_class else ""
    vb = " ".join(str(v) for v in VIEWBOX)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}"{cls} aria-hidden="true" focusable="false">{shapes()}</svg>'


FAVICON_SIZE = 64
FAVICON_RADIUS = 12
FAVICON_HEIGHT = 0.62           # the symbol's height as a share of the tile


def favicon_svg() -> str:
    """64 x 64: a rounded TILE square (rx 12) with the symbol centred at 62% of the tile's height. The shapes keep the master's coordinates
    and are placed with one transform, so the drawing is the measured geometry at a uniform scale."""
    x0, y0, w, h = VIEWBOX
    s = FAVICON_SIZE * FAVICON_HEIGHT / h
    tx, ty = (FAVICON_SIZE - w * s) / 2 - x0 * s, (FAVICON_SIZE - h * s) / 2 - y0 * s
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {FAVICON_SIZE} {FAVICON_SIZE}" width="{FAVICON_SIZE}" height="{FAVICON_SIZE}">'
            f'<rect width="{FAVICON_SIZE}" height="{FAVICON_SIZE}" rx="{FAVICON_RADIUS}" fill="{TILE}"/>'
            f'<g transform="matrix({s:.6f} 0 0 {s:.6f} {tx:.4f} {ty:.4f})">{shapes()}</g></svg>')
