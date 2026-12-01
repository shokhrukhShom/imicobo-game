#!/usr/bin/env python3
"""
devserve.py — run the whole iMicobo site locally on one origin.

Serves the static files (pages, songs, covers, bg video, characters) AND
forwards the API / WebRTC-signaling paths to relay.py — so the game's song
list, pairing and scoring all work from one http://localhost address.

Run two terminals from inside the site folder (where relay.py + index.html are):

    python3 relay.py                 # terminal 1  (API + signaling, port 8080)
    python3 devserve.py              # terminal 2  (the site, port 8000)

Then open  http://localhost:8000/

Options:
    python3 devserve.py 9000         # serve on a different port
    RELAY_PORT=8081 python3 devserve.py   # if you started the relay on another port
"""
import http.server, socketserver, urllib.request, urllib.error, os, sys

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
RELAY = "http://127.0.0.1:" + os.environ.get("RELAY_PORT", "8080")
# paths that belong to the relay (everything else is a static file)
API = ("/session", "/join", "/offer", "/answer", "/cancel", "/j", "/api/")

class Handler(http.server.SimpleHTTPRequestHandler):
    def _is_api(self):
        return self.path.split("?")[0].startswith(API) or self.path.startswith(API)

    def _proxy(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(length) if length else None
            req = urllib.request.Request(RELAY + self.path, data=body, method=self.command)
            for k, v in self.headers.items():
                if k.lower() not in ("host", "content-length"):
                    req.add_header(k, v)
            with urllib.request.urlopen(req, timeout=30) as r:
                self.send_response(r.status)
                for k, v in r.getheaders():
                    if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                        self.send_header(k, v)
                data = r.read()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            data = e.read()
            self.send_response(e.code)
            self.send_header("Content-Type", e.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as ex:
            msg = ("Relay not reachable at %s — is `python3 relay.py` running?\n%s"
                   % (RELAY, ex)).encode()
            self.send_response(502)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

    def do_GET(self):
        if self._is_api():
            return self._proxy()
        return super().do_GET()

    def do_POST(self):
        if self._is_api():
            return self._proxy()
        self.send_error(405, "Only API paths accept POST")

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

os.chdir(os.path.dirname(os.path.abspath(__file__)))
print("iMicobo dev site:  http://localhost:%d/   (API → %s)   Ctrl+C to stop" % (PORT, RELAY))
Server(("0.0.0.0", PORT), Handler).serve_forever()
