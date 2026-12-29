"""Local Kingmaker companion. Run with python companion.py."""
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import urlopen
from urllib.parse import urlsplit
import sys
import campaign
from atlas_data import project

PORT = 18731
URL = f"http://127.0.0.1:{PORT}/"
FILES = {"/relief.jpg":("relief.jpg","image/jpeg"),"/":("index.html","text/html"),"/atlas.css":("atlas.css","text/css"),
         "/atlas.js":("atlas.js","text/javascript")}

def snapshot():
    current = campaign.resume(campaign.SAVES)
    if current["revision"] < 299:
        raise ValueError("Atlas requires revision 299 or newer")
    state = current["state"]
    return dict(schema="kingmaker.atlas.v1",revision=current["revision"],time=state["time"],
                grid=dict(layout="pointy-axial",origin="oleg",milesAcross=12),
                **project(state["map"]))

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}",f"localhost:{PORT}"):
            return self.send_error(403)
        path = urlsplit(self.path).path
        try:
            if path == "/api/v1/atlas":
                body = json.dumps(snapshot()).encode()
                mime = "application/json"
            elif path in FILES:
                name, mime = FILES[path]
                body = (campaign.ROOT/"atlas"/name).read_bytes()
            else:
                return self.send_error(404)
        except Exception:
            return self.send_error(503,"Check campaign save")
        self.send_response(200)
        self.send_header("Content-Type",mime if mime.startswith("image/") else mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'self'; frame-ancestors 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self,*args):
        pass

if __name__ == "__main__":
    try:
        server = ThreadingHTTPServer(("127.0.0.1",PORT),Handler)
    except OSError:
        with urlopen(URL+"api/v1/atlas",timeout=3) as reply:
            if json.load(reply)["schema"] != "kingmaker.atlas.v1":
                raise RuntimeError("Port in use")
        webbrowser.open(URL)
    else:
        if "--quiet" not in sys.argv:
            threading.Timer(.4,webbrowser.open,args=(URL,)).start()
        server.serve_forever()
