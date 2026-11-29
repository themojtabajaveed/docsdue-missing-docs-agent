"""The staff screen (M6): one HTML shell and one script, served from this origin with a strict CSP. All data comes from the JSON API with the
staff member's bearer token, which the browser keeps in sessionStorage (it arrives in the URL fragment, which is never sent to the server). Every
piece of text from a document or a client is inserted as text, never as HTML. Review-only: there is no send button because there is no send path."""
import pathlib
from fastapi import APIRouter
from fastapi.responses import HTMLResponse, Response
from .shells import fill

HERE = pathlib.Path(__file__).resolve().parent / "static" / "staff"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; form-action 'none'; "
       "frame-ancestors 'none'; base-uri 'none'")
ASSETS = {"app.js": "text/javascript", "app.css": "text/css"}


def make_router() -> APIRouter:
    r = APIRouter()
    shell = fill((HERE / "index.html").read_bytes())               # the product name from product.NAME
    files = {n: (HERE / n).read_bytes() for n in ASSETS}

    @r.get("/staff")
    def staff(): return HTMLResponse(shell, headers={"Content-Security-Policy": CSP, "X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"})

    @r.get("/staff/static/{name}")
    def asset(name: str):
        if name not in files: return Response(status_code=404)
        return Response(files[name], media_type=ASSETS[name], headers={"Content-Security-Policy": "default-src 'none'", "Cache-Control": "no-store"})

    return r
