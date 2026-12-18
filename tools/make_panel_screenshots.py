"""Retake the control panel screenshots of the documentation (docs/images/panel-*.png).

Development tool, Windows only: it drives a headless Microsoft Edge over the
DevTools protocol, so the pictures look like the panel does on the show laptop.

    python tools/make_panel_screenshots.py DEMO OUT            the pages
    python tools/make_panel_screenshots.py DEMO OUT --live     Live and Logs

DEMO is a folder with a show to photograph: show.yaml, its media folder and a
working mpv (mpv/mpv.exe). The pictures in the repository show six songs made
with ``tools/make_test_clips.py demo`` (01-opening, 02-second, 03-ballad, the
same three copied as 04-anthem, 05-nightfall, 06-finale, and filler-loop).

--live starts the show for about 20 seconds: it plays on the stage screen
(with one screen and ``stage.screen: 0`` it covers that screen). Run it with
the Python that has aethra importable (the bundle's python\\python.exe).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PANEL_PORT = 8790
DEBUG_PORT = 9333
PAGES = ("playlist", "transitions", "backgrounds", "stage", "inputs", "media", "checks", "codec", "windows")


class Cdp:
    """Just enough of a WebSocket client to talk to the browser."""

    def __init__(self, url: str) -> None:
        host, rest = url[len("ws://"):].split("/", 1)
        name, port = host.split(":")
        self.sock = socket.create_connection((name, int(port)))
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        if b" 101 " not in buf.split(b"\r\n")[0]:
            raise ConnectionError(buf.decode(errors="replace"))
        self.buf = buf.split(b"\r\n\r\n", 1)[1]
        self.count = 0

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("the browser closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _message(self) -> dict:
        data = b""
        while True:
            first, second = self._read(2)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(length)
            if first & 0x0F in (0, 1, 2):  # continuation, text, binary
                data += payload
                if first & 0x80:
                    return json.loads(data)

    def call(self, method: str, **params: object) -> dict:
        self.count += 1
        raw = json.dumps({"id": self.count, "method": method, "params": params}).encode()
        if len(raw) < 126:
            head = bytes([0x81, 0x80 | len(raw)])
        elif len(raw) < 65536:
            head = bytes([0x81, 0x80 | 126]) + struct.pack(">H", len(raw))
        else:
            head = bytes([0x81, 0x80 | 127]) + struct.pack(">Q", len(raw))
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(raw)))
        while True:
            msg = self._message()
            if msg.get("id") == self.count:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["result"]

    def js(self, expression: str) -> object:
        result = self.call("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result["result"].get("value")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("demo", help="folder with the show to photograph (show.yaml, media, mpv)")
    parser.add_argument("out", help="folder for the pictures")
    parser.add_argument("--live", action="store_true", help="start the show and take the Live and Logs pages")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Windows only (the pictures are taken with Microsoft Edge)")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{PANEL_PORT}"
    panel = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "aethra", "gui", str(Path(args.demo) / "show.yaml"),
                              "--port", str(PANEL_PORT), "--no-window"])
    edge = None
    call = None
    data = None
    try:
        time.sleep(2.5)
        token = re.search(r'AETHRA_TOKEN = "([^"]+)"', urllib.request.urlopen(base + "/").read().decode()).group(1)

        def call(path: str, body: object = None) -> dict:
            request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                             headers={"X-Aethra-Token": token, "Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(request).read())

        data = call("/api/config")["data"]
        # Clip lengths and formats, so that the playlist and the media page show them.
        call("/api/probe", {"data": data, "files": [f["name"] for f in call("/api/media", {"data": data})["files"]]})
        for _ in range(60):
            media = call("/api/media", {"data": data})
            if all(f["probe"] and not f["probe"].get("pending") for f in media["files"]):
                break
            time.sleep(1)

        exe = os.path.join(os.environ["ProgramFiles(x86)"], r"Microsoft\Edge\Application\msedge.exe")
        profile = tempfile.mkdtemp(prefix="aethra-screenshots-")
        edge = subprocess.Popen([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                                 "--window-size=1440,900", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
                                 f"--user-data-dir={profile}", "--no-first-run", base + "/"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        target = None
        for _ in range(40):
            try:
                pages = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json").read())
                target = next(p for p in pages if p["type"] == "page")
                break
            except (OSError, StopIteration):
                time.sleep(0.5)
        if target is None:
            raise SystemExit("Microsoft Edge did not start")
        cdp = Cdp(target["webSocketDebuggerUrl"])
        cdp.call("Emulation.setDeviceMetricsOverride", width=1440, height=900, deviceScaleFactor=1, mobile=False)
        time.sleep(2)

        def page(name: str) -> None:
            cdp.js(f"go('{name}')")
            time.sleep(1.5)

        def shot(name: str) -> None:
            picture = cdp.call("Page.captureScreenshot", format="png")["data"]
            (out / f"panel-{name}.png").write_bytes(base64.b64decode(picture))
            print("shot", name, flush=True)

        if not args.live:
            for name in PAGES:
                page(name)
                shot(name)
            # The file dialog: several clips for the playlist.
            page("playlist")
            cdp.js("[...document.querySelectorAll('button')].find(b => b.textContent.includes('Add files')).click()")
            time.sleep(1.2)
            cdp.js("[...document.querySelectorAll('#modal-body .entry input')].slice(0, 3).forEach(c => c.click())")
            time.sleep(0.5)
            shot("file-dialog")
        else:
            print(call("/api/show/start", {"test_mode": False, "fresh": True}))
            for _ in range(60):
                status = call("/api/status")
                if status.get("running") and status.get("mode") == "intro":
                    break
                time.sleep(0.5)
            time.sleep(2)
            call("/api/show/command", {"data": data, "name": "go"})
            time.sleep(5)
            call("/api/show/command", {"data": data, "name": "go"})
            time.sleep(6)
            page("live")
            shot("live")
            call("/api/show/stop", {"data": data})
            for _ in range(30):
                if not call("/api/status").get("running"):
                    break
                time.sleep(0.5)
            time.sleep(1)
            page("playlist")
            page("logs")
            time.sleep(2)
            shot("logs")
    finally:
        try:
            if args.live and call is not None and call("/api/status").get("running"):
                call("/api/show/stop", {"data": data})
                time.sleep(3)
        except Exception as exc:  # the show must not be left running on the screen
            print("stopping the show failed:", exc)
        if edge is not None:
            subprocess.run(["taskkill", "/PID", str(edge.pid), "/T", "/F"], capture_output=True)
        panel.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
