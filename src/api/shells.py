"""The staff screens' page shells (/staff, /review) carry {{product}} and {{symbol}} slots on disk, never the product's name or the symbol's
drawing itself. fill() puts in product.NAME, HTML-escaped, and the symbol's SVG from src/brand.py (fixed markup built from constants, never from
input), when a router starts, so a rename stays the one line in src/product.py and the drawing stays in src/brand.py. An unknown slot, or a stray
"{{", is an error at start-up, never a page that shows braces to a person. See tests/test_staff_name.py."""
import html, re
import brand, product

SLOT = re.compile(rb"\{\{\s*([A-Za-z_]+)\s*\}\}")


def fill(page: bytes) -> bytes:
    values = {"product": html.escape(product.NAME, quote=True), "symbol": brand.symbol_svg("mark-symbol")}

    def one(m: re.Match) -> bytes:
        key = m.group(1).decode()
        if key not in values: raise ValueError(f"unknown slot {{{{{key}}}}} in a page shell; the slots are {sorted(values)}")
        return values[key].encode()
    out = SLOT.sub(one, page)
    if b"{{" in out or b"}}" in out: raise ValueError("a page shell has a malformed {{...}} slot")
    return out
