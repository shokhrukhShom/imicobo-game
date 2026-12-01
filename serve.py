#!/usr/bin/env python3
"""Local server for Karaoke Studio.

Sends the cross-origin isolation headers that let the vocal separator use
multiple CPU threads (4-8x faster when no GPU is available), and lets the
browser cache the AI models between visits.

Usage:  python3 serve.py [port]
Then open http://localhost:8000/karaoke-studio.html
"""
import http.server
import os
import sys

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8000


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "credentialless")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


os.chdir(os.path.dirname(os.path.abspath(__file__)))
print(f"Karaoke Studio running at http://localhost:{PORT}/karaoke-studio.html  (Ctrl+C to stop)")
http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
