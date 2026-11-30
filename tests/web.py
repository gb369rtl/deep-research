"""A small local web for tests: three sites with different robots.txt behaviour, served over real HTTP."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DRIP = 0.3  # seconds between the parts of a slow body


def article(title: str, paragraphs: list[str], published: str = "", modified: str = "") -> bytes:
    meta = ""
    if published:
        meta += f'<meta property="article:published_time" content="{published}">'
    if modified:
        meta += f'<meta property="article:modified_time" content="{modified}">'
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return (
        f"<!doctype html><html><head><title>{title}</title>{meta}</head>"
        f"<body><nav>Home | About | Contact</nav><article><h1>{title}</h1>{body}</article>"
        f"<footer>Copyright notice and unrelated links</footer></body></html>"
    ).encode()


def tiny_pdf(text: str) -> bytes:
    """A one-page PDF with a line of text, built by hand so tests need no PDF library to write it."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


class Site:
    """One origin (one port) serving fixed routes: path -> (status, content type, body[, headers]).

    A body that is a list is sent one item at a time, `DRIP` seconds apart (a slow server).
    """

    def __init__(self, routes: dict[str, tuple[int, str, bytes]]):
        self.routes = routes
        self.hits: list[str] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - the stdlib's name
                site.hits.append(self.path)
                status, ctype, body, *rest = site.routes.get(self.path, (404, "text/html", b"<h1>Not found</h1>"))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                for name, value in (rest[0] if rest else {}).items():
                    self.send_header(name, value)
                parts = body if isinstance(body, list) else [body]
                self.send_header("Content-Length", str(sum(len(b) for b in parts)))
                self.end_headers()
                for i, part in enumerate(parts):
                    if i:
                        time.sleep(DRIP)
                    try:
                        self.wfile.write(part)
                        self.wfile.flush()
                    except OSError:
                        return

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def url(self, path: str) -> str:
        return self.base + path

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


LONG = (
    "The northern population of the species grew steadily through the decade, according to the annual survey. "
    "Counts were taken at the same twelve sites each spring, using the same method throughout. "
)
