"""Native Browser Control MCP server: blazing-fast, zero-dependency loopback-only CDP client built for local models."""

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from native_plugins.mcp_stdio import McpServer

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOWED_SCHEMES = frozenset({"http", "https"})
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_SNAPSHOT_JS = r"""(() => {
  const MAX_TEXT = 6000;
  const MAX_ITEMS = 60;
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) !== 0;
  };
  const items = [];
  const q = 'a,button,input,select,textarea,[role="button"],[role="tab"],[role="switch"],[onclick]';
  let idx = 0;
  for (const el of document.querySelectorAll(q)) {
    if (items.length >= MAX_ITEMS) break;
    if (!vis(el)) continue;
    el.setAttribute('data-aw-idx', String(idx));
    const tag = el.tagName.toLowerCase();
    const label = (el.getAttribute('aria-label') || el.innerText || el.value || el.placeholder || el.title || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    items.push({
      i: idx,
      tag,
      id: el.id || undefined,
      type: el.type || undefined,
      label,
      checked: el.type === 'checkbox' || el.type === 'radio' ? Boolean(el.checked) : undefined,
    });
    idx += 1;
  }
  const canvases = [...document.querySelectorAll('canvas')].map((c) => {
    const r = c.getBoundingClientRect();
    return { id: c.id || '', w: Math.round(r.width), h: Math.round(r.height) };
  });
  const svgs = [...document.querySelectorAll('svg')].filter(vis).length;
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').trim().slice(0, MAX_TEXT);
  return JSON.stringify({
    title: document.title,
    url: location.href,
    readyState: document.readyState,
    viewport: { w: window.innerWidth, h: window.innerHeight },
    visuals: { svgs, canvases },
    interactive: items,
    text,
  });
})()"""


def validate_cdp_endpoint(endpoint):
    """Ensure the CDP endpoint points strictly to loopback."""
    raw = str(endpoint or "http://127.0.0.1:9222").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
        raise ValueError("Chrome DevTools endpoint must be an http:// loopback address (127.0.0.1 or localhost).")
    port = parsed.port or 9222
    if not 1024 <= port <= 65535:
        raise ValueError("Chrome DevTools port must be between 1024 and 65535.")
    return f"http://{parsed.hostname}:{port}"


def validate_nav_url(url):
    """Only allow http:// and https:// URLs for navigation."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Enter a URL starting with http:// or https://.")
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme.lower() not in ALLOWED_SCHEMES or not parsed.netloc:
        raise ValueError("Only http:// and https:// URLs are allowed.")
    return url.strip()


def find_browser_binary():
    """Find an installed Chromium-based browser on this machine (Chrome, Edge, Brave, Chromium)."""
    candidates = []
    if sys.platform == "win32":
        for root_env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(root_env)
            if not base:
                continue
            candidates += [
                Path(base) / "Google/Chrome/Application/chrome.exe",
                Path(base) / "Microsoft/Edge/Application/msedge.exe",
                Path(base) / "BraveSoftware/Brave-Browser/Application/brave.exe",
                Path(base) / "Chromium/Application/chrome.exe",
            ]
    elif sys.platform == "darwin":
        candidates += [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"):
            found = shutil.which(name)
            if found:
                return found
    for path in candidates:
        if path.is_file():
            return str(path)
    for name in ("chrome", "msedge", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return ""


class _CdpConnection:
    """Reusable RFC 6455 loopback-only WebSocket connection for sub-10ms CDP calls."""

    def __init__(self, ws_url, timeout=10):
        parsed = urllib.parse.urlsplit(ws_url)
        if parsed.scheme != "ws" or (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
            raise ValueError("Refused non-loopback WebSocket debugger URL.")
        self.ws_url = ws_url
        self.timeout = timeout
        self._lock = threading.Lock()
        self._seq = 0
        self._pending = bytearray()
        self._sock = None
        self._connect(parsed)

    def _connect(self, parsed):
        host = parsed.hostname
        port = parsed.port or 9222
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        sock = socket.create_connection((host, port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        sock.sendall(handshake)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise RuntimeError("CDP WebSocket closed during handshake.")
            buf += chunk
        header_block, leftover = buf.split(b"\r\n\r\n", 1)
        if expected.encode("ascii") not in header_block:
            sock.close()
            raise RuntimeError("CDP WebSocket handshake failed.")
        self._sock = sock
        self._pending = bytearray(leftover)

    def _read_exact(self, n):
        while len(self._pending) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise RuntimeError("CDP WebSocket closed before reply.")
            self._pending.extend(chunk)
        out = bytes(self._pending[:n])
        del self._pending[:n]
        return out

    def _send_frame(self, payload, opcode=0x1):
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        length = len(payload)
        head = bytes([0x80 | opcode])
        if length < 126:
            frame = head + bytes([0x80 | length]) + mask + masked
        elif length < 65536:
            frame = head + bytes([0x80 | 126]) + struct.pack("!H", length) + mask + masked
        else:
            frame = head + bytes([0x80 | 127]) + struct.pack("!Q", length) + mask + masked
        self._sock.sendall(frame)

    def call(self, method, params=None):
        with self._lock:
            self._seq += 1
            call_id = self._seq
            payload = json.dumps({"id": call_id, "method": method, "params": params or {}}).encode("utf8")
            self._send_frame(payload)
            for _ in range(256):
                hdr = self._read_exact(2)
                opcode = hdr[0] & 0x0F
                plen = hdr[1] & 0x7F
                if plen == 126:
                    plen = struct.unpack("!H", self._read_exact(2))[0]
                elif plen == 127:
                    plen = struct.unpack("!Q", self._read_exact(8))[0]
                body = self._read_exact(plen)
                if opcode == 0x8:
                    raise RuntimeError("CDP closed the connection.")
                if opcode == 0x9:
                    self._send_frame(body, opcode=0xA)
                    continue
                if opcode != 0x1:
                    continue
                msg = json.loads(body.decode("utf8", "replace"))
                if msg.get("id") == call_id:
                    if "error" in msg:
                        raise RuntimeError(str(msg["error"].get("message") or msg["error"]))
                    return msg.get("result") or {}
            raise RuntimeError("CDP did not return a response.")

    def close(self):
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


_POOL = {}
_POOL_LOCK = threading.Lock()


def _ws_cdp_call(ws_url, method, params=None, timeout=10):
    """Execute a CDP method over a pooled loopback WebSocket connection with automatic reconnect."""
    with _POOL_LOCK:
        conn = _POOL.get(ws_url)
    if conn is not None:
        try:
            return conn.call(method, params)
        except Exception:
            conn.close()
            with _POOL_LOCK:
                if _POOL.get(ws_url) is conn:
                    _POOL.pop(ws_url, None)
    conn = _CdpConnection(ws_url, timeout=timeout)
    with _POOL_LOCK:
        old = _POOL.pop(ws_url, None)
        if old:
            old.close()
        _POOL[ws_url] = conn
    try:
        return conn.call(method, params)
    except Exception:
        conn.close()
        with _POOL_LOCK:
            if _POOL.get(ws_url) is conn:
                _POOL.pop(ws_url, None)
        raise


def _is_read_only(env=None):
    src = env if env is not None else os.environ
    return str(src.get("AW_BROWSER_READ_ONLY", "")).strip().lower() in ("1", "true", "yes")


def _cdp_base(env=None):
    src = env if env is not None else os.environ
    return validate_cdp_endpoint(src.get("AW_CDP_URL", "http://127.0.0.1:9222"))


def list_pages(env=None):
    """List open browser pages from the loopback Chrome DevTools JSON endpoint."""
    base = _cdp_base(env)
    try:
        with urllib.request.urlopen(f"{base}/json/list", timeout=5) as resp:
            items = json.loads(resp.read(524288).decode("utf8", "replace"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"Could not connect to Chrome DevTools at {base}: {exc}") from None
    pages = []
    for item in items if isinstance(items, list) else []:
        if item.get("type") == "page":
            pages.append({
                "id": item.get("id", ""),
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "ws": item.get("webSocketDebuggerUrl", ""),
            })
    return pages


def _pick_page(page_id="", env=None):
    pages = list_pages(env)
    if not pages:
        raise RuntimeError("No open browser pages were found on Chrome DevTools.")
    if page_id:
        for page in pages:
            if page["id"] == page_id:
                return page
        raise ValueError(f"Page {page_id} was not found.")
    return pages[0]


def _eval_json(page, expr):
    res = _ws_cdp_call(page["ws"], "Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
    if "exceptionDetails" in res:
        raise RuntimeError(str(res["exceptionDetails"].get("text") or "JavaScript evaluation error"))
    raw = (res.get("result") or {}).get("value")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return {"value": raw}
    return raw if isinstance(raw, dict) else {"value": raw}


def launch_browser(url="about:blank", *, headless=True, width=1280, height=900, env=None):
    """Start an isolated loopback-only Chromium browser on the configured CDP port when none is running."""
    if _is_read_only(env):
        raise ValueError("Browser control is in read-only mode; turn off read-only in Settings, Plugins to launch a browser.")
    base = _cdp_base(env)
    port = urllib.parse.urlsplit(base).port or 9222
    if url and url != "about:blank":
        url = validate_nav_url(url)
    exe = find_browser_binary()
    if not exe:
        raise RuntimeError("No Chromium browser (Chrome, Edge or Brave) was found on this computer.")
    profile = tempfile.mkdtemp(prefix="aw-browser-")
    args = [
        exe,
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
        f"--window-size={int(width)},{int(height)}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
    ]
    if headless:
        args.append("--headless=new")
    args.append(url or "about:blank")
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=QUIET)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            pages = list_pages(env)
            if pages:
                return {"pid": proc.pid, "cdp": base, "pages": len(pages), "headless": bool(headless)}
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"Browser did not answer on {base} within 10 seconds.")


def snapshot_dom(page_id="", env=None):
    """Return a compact, token-efficient DOM snapshot with numbered interactive elements and visual widget sizes."""
    page = _pick_page(page_id, env)
    return _eval_json(page, _SNAPSHOT_JS)


def _page_text(page_id, env=None):
    page = _pick_page(page_id, env)
    return _eval_json(
        page,
        "JSON.stringify({title: document.title, url: location.href, text: (document.body ? document.body.innerText : '').slice(0, 20000)})",
    )


def _navigate(url, page_id, env=None):
    if _is_read_only(env):
        raise ValueError("Browser control is in read-only mode; turn off read-only in Settings, Plugins to navigate.")
    safe_url = validate_nav_url(url)
    page = _pick_page(page_id, env)
    res = _ws_cdp_call(page["ws"], "Page.navigate", {"url": safe_url})
    return {"navigated": safe_url, "frameId": res.get("frameId", "")}


def _click(index=None, selector="", page_id="", env=None):
    if _is_read_only(env):
        raise ValueError("Browser control is in read-only mode; turn off read-only in Settings, Plugins to click.")
    page = _pick_page(page_id, env)
    if index is not None:
        sel = f'[data-aw-idx="{int(index)}"]'
    elif isinstance(selector, str) and selector.strip():
        sel = selector.strip()
    else:
        raise ValueError("Provide an element index (from snapshot_dom) or CSS selector.")
    js = (
        f"(() => {{ const el = document.querySelector({json.dumps(sel)}); "
        "if (!el) return JSON.stringify({ok: false, error: 'Element not found'}); "
        "el.scrollIntoView({block: 'center'}); el.click(); "
        "return JSON.stringify({ok: true, tag: el.tagName.toLowerCase(), text: (el.innerText || el.value || '').trim().slice(0, 80)}); })()"
    )
    out = _eval_json(page, js)
    if not out.get("ok"):
        raise RuntimeError(out.get("error") or "Element not found")
    return out


def _type_text(text, index=None, selector="", submit=False, page_id="", env=None):
    if _is_read_only(env):
        raise ValueError("Browser control is in read-only mode; turn off read-only in Settings, Plugins to type.")
    page = _pick_page(page_id, env)
    if index is not None:
        sel = f'[data-aw-idx="{int(index)}"]'
    elif isinstance(selector, str) and selector.strip():
        sel = selector.strip()
    else:
        raise ValueError("Provide an element index or CSS selector.")
    js = (
        f"(() => {{ const el = document.querySelector({json.dumps(sel)}); "
        "if (!el) return JSON.stringify({ok: false, error: 'Element not found'}); "
        f"el.focus(); el.value = {json.dumps(str(text or ''))}; "
        "el.dispatchEvent(new Event('input', {bubbles: true})); "
        "el.dispatchEvent(new Event('change', {bubbles: true})); "
        + ("el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); if (el.form) el.form.requestSubmit();" if submit else "")
        + " return JSON.stringify({ok: true, value: el.value.slice(0, 80)}); })()"
    )
    out = _eval_json(page, js)
    if not out.get("ok"):
        raise RuntimeError(out.get("error") or "Element not found")
    return out


def _screenshot(page_id="", fmt="png", quality=80, save_to="", env=None):
    page = _pick_page(page_id, env)
    fmt = "jpeg" if str(fmt).lower() in ("jpg", "jpeg") else "png"
    params = {"format": fmt}
    if fmt == "jpeg":
        params["quality"] = max(20, min(95, int(quality)))
    res = _ws_cdp_call(page["ws"], "Page.captureScreenshot", params)
    b64 = res.get("data", "")
    if save_to:
        out_path = Path(save_to).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(b64))
        return {"mime": f"image/{fmt}", "saved": str(out_path), "bytes": out_path.stat().st_size}
    return {"mime": f"image/{fmt}", "base64": b64}


def build_server(env=None):
    server = McpServer("workbench-browser", "1.1.0")

    server.tool(
        "list_pages",
        "List open browser tabs exposed by local Chrome DevTools.",
        {"type": "object", "properties": {}},
        lambda args: {"pages": [{k: p[k] for k in ("id", "title", "url")} for p in list_pages(env)]},
    )
    server.tool(
        "launch_browser",
        "Start a lightweight isolated loopback Chromium session when no Chrome DevTools instance is running.",
        {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "headless": {"type": "boolean"},
                "width": {"type": "integer"},
                "height": {"type": "integer"},
            },
        },
        lambda args: launch_browser(
            args.get("url", "about:blank"),
            headless=args.get("headless", True),
            width=args.get("width", 1280),
            height=args.get("height", 900),
            env=env,
        ),
    )
    server.tool(
        "snapshot_dom",
        "Fast, compact DOM snapshot with numbered interactive elements, canvas/SVG dimensions and visible text (built for small-context local models).",
        {"type": "object", "properties": {"page_id": {"type": "string"}}},
        lambda args: snapshot_dom(args.get("page_id", ""), env=env),
    )
    server.tool(
        "page_text",
        "Read visible text and title of a browser page (read-only).",
        {"type": "object", "properties": {"page_id": {"type": "string"}}},
        lambda args: _page_text(args.get("page_id", ""), env=env),
    )
    server.tool(
        "navigate",
        "Navigate a browser page to an http:// or https:// URL.",
        {
            "type": "object",
            "properties": {"url": {"type": "string"}, "page_id": {"type": "string"}},
            "required": ["url"],
        },
        lambda args: _navigate(args.get("url"), args.get("page_id", ""), env=env),
    )
    server.tool(
        "click",
        "Click an interactive element by snapshot_dom index or CSS selector.",
        {
            "type": "object",
            "properties": {"index": {"type": "integer"}, "selector": {"type": "string"}, "page_id": {"type": "string"}},
        },
        lambda args: _click(args.get("index"), args.get("selector", ""), args.get("page_id", ""), env=env),
    )
    server.tool(
        "type_text",
        "Type text into an input by snapshot_dom index or CSS selector.",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "index": {"type": "integer"},
                "selector": {"type": "string"},
                "submit": {"type": "boolean"},
                "page_id": {"type": "string"},
            },
            "required": ["text"],
        },
        lambda args: _type_text(
            args.get("text", ""),
            args.get("index"),
            args.get("selector", ""),
            bool(args.get("submit")),
            args.get("page_id", ""),
            env=env,
        ),
    )
    server.tool(
        "screenshot",
        "Capture a PNG or compressed JPEG screenshot (optionally saving straight to disk to keep model context clean).",
        {
            "type": "object",
            "properties": {
                "page_id": {"type": "string"},
                "format": {"type": "string", "enum": ["png", "jpeg"]},
                "quality": {"type": "integer"},
                "save_to": {"type": "string"},
            },
        },
        lambda args: _screenshot(
            args.get("page_id", ""),
            args.get("format", "png"),
            args.get("quality", 80),
            args.get("save_to", ""),
            env=env,
        ),
    )
    return server


if __name__ == "__main__":
    build_server().serve()
