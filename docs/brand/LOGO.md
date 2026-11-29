# The logo: "Completion D"

An open geometric D whose missing square completes it. It was chosen as the final logo on 16 Oct 2026.

## The original numbers (as given; do not edit)
There is no SVG master. The founder measured the 1024 × 1024 PNG master, and these numbers are exact; units are that PNG's pixels:

```
Colour: #24466B on a #F6F4EF background (background only for the favicon tile).
Symbol bounds x 277..746, y 256..768.
Path A (the D body): M277 256 H555 V363 H384 V661 H512 C580 661 639 606 639 536 V469 H746 V546 C746 668 646 768 512 768 H277 Z
Rect B (the completing square, separate): x 618..746, y 256..384.
```

`tests/test_brand.py` checks that `src/brand.py` holds exactly these values, and that this block is still here word for word.

## Where it is used
Everything is built from `src/brand.py`, which holds these numbers once:

| Where | What |
|---|---|
| Public site header, every page | the symbol inline (`viewBox="277 256 469 512"`, 1.75rem high), then the name in Source Serif and the "Demo" tag. The symbol is `aria-hidden`; the link's text is still "DocsDue Demo". |
| Demo / review screen rail | the symbol (`aria-hidden`), then the name as visually hidden text. This replaces the "DD" text mark (and fixes accessibility finding F4). |
| `/favicon.svg` | 64 × 64, a `#F6F4EF` rounded tile (rx 12), the symbol centred at 62% of the tile's height, placed with one uniform-scale transform |
| `/static/brand/favicon-32.png`, `-16.png` | the same shapes at 75% of the tile, edges on whole pixels, so the D, its counter and the square stay apart in a browser tab. Built by `scripts/build_favicons.py` (Pillow, no browser) and linked with `sizes`. |
| Landing page's product pictures | real screenshots of the demo (`src/public/static/shots/`, from `make product-shots`), so the hero picture shows the rail's symbol only once recaptured after a change here. `tests/test_brand.py` checks the hero picture's rail for the symbol by its pixels. |

There is no `currentColor`: the symbol is always `#24466B`. The shapes are never redrawn; scaling is uniform.

## How the SVG was checked against the numbers
The SVG (path A plus rect B, in the master's own coordinates) was rendered in Chromium on a 1024 × 1024 `#F6F4EF` canvas. It was then diffed against an independent raster of the same numbers, drawn with Pillow: the one cubic flattened into 200 segments, 4× supersampled, then reduced.

| Measure | Result |
|---|---|
| Pixels differing by more than 40/255 | 958 of 1,048,576 (0.09%) |
| …of those not on a shape's edge | **0** |
| Largest difference | 81/255 (anti-aliasing) |
| Dark-pixel bounds | (277, 256, 746, 768) in both, as specified |
| Symbol area | SVG 141,210 px, reference 141,252 px (ratio 0.9997) |

The 16, 32 and 64 px favicons, and the header before and after at 1280, 390 and 320 px, are in `artifacts/logo/`.
