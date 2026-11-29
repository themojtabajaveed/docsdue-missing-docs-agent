"""Build the small favicons (16 and 32 px PNG) from the symbol's measured geometry in src/brand.py. Usage: python scripts/build_favicons.py

The 64 px favicon.svg (public.pages.favicon) holds the symbol at 62% of the tile, as specified; at 16 px that leaves its slots about a pixel wide
and they smear. These PNGs keep the same shapes, uniformly scaled, at 75% of the tile, with the symbol's outer edges on whole pixels, so the D,
its counter and the completing square stay apart in a browser tab. Drawn with Pillow from brand.D_BODY and brand.SQUARE (the one curve flattened
finely), 8x supersampled and area-averaged down: deterministic, no browser. The site never imports this: the PNGs are committed in src/public/static/brand/
and served from the static registry. tests/test_brand.py redraws them and compares."""
import pathlib, re, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import brand                                                                           # noqa: E402
from PIL import Image, ImageDraw                                                       # noqa: E402

OUT = ROOT / "src/public/static/brand"
SIZES = (16, 32)
SHARE = 0.75                    # the symbol's height as a share of the tile, for the small sizes
SUPER = 8


def outline(path: str = brand.D_BODY, steps: int = 400) -> list[tuple[float, float]]:
    """brand.D_BODY's points, in master units: M, H, V and C (absolute) as written there, each curve flattened into `steps` segments."""
    pts, x, y = [], 0.0, 0.0
    for cmd, args in re.findall(r"([MHVCZ])([^MHVCZ]*)", path):
        n = [float(v) for v in args.split()]
        if cmd == "M": x, y = n; pts.append((x, y))
        elif cmd == "H": x = n[0]; pts.append((x, y))
        elif cmd == "V": y = n[0]; pts.append((x, y))
        elif cmd == "C":
            p0, p1, p2, p3 = (x, y), (n[0], n[1]), (n[2], n[3]), (n[4], n[5])
            for i in range(1, steps + 1):
                t = i / steps
                pts.append(tuple((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t ** 2 * c + t ** 3 * d for a, b, c, d in zip(p0, p1, p2, p3)))
            x, y = p3
    return pts


def hex_rgb(h: str) -> tuple[int, int, int]: return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def draw(size: int, share: float = SHARE, tile: bool = True) -> Image.Image:
    """The symbol on its rounded tile at `size` px: symbol height round(size * share) px, its top-left edge on a whole pixel, centred."""
    x0, y0, w, h = brand.VIEWBOX
    hpx = round(size * share); s = hpx / h; wpx = w * s
    left, top = round((size - wpx) / 2), (size - hpx) // 2
    S = SUPER
    img = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0)); d = ImageDraw.Draw(img)
    if tile: d.rounded_rectangle([0, 0, size * S - 1, size * S - 1], radius=brand.FAVICON_RADIUS * size / brand.FAVICON_SIZE * S, fill=hex_rgb(brand.TILE))
    place = lambda px, py: ((left + (px - x0) * s) * S, (top + (py - y0) * s) * S)
    d.polygon([place(*p) for p in outline()], fill=hex_rgb(brand.COLOUR))
    qx, qy, qw, qh = brand.SQUARE
    a, b = place(qx, qy), place(qx + qw, qy + qh)
    d.rectangle([a[0], a[1], b[0] - 1, b[1] - 1], fill=hex_rgb(brand.COLOUR))
    return img.resize((size, size), Image.BOX)          # area average: solid areas stay exactly COLOUR, only edge pixels blend


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for size in SIZES:
        draw(size).save(OUT / f"favicon-{size}.png", optimize=True)
        print("wrote", (OUT / f"favicon-{size}.png").relative_to(ROOT))
    return 0


if __name__ == "__main__": sys.exit(main())
