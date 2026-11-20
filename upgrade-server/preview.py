#!/usr/bin/env python3
"""Local HTTP preview and test fixture; production uses generated static files."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_metadata as ota

WEB = Path(__file__).parent / 'web'


def releases(root, filters):
    result = []
    for path in sorted(root.glob('releases/*/*/*/manifest.json')):
        if path.is_symlink():
            continue
        manifest = ota.validate(ota.loads(path.read_bytes()))
        if any(str(manifest[key]) != value for key, value in filters.items()):
            continue
        result.append({key: manifest[key] for key in ('device', 'arch', 'platform', 'layout_version', 'layout', 'adapter', 'channel', 'version', 'kernel', 'published_at', 'notes')}
                      | {'manifest': '/' + str(path.relative_to(root)), 'artifact': manifest['artifact']})
    # Publication order is authoritative; version strings need no lexical comparison.
    result.sort(key=lambda value: (value['published_at'], value['version']), reverse=True)
    for release in result:
        release['notes'] = release['notes'][:1024]
    return result[:100]


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, root, **kwargs):
        self.root = Path(root).resolve()
        super().__init__(*args, directory=str(self.root), **kwargs)

    def do_GET(self):
        self.route(False)

    def do_HEAD(self):
        self.route(True)

    def route(self, head):
        parsed = urlsplit(self.path)
        if parsed.path == '/api/v1/releases':
            try:
                query = parse_qs(parsed.query, strict_parsing=True)
                keys = {'device', 'arch', 'platform', 'layout_version', 'layout', 'adapter', 'channel'}
                ota.require(set(query) <= keys and all(len(v) == 1 for v in query.values()), 'Invalid release filters')
                data = {'schema_version': 2, 'releases': releases(self.root, {k: v[0] for k, v in query.items()})}
                raw = (json.dumps(data, ensure_ascii=False) + '\n').encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Cache-Control', 'no-cache')
                self.end_headers()
                if not head:
                    self.wfile.write(raw)
            except (ValueError, OSError, KeyError) as error:
                self.send_error(400, str(error))
            return
        webfiles = {'/': 'index.html', '/style.css': 'style.css', '/app.js': 'app.js'}
        if parsed.path in webfiles:
            path = WEB / webfiles[parsed.path]
            raw = path.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', {'html': 'text/html; charset=utf-8', 'css': 'text/css', 'js': 'text/javascript'}[path.suffix[1:]])
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            if not head:
                self.wfile.write(raw)
            return
        try:
            decoded = unquote(parsed.path)
            ota.release_path(decoded)
            path = self.root / unquote(parsed.path).lstrip('/')
            ota.require(path.is_file() and self.root in path.resolve().parents
                        and not any(p.is_symlink() for p in (path, *path.parents)), 'Unknown release file')
            ota.require(path.name in ('manifest.json', 'sha256sums') or path.name.startswith('one-kvm-os_') and path.name.endswith(('.json', '.img', '.img.xz')), 'Unknown release file')
        except ValueError:
            self.send_error(404)
            return
        if head:
            super().do_HEAD()
        else:
            super().do_GET()

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
        super().end_headers()


def serve(root, host='127.0.0.1', port=8090):
    return ThreadingHTTPServer((host, port), partial(Handler, root=root))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8090)
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    with serve(args.root, args.host, args.port) as server:
        print(f'Release website listening on http://{args.host}:{server.server_port}', flush=True)
        server.serve_forever()
