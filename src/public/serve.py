"""Start the public demo site:  MDA_PUBLIC_DEMO=1 python -m public.serve   (run from src/, or with PYTHONPATH=src).

Binds to 127.0.0.1 by default; on a host (Render) set DOCSDUE_HOST=0.0.0.0 and PORT. Refuses to start without MDA_PUBLIC_DEMO=1. Reads no model
provider key and starts no worker: the demo serves a fixed, pre-computed synthetic dataset."""
import logging, os, sys


def main() -> int:
    from .settings import NotPublicDemo, from_env
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try: settings = from_env()
    except NotPublicDemo as ex: print(f"REFUSED: {ex}", file=sys.stderr); return 2
    import uvicorn
    from .app import create_public_app
    app = create_public_app(settings)
    host, port = os.environ.get("DOCSDUE_HOST", "127.0.0.1"), int(os.environ.get("PORT", "8080"))
    logging.getLogger("docsdue").info("starting on %s:%s pilot_form=%s maintenance=%s", host, port, settings.form_closed_reason or "open", settings.maintenance)
    uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False, proxy_headers=False, server_header=False, date_header=True,
                limit_concurrency=100, timeout_keep_alive=5)
    return 0


if __name__ == "__main__": sys.exit(main())
