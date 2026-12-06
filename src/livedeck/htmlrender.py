"""Run an HTML file in headless Chrome that can reach nothing: the page half of ``livedeck import FILE.html``.

An HTML deck is a program, so unlike a .pptx it has to be run to be read: its slides are drawn by script, and the
text the audience sees is not in the file.  :class:`Sandbox` runs it so that running it can do nothing outside the
browser's own memory:

* the page is served from a made-up origin (``https://deck.livedeck.invalid/``) by the browser's own request
  interception: the file's bytes never go through a socket, and every other request that gets as far as the network
  layer (a navigation, a download, a window) is refused there;
* the page's Content-Security-Policy allows ``data:`` and ``blob:`` only, so a fetch, a WebSocket, an EventSource, a
  beacon, a picture, a script, a stylesheet, a font or a frame to any address is refused by the browser before it is
  sent; :meth:`Sandbox.reached` lists the addresses (scheme and host only, never a path or a token) the page reached
  for, from both layers;
* the whole browser sends what is left to a proxy that is not there (loopback included), resolves no name, opens no
  new window, denies downloads and permissions, and answers every ``alert`` and ``confirm`` itself;
* WebRTC is switched off, and a fresh profile (removed on close) holds nothing of the user's;
* time is the importer's: ``performance.now``, ``Date``, ``setTimeout``, ``setInterval`` and animation frames all run on one
  clock that moves only when the importer moves it, and ``Math.random`` is seeded (``PRELUDE``), so the same file gives
  the same pictures and the same deck on a fast machine and a slow one.

Chrome is driven over the DevTools protocol on a pipe (``--remote-debugging-pipe``: two inherited file descriptors,
no port, no WebSocket), with the standard library only.  The file is read as bytes and never opened by a path the
page could see.
"""
from __future__ import annotations

import base64
import json
import os
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import chrome

ORIGIN = "https://deck.livedeck.invalid/"
DOCUMENT_URL = ORIGIN + "deck.html"
CSP = ("default-src data: blob: 'unsafe-inline' 'unsafe-eval'; connect-src data: blob:; form-action 'none'; "
       "frame-src 'none'; object-src 'none'; base-uri 'none'")

#: Runs in the page before any of its own script: one clock that only ``__ldAdvance(ms)`` moves (``performance.now``,
#: ``Date``, timers, intervals, idle callbacks and animation frames, one frame per 100 ms of it, all run in the order of
#: their due times), a seeded ``Math.random``, animation and transitions off, no WebRTC.  A canvas drawn from the clock is
#: the same picture at the same moment on every run.
PRELUDE = r"""
(() => {
  let seed = 0x5eed1234;
  Math.random = () => { seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  // time is the importer's: performance.now, Date, timers and animation frames all run on one clock that moves only in __ldAdvance
  const T0 = 1767225600000;
  let clock = 0, seq = 0;
  const timers = new Map();
  Object.defineProperty(window, '__ldClock', { get: () => clock });
  performance.now = () => clock;
  const NativeDate = Date;
  class FrozenDate extends NativeDate {
    constructor(...a) { if (a.length) super(...a); else super(T0 + clock); }
    static now() { return T0 + clock; }
  }
  window.Date = FrozenDate;
  const FRAME = 100;                                  // an animation frame every 100 ms of the page's time
  const add = (fn, due, args, every, frame) => { const id = ++seq; timers.set(id, { id, fn, due, args, every, frame }); return id; };
  const callable = (fn) => typeof fn === 'function' ? fn : () => (0, eval)(String(fn));
  window.setTimeout = (fn, d = 0, ...a) => add(callable(fn), clock + Math.max(0, +d || 0), a, 0, false);
  window.setInterval = (fn, d = 0, ...a) => { const e = Math.max(1, +d || 0); return add(callable(fn), clock + e, a, e, false); };
  window.clearTimeout = window.clearInterval = (id) => { timers.delete(id); };
  window.requestAnimationFrame = (cb) => add(cb, clock + FRAME - (clock % FRAME), [], 0, true);
  window.cancelAnimationFrame = (id) => { timers.delete(id); };
  window.requestIdleCallback = (cb) => add(() => cb({ didTimeout: false, timeRemaining: () => 10 }), clock + 1, [], 0, false);
  window.cancelIdleCallback = (id) => { timers.delete(id); };
  window.__ldAdvance = (ms) => {
    const target = clock + ms;
    for (let guard = 0; guard < 200000; guard++) {
      let next = null;
      for (const t of timers.values()) if (t.due <= target && (!next || t.due < next.due || (t.due === next.due && t.id < next.id))) next = t;
      if (!next) break;
      clock = Math.max(clock, next.due);
      if (next.every) next.due = clock + next.every; else timers.delete(next.id);
      try { next.frame ? next.fn(clock) : next.fn(...next.args); } catch (e) { setTimeout(() => { throw e; }, 0); }
    }
    clock = target;
  };
  // what the page's security policy refused before a request was made (a WebSocket, a fetch, a picture): the addresses it reached for
  window.__ldBlocked = [];
  document.addEventListener('securitypolicyviolation', (e) => { if (/^[a-z][a-z0-9+.-]*:\/\//i.test(e.blockedURI)) window.__ldBlocked.push(e.blockedURI); }, true);
  for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel', 'RTCSessionDescription']) {
    try { Object.defineProperty(window, name, { value: undefined, configurable: true }); } catch (e) { /* kept */ }
  }
  const style = document.createElement('style');
  style.id = '__ld_still';
  style.textContent = '*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important;scroll-behavior:auto!important}';
  const put = () => (document.head || document.documentElement).appendChild(style);
  if (document.documentElement) put(); else document.addEventListener('DOMContentLoaded', put);
})();
"""


class SandboxError(RuntimeError):
    pass


def origin_of(url: str) -> str:
    """``scheme://host[:port]`` of an address: what the importer keeps of a request it refused (a path or a query may
    hold a token, and nothing needs it)."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}" if parts.netloc else url.split(",", 1)[0][:20]


class Sandbox:
    """One headless Chrome page that runs an HTML file with no access to anything.  Use as a context manager."""

    def __init__(self, size: tuple[int, int] = (1920, 1080), browser: str | None = None):
        if os.name != "posix":
            raise SandboxError("the HTML import drives Chrome over a pipe, which needs macOS or Linux")
        self.size = size
        self.refused: list[str] = []
        self.messages: list[str] = []                 # the page's console errors and uncaught exceptions
        self._events: list[dict] = []
        self._responses: dict[int, dict] = {}
        self._buf = b""
        self._n = 0
        self._html = b""
        self._loaded = False
        self._crashed = False
        self._proc: subprocess.Popen | None = None
        self._profile = Path(tempfile.mkdtemp(prefix="livedeck-html-"))
        try:
            self._start(browser or chrome.find_browser())
        except BaseException:
            self.close()
            raise

    # ------------------------------------------------------------------------------------------------ process ---
    def _start(self, exe: str) -> None:
        r_cmd, w_cmd = os.pipe()                      # we write w_cmd; Chrome reads r_cmd as its file descriptor 3
        r_out, w_out = os.pipe()                      # Chrome writes w_out as its descriptor 4; we read r_out
        w, h = self.size
        args = ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", f"--user-data-dir={self._profile}",
                "--remote-debugging-pipe", "--hide-scrollbars", "--mute-audio", "--block-new-web-contents",
                "--disable-background-networking", "--disable-sync", "--disable-component-update", "--no-pings",
                "--disable-breakpad", "--disable-default-apps", "--disable-extensions",
                "--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--force-device-scale-factor=1",
                f"--window-size={w},{h}", "about:blank"]
        try:
            # a shell puts the two pipes on descriptors 3 and 4 and becomes Chrome (no preexec_fn: safe beside threads)
            self._proc = subprocess.Popen(["/bin/sh", "-c", f'exec "$0" "$@" 3<&{r_cmd} 4>&{w_out}', exe, *args],
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          pass_fds=(r_cmd, w_out))
        finally:
            os.close(r_cmd)
            os.close(w_out)
        self._w = os.fdopen(w_cmd, "wb", buffering=0)
        self._r = os.fdopen(r_out, "rb", buffering=0)
        target = None
        for _ in range(100):
            targets = self._browser_call("Target.getTargets")["targetInfos"]
            target = next((t for t in targets if t["type"] == "page"), None)
            if target:
                break
            time.sleep(0.1)
        if target is None:
            raise SandboxError("Chrome opened no page")
        self._session = self._browser_call("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})["sessionId"]
        for method, params in (("Page.enable", {}), ("Runtime.enable", {}), ("Network.enable", {}),
                               ("Network.setCacheDisabled", {"cacheDisabled": True}),
                               ("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": False}),
                               ("Page.addScriptToEvaluateOnNewDocument", {"source": PRELUDE}),
                               ("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})):
            self.call(method, params)
        self._browser_call("Browser.setDownloadBehavior", {"behavior": "deny"})

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                self._browser_call("Browser.close", timeout=3)
            except Exception:                         # noqa: BLE001 - it is going away either way
                pass
            for stream in (getattr(self, "_w", None), getattr(self, "_r", None)):
                try:
                    stream and stream.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        shutil.rmtree(self._profile, ignore_errors=True)

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------------------------------------ protocol ---
    def _read(self, timeout: float) -> dict:
        end = time.time() + timeout
        while b"\0" not in self._buf:
            left = end - time.time()
            if left <= 0:
                raise TimeoutError
            if select.select([self._r], [], [], left)[0]:
                chunk = self._r.read(1 << 20)
                if not chunk:
                    raise SandboxError("Chrome closed the connection" + (" (the page crashed)" if self._crashed else ""))
                self._buf += chunk
        raw, _, self._buf = self._buf.partition(b"\0")
        return json.loads(raw)

    def _send(self, method: str, params: dict | None, session: str | None) -> int:
        self._n += 1
        message = {"id": self._n, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            self._w.write(json.dumps(message).encode() + b"\0")
        except (BrokenPipeError, OSError):
            raise SandboxError("Chrome is gone") from None
        return self._n

    def _wait_for(self, mid: int, method: str, timeout: float) -> dict:
        end = time.time() + timeout
        while mid not in self._responses:
            try:
                message = self._read(max(0.0, end - time.time()))
            except TimeoutError:
                raise SandboxError(f"Chrome did not answer {method} in {timeout:g} s") from None
            if "id" in message:
                self._responses[message["id"]] = message
            else:
                self._event(message)
        answer = self._responses.pop(mid)
        if "error" in answer:
            raise SandboxError(f"{method}: {answer['error'].get('message', answer['error'])}")
        return answer.get("result", {})

    def _browser_call(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        return self._wait_for(self._send(method, params, None), method, timeout)

    def call(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        return self._wait_for(self._send(method, params, self._session), method, timeout)

    def _event(self, message: dict) -> None:
        method, params = message.get("method"), message.get("params") or {}
        if method == "Fetch.requestPaused":
            request = params["request"]
            if request["url"] == DOCUMENT_URL and request.get("method") == "GET" and not params.get("responseStatusCode"):
                headers = [{"name": "Content-Type", "value": "text/html; charset=utf-8"}, {"name": "Content-Security-Policy", "value": CSP},
                           {"name": "Cache-Control", "value": "no-store"}]
                self._send("Fetch.fulfillRequest", {"requestId": params["requestId"], "responseCode": 200, "responseHeaders": headers,
                                                   "body": base64.b64encode(self._html).decode()}, self._session)
            else:
                self.refused.append(origin_of(request["url"]))
                self._send("Fetch.failRequest", {"requestId": params["requestId"], "errorReason": "BlockedByClient"}, self._session)
        elif method == "Page.javascriptDialogOpening":
            self._send("Page.handleJavaScriptDialog", {"accept": False}, self._session)
        elif method == "Page.loadEventFired":
            self._loaded = True
        elif method == "Inspector.targetCrashed":
            self._crashed = True
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            self.messages.append((details.get("exception", {}).get("description") or details.get("text") or "")[:200])
        elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            self.messages.append(" ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", []))[:200])

    def reached(self) -> list[str]:
        """The addresses the page reached for (origins, in the order first seen): refused at the network layer or by the
        page's security policy.  Every one of them was refused."""
        try:
            blocked = self.eval("window.__ldBlocked ? window.__ldBlocked.slice() : []") or []
        except SandboxError:                          # the page was replaced by a refused navigation
            blocked = []
        return list(dict.fromkeys(self.refused + [origin_of(u) for u in blocked]))

    def pump(self, seconds: float) -> None:
        """Let the page run (and the protocol deliver events) for ``seconds`` of real time."""
        end = time.time() + seconds
        while True:
            left = end - time.time()
            if left <= 0:
                return
            try:
                message = self._read(left)
            except TimeoutError:
                return
            if "id" in message:
                self._responses[message["id"]] = message
            else:
                self._event(message)

    # ---------------------------------------------------------------------------------------------- the page ---
    def load(self, html: bytes, timeout: float = 30.0) -> None:
        """Load the file (bytes) as the page and wait for its load event, its fonts and two animation frames."""
        self._html, self._loaded = html, False
        self.call("Page.navigate", {"url": DOCUMENT_URL})
        end = time.time() + timeout
        while not self._loaded:
            if time.time() > end:
                raise SandboxError(f"the page did not finish loading in {timeout:g} s")
            self.pump(0.05)
        self.settle(500)

    def eval(self, expression: str, timeout: float = 60):
        """The value of a JavaScript expression in the page (a promise is awaited); raises when it throws."""
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True}, timeout)
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise SandboxError("in the page: " + (details.get("exception", {}).get("description") or details.get("text") or "error")[:300])
        return result["result"].get("value")

    def advance(self, ms: float) -> None:
        """Move the page's clock forward by ``ms``: its timers and animation frames due in that time run now, in order."""
        self.eval(f"window.__ldAdvance({float(ms)})")

    def settle(self, ms: float = 400) -> None:
        """Let the page run ``ms`` of its own time, then wait (in real time) for the pictures and fonts it asked for."""
        self.advance(ms)
        self.pump(0.03)
        self.eval("Promise.all([...document.images].map((i) => i.complete ? 1 : i.decode().catch(() => 1)))"
                  ".then(() => document.fonts ? document.fonts.ready : 1).then(() => 1)")
        self.advance(100)

    def press(self, key: str = "ArrowRight") -> None:
        codes = {"ArrowRight": 39, "ArrowLeft": 37, "PageDown": 34, "PageUp": 33, "Space": 32, " ": 32, "Enter": 13, "Home": 36}
        code = codes.get(key, 0)
        base = {"key": " " if key == "Space" else key, "code": "Space" if key in ("Space", " ") else key,
                "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code}
        self.call("Input.dispatchKeyEvent", dict(base, type="rawKeyDown"))
        self.call("Input.dispatchKeyEvent", dict(base, type="keyUp"))

    def screenshot(self, clip: tuple[float, float, float, float] | None = None, scale: float = 1.0, transparent: bool = False) -> bytes:
        """A PNG of the viewport, or of ``clip`` (x, y, w, h in CSS px) at ``scale`` pixels per CSS px."""
        if transparent:
            self.call("Emulation.setDefaultBackgroundColorOverride", {"color": {"r": 0, "g": 0, "b": 0, "a": 0}})
        try:
            params: dict = {"format": "png", "fromSurface": True}
            if clip:
                x, y, w, h = clip
                params["clip"] = {"x": x, "y": y, "width": max(w, 1), "height": max(h, 1), "scale": scale}
            data = self.call("Page.captureScreenshot", params)["data"]
        finally:
            if transparent:
                self.call("Emulation.setDefaultBackgroundColorOverride", {})
        return base64.b64decode(data)
