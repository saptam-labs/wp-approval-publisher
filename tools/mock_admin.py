"""A stand-in for the site's admin UI, used by the tests and by a first
end-to-end run before the real admin is ever touched.

It reproduces the three behaviours we know about the real one:

1. Publishing with no category selected fails silently: the request returns
   HTTP 200, nothing navigates, nothing is created.
2. A publish less than seven minutes after the previous one is refused, with a
   visible notice, because the site enforces a gap between posts.
3. The image step can save an empty file (the "1.6 KB transparent cover" bug),
   which shows up as a zero-width image on the public page.

    python3 tools/mock_admin.py --port 8099
"""

from __future__ import annotations

import argparse
import html
import io
import struct
import threading
import time
import zlib
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

GAP_SECONDS = 420  # seven minutes, as the real site enforces


@dataclass
class Post:
    id: int
    title: str
    body: str
    category: str
    tags: list[str]
    image_bytes: int
    created_at: float


@dataclass
class State:
    posts: list[Post] = field(default_factory=list)
    last_publish_at: float = 0.0
    broken_image: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


def _png(width: int, height: int) -> bytes:
    """A tiny valid PNG, so the page has a real image to load."""
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


GOOD_IMAGE = _png(120, 80)
BLANK_IMAGE = _png(1, 1)


def _page(title: str, body: str) -> bytes:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}</title></head>
<body data-app="mock-admin">
{body}
</body></html>""".encode()


NEW_POST_FORM = """
<header><h1>New post</h1></header>
<form id="editor">
  <label>Title <input id="title" name="title" type="text" data-testid="title-field"></label>
  <div id="body" contenteditable="true" data-testid="body-editor"
       style="min-height:200px;border:1px solid #ccc"></div>
  <label>Category
    <select id="category" name="category" data-testid="category-select">
      <option value="">Select category</option>
      <option value="Technology">Technology</option>
      <option value="Gaming">Gaming</option>
      <option value="AI">AI</option>
    </select>
  </label>
  <label>Tags <input id="tags" name="tags" type="text" data-testid="tags-field"></label>
  <label>Featured image <input id="image" name="image" type="file" data-testid="image-input"></label>
  <button id="publish" type="button" data-testid="publish-button">Publish</button>
  <p id="notice" data-testid="notice" style="color:#b00"></p>
</form>
<script>
document.getElementById('publish').addEventListener('click', async () => {
  const fd = new FormData();
  fd.append('title', document.getElementById('title').value);
  fd.append('body', document.getElementById('body').innerHTML);
  fd.append('category', document.getElementById('category').value);
  fd.append('tags', document.getElementById('tags').value);
  const file = document.getElementById('image').files[0];
  if (file) fd.append('image', file, file.name);
  const res = await fetch('/publish', {method: 'POST', body: fd});
  const data = await res.json();
  if (data.ok) { window.location.href = data.url; return; }
  // Silent failure on purpose when the category is missing: no message, no move.
  if (data.reason === 'gap') {
    document.getElementById('notice').textContent =
      'Please wait before publishing again (seven minute gap).';
  }
});
</script>
"""


class Handler(BaseHTTPRequestHandler):
    state: State
    server_version = "MockAdmin/1.0"

    def log_message(self, *args):  # keep test output clean
        pass

    def _send(self, status: int, payload: bytes, ctype: str = "text/html; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, obj):
        import json

        self._send(200, json.dumps(obj).encode(), "application/json")

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/":
            links = "".join(
                f'<li><a href="/posts/{p.id}">{html.escape(p.title)}</a></li>' for p in self.state.posts
            )
            self._send(200, _page("Dashboard", f'<h1>Posts</h1><ul>{links}</ul><a href="/posts/new" data-testid="new-post">New post</a>'))
            return
        if path == "/posts/new":
            self._send(200, _page("New post", NEW_POST_FORM))
            return
        if path.startswith("/posts/"):
            try:
                pid = int(path.rsplit("/", 1)[1])
            except ValueError:
                self._send(404, _page("Not found", "<p>Not found</p>"))
                return
            post = next((p for p in self.state.posts if p.id == pid), None)
            if post is None:
                self._send(404, _page("Not found", "<p>Not found</p>"))
                return
            self._send(200, _page(post.title, self._render_post(post)))
            return
        if path.startswith("/media/"):
            data = BLANK_IMAGE if self.state.broken_image else GOOD_IMAGE
            self._send(200, data, "image/png")
            return
        self._send(404, _page("Not found", "<p>Not found</p>"))

    def _render_post(self, post: Post) -> str:
        return (
            f'<article><h1 data-testid="post-title">{html.escape(post.title)}</h1>'
            f'<img data-testid="featured-image" src="/media/{post.id}.png" alt="">'
            f'<div data-testid="post-body">{post.body}</div>'
            f'<p data-testid="post-category">{html.escape(post.category)}</p></article>'
        )

    def do_POST(self):  # noqa: N802
        if self.path.split("?")[0] != "/publish":
            self._send(404, b"not found")
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        fields = _parse_multipart(self.headers.get("Content-Type", ""), raw)
        category = (fields.get("category") or "").strip()
        if not category:
            # The real admin's silent failure: 200, nothing created.
            self._json({"ok": False, "reason": "missing_category"})
            return
        with self.state.lock:
            elapsed = time.time() - self.state.last_publish_at
            if self.state.last_publish_at and elapsed < GAP_SECONDS:
                self._json({"ok": False, "reason": "gap", "retry_after": int(GAP_SECONDS - elapsed)})
                return
            post = Post(
                id=len(self.state.posts) + 1,
                title=fields.get("title", ""),
                body=fields.get("body", ""),
                category=category,
                tags=[t.strip() for t in (fields.get("tags") or "").split(",") if t.strip()],
                image_bytes=len(fields.get("image") or b""),
                created_at=time.time(),
            )
            self.state.posts.append(post)
            self.state.last_publish_at = post.created_at
        self._json({"ok": True, "url": f"/posts/{post.id}"})


def _parse_multipart(content_type: str, raw: bytes) -> dict[str, object]:
    """Minimal multipart parser: enough for the fields the adapter sends."""
    if "boundary=" not in content_type:
        return {}
    boundary = content_type.split("boundary=", 1)[1].strip().strip('"')
    out: dict[str, object] = {}
    for part in raw.split(b"--" + boundary.encode()):
        if b"\r\n\r\n" not in part:
            continue
        head, _, body = part.partition(b"\r\n\r\n")
        head_text = head.decode("utf-8", "replace")
        if "name=" not in head_text:
            continue
        name = head_text.split('name="', 1)[1].split('"', 1)[0]
        body = body.rstrip(b"\r\n-")
        if "filename=" in head_text:
            out[name] = body
        else:
            out[name] = body.decode("utf-8", "replace")
    return out


def serve(port: int = 0, broken_image: bool = False) -> tuple[ThreadingHTTPServer, State]:
    state = State(broken_image=broken_image)
    handler = type("BoundHandler", (Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--broken-image", action="store_true")
    args = parser.parse_args()
    server, _ = serve(args.port, args.broken_image)
    print(f"mock admin on http://127.0.0.1:{server.server_address[1]}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
