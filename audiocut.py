#!/usr/bin/env python3
"""Audio Cut — repérer des extraits dans de longs enregistrements de mix et les réassembler.

Usage : audiocut.py [DOSSIER] [--port 8765]
Sert une UI locale (127.0.0.1) ; tout le traitement lourd passe par ffmpeg.
"""
import argparse, array, hashlib, json, os, re, subprocess, sys, threading, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

EXTS = {'.wav', '.flac', '.mp3', '.aif', '.aiff', '.ogg', '.m4a', '.opus', '.wma', '.aac'}
FORMATS = {  # clé UI -> (extension, options ffmpeg)
    'wav24': ('wav', ['-c:a', 'pcm_s24le']),
    'wav16': ('wav', ['-c:a', 'pcm_s16le']),
    'flac': ('flac', ['-c:a', 'flac', '-sample_fmt', 's32']),
    'aiff': ('aiff', ['-c:a', 'pcm_s24be']),
    'alac': ('m4a', ['-c:a', 'alac']),
    'mp3': ('mp3', ['-c:a', 'libmp3lame', '-b:a', '320k']),
    'aac': ('m4a', ['-c:a', 'aac', '-b:a', '256k']),
    'ogg': ('ogg', ['-c:a', 'libvorbis', '-q:a', '8']),
    'opus': ('opus', ['-c:a', 'libopus', '-b:a', '192k']),
}
PEAK_RATE = 100          # colonnes de peaks par seconde
DECODE_RATE = 8000       # taux de décodage pour calculer les peaks
CACHE = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'audio-cut'
HERE = Path(__file__).resolve().parent
ROOT: Path = Path.cwd()
_locks: dict = {}
_probe: dict = {}


def safe(rel: str) -> Path:
    p = (ROOT / rel).resolve()
    if ROOT != p and ROOT not in p.parents:
        raise PermissionError(rel)
    return p


def duration(p: Path) -> float:
    key = (str(p), p.stat().st_mtime)
    if key not in _probe:
        out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                              '-of', 'default=nw=1:nk=1', str(p)], capture_output=True, text=True).stdout
        try:
            _probe[key] = float(out.strip())
        except ValueError:
            _probe[key] = 0.0
    return _probe[key]


def list_files():
    out = []
    for p in sorted(ROOT.rglob('*')):
        if p.suffix.lower() in EXTS and p.is_file() and p.relative_to(ROOT).parts[0] != 'extraits':
            out.append({'f': str(p.relative_to(ROOT)), 'dur': duration(p), 'size': p.stat().st_size})
    return out


def peaks(p: Path) -> bytes:
    st = p.stat()
    h = hashlib.sha1(f'{p}|{st.st_size}|{st.st_mtime}|{PEAK_RATE}'.encode()).hexdigest()
    cf = CACHE / f'{h}.peaks'
    lock = _locks.setdefault(h, threading.Lock())
    with lock:
        if cf.exists():
            return cf.read_bytes()
        proc = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', str(p), '-ac', '1', '-ar', str(DECODE_RATE),
                                 '-f', 's16le', '-'], stdout=subprocess.PIPE)
        step = DECODE_RATE // PEAK_RATE
        out = bytearray()
        rest = b''
        while True:
            chunk = proc.stdout.read(step * 2 * 4096)
            if not chunk:
                break
            data = rest + chunk
            usable = len(data) - len(data) % (step * 2)
            rest = data[usable:]
            a = array.array('h')
            a.frombytes(data[:usable])
            for i in range(0, len(a), step):
                s = a[i:i + step]
                out.append((min(s) >> 8) & 0xFF)
                out.append((max(s) >> 8) & 0xFF)
        proc.wait()
        CACHE.mkdir(parents=True, exist_ok=True)
        cf.write_bytes(bytes(out))
        return bytes(out)


def render(job: dict) -> dict:
    clips = job['clips']
    if not clips:
        raise ValueError('aucun extrait')
    xf = max(0.0, float(job.get('xfade', 0)))
    fmt = job.get('format', 'wav24')
    if fmt not in FORMATS:
        fmt = 'wav24'
    name = re.sub(r'[^\w\-. ]+', '_', job.get('name') or 'extraits').strip() or 'extraits'
    outdir = ROOT / 'extraits'
    outdir.mkdir(exist_ok=True)
    ext, codec = FORMATS[fmt]
    out = outdir / f'{name}.{ext}'
    n = 1
    while out.exists():
        n += 1
        out = outdir / f'{name} ({n}).{ext}'

    args = ['ffmpeg', '-v', 'error', '-y']
    filt = []
    for i, c in enumerate(clips):
        s, e = float(c['start']), float(c['end'])
        d = e - s
        if d <= 0:
            raise ValueError(f'extrait {i + 1} : durée nulle')
        args += ['-ss', f'{s:.4f}', '-t', f'{d:.4f}', '-i', str(safe(c['f']))]
        chain = f'[{i}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo'
        fi, fo = float(c.get('fadeIn', 0) or 0), float(c.get('fadeOut', 0) or 0)
        # micro-fondus anti-clic si pas de fondu ni de crossfade
        fi = fi if fi > 0 else (0 if (xf and i > 0) else 0.005)
        fo = fo if fo > 0 else (0 if (xf and i < len(clips) - 1) else 0.005)
        if fi:
            chain += f',afade=t=in:st=0:d={min(fi, d / 2):.4f}'
        if fo:
            chain += f',afade=t=out:st={max(0, d - min(fo, d / 2)):.4f}:d={min(fo, d / 2):.4f}'
        g = float(c.get('gain', 1) or 1)
        if g != 1:
            chain += f',volume={g:.4f}'
        filt.append(chain + f'[c{i}]')
    if len(clips) == 1:
        last = 'c0'
    elif xf > 0:
        last = 'c0'
        for i in range(1, len(clips)):
            d = min(xf, float(clips[i - 1]['end']) - float(clips[i - 1]['start']),
                    float(clips[i]['end']) - float(clips[i]['start'])) * 0.99
            filt.append(f'[{last}][c{i}]acrossfade=d={d:.4f}:c1=qsin:c2=qsin[x{i}]')
            last = f'x{i}'
    else:
        filt.append(''.join(f'[c{i}]' for i in range(len(clips))) + f'concat=n={len(clips)}:v=0:a=1[cat]')
        last = 'cat'
    args += ['-filter_complex', ';'.join(filt), '-map', f'[{last}]']
    args += codec
    args.append(str(out))
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-2000:])
    (outdir / f'{out.stem}.json').write_text(json.dumps(job, indent=2, ensure_ascii=False))
    return {'out': str(out), 'dur': duration(out)}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body: bytes, ctype='application/json', extra=None):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def json(self, obj, code=200):
        self.send(code, json.dumps(obj, ensure_ascii=False).encode())

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == '/':
                return self.send(200, (HERE / 'ui.html').read_bytes(), 'text/html; charset=utf-8')
            if u.path == '/api/files':
                return self.json({'root': str(ROOT), 'files': list_files()})
            if u.path == '/api/peaks':
                return self.send(200, peaks(safe(q['f'][0])), 'application/octet-stream')
            if u.path == '/api/audio':
                return self.stream(safe(q['f'][0]))
            self.send(404, b'{}')
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            self.json({'error': str(e)}, 500)

    do_HEAD = do_GET

    def stream(self, p: Path):
        size = p.stat().st_size
        ctype = {'.wav': 'audio/wav', '.flac': 'audio/flac', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg',
                 '.opus': 'audio/ogg', '.m4a': 'audio/mp4', '.aac': 'audio/aac'}.get(p.suffix.lower(), 'application/octet-stream')
        rng = self.headers.get('Range')
        start, end = 0, size - 1
        if rng and (m := re.match(r'bytes=(\d*)-(\d*)', rng)):
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            elif m.group(2):
                start = size - int(m.group(2))
        length = end - start + 1
        self.send_response(206 if rng else 200)
        self.send_header('Content-Type', ctype)
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(length))
        if rng:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        if self.command == 'HEAD':
            return
        with open(p, 'rb') as fh:
            fh.seek(start)
            while length > 0:
                buf = fh.read(min(1 << 20, length))
                if not buf:
                    break
                self.wfile.write(buf)
                length -= len(buf)

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
            if self.path == '/api/render':
                return self.json(render(body))
            self.send(404, b'{}')
        except Exception as e:
            self.json({'error': str(e)}, 500)


def main():
    global ROOT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('dossier', nargs='?', default='.')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--no-browser', action='store_true')
    a = ap.parse_args()
    ROOT = Path(a.dossier).expanduser().resolve()
    if not ROOT.is_dir():
        sys.exit(f'dossier introuvable : {ROOT}')
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), H)
    url = f'http://127.0.0.1:{a.port}/'
    print(f'Audio Cut — {ROOT}\n→ {url}  (Ctrl+C pour quitter)\nExports dans {ROOT / "extraits"}')
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
