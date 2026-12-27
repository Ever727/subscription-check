"""Start only the public service. The local and invitation launchers are unchanged."""
import os
from threading import Event, Thread

from .server import MAX_REQUEST, PublicApp, origin_for


def main():
    from waitress import serve

    port = int(os.environ.get("PORT", "8772"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT 应为 1 到 65535。")
    origin = origin_for(os.environ, port)
    local = origin and origin.startswith("http://127.0.0.1:")
    host = "127.0.0.1" if local and not os.environ.get("TRIAL_CONTAINER") else "0.0.0.0"
    app = PublicApp(os.environ, origin=origin)
    stop = Event()

    def cleanup():
        while not stop.wait(30):
            app.reap()

    worker = Thread(target=cleanup, daemon=True)
    worker.start()
    try:
        print("订阅有数 · 公开试用", origin or "等待 Railway 公网域名，仅提供 /healthz", flush=True)
        # Chunked requests can cross the limit by one read before Waitress
        # rejects them. Keep even this last read below its disk spill threshold.
        read_size = 8192
        # Railway's proxy keeps multiple connections open for static assets.
        # Leave room for API calls and reclaim idle sockets independently of
        # browser session expiry and the number of active model workers.
        serve(app, host=host, port=port, threads=6, connection_limit=32,
              channel_timeout=15, cleanup_interval=3,
              max_request_body_size=MAX_REQUEST + 1, max_request_header_size=32768,
              recv_bytes=read_size, inbuf_overflow=MAX_REQUEST + read_size + 1,
              outbuf_overflow=64 * 1024 * 1024,
              expose_tracebacks=False, ident="")
    finally:
        stop.set()
        worker.join()
        app.close()


if __name__ == "__main__":
    main()
