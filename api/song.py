from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import base64
import json
import os
import re
import subprocess
import tempfile
import requests
import urllib3
import imageio_ffmpeg

urllib3.disable_warnings()


def _fetch_jiosaavn(query: str, out_base: str):
    clean_q = re.sub(r"^(ytsearch\d*:|scsearch\d*:)", "", query, flags=re.I).strip()
    for api_base in ("https://saavn.sumit.co/api/search/songs", "https://saavn.dev/api/search/songs"):
        try:
            r = requests.get(api_base, params={"query": clean_q, "limit": 5}, timeout=8, verify=False)
            if r.status_code != 200:
                continue
            results = (r.json().get("data") or {}).get("results") or []
            for item in results:
                dl_list = item.get("downloadUrl") or []
                if not dl_list:
                    continue
                dl_url = dl_list[-1].get("url") or dl_list[-1].get("link")
                if not dl_url:
                    continue
                title = item.get("name") or clean_q
                ar = requests.get(dl_url, timeout=15, verify=False)
                if ar.status_code == 200 and len(ar.content) > 10000:
                    p = out_base + ".m4a"
                    with open(p, "wb") as fp:
                        fp.write(ar.content)
                    return title, p
        except Exception:
            continue
    return None, None


def _fetch_yt_or_sc(query: str, out_base: str):
    import glob
    import yt_dlp

    class _Quiet:
        def debug(self, m): pass
        def info(self, m): pass
        def warning(self, m): pass
        def error(self, m): pass

    targets = [
        (query if query.startswith("http") else f"ytsearch1:{query}", ["android_vr"]),
        (query if query.startswith("http") else f"ytsearch1:{query}", ["ios"]),
        (f"scsearch1:{query}", None),
    ]
    for target, cl in targets:
        for old in glob.glob(out_base + ".*"):
            try: os.unlink(old)
            except Exception: pass
        opts = {
            "format": "bestaudio/best/worstaudio/best",
            "outtmpl": out_base + ".%(ext)s",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "cachedir": False,
            "logger": _Quiet(),
        }
        if cl:
            opts["extractor_args"] = {"youtube": {"player_client": cl}}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=True)
                if isinstance(info, dict) and "entries" in info:
                    ents = [e for e in (info.get("entries") or []) if e]
                    info = ents[0] if ents else {}
                title = (info or {}).get("title") or query
            files = glob.glob(out_base + ".*")
            if files:
                return title, files[0]
        except Exception:
            continue
    return None, None


def _to_ogg_opus(audio_path: str, max_sec: int = 360) -> bytes:
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ff, "-loglevel", "error", "-i", audio_path,
        "-t", str(max_sec),
        "-vn", "-ac", "1", "-ar", "48000",
        "-c:a", "libopus", "-application", "voip", "-frame_duration", "20",
        "-b:a", "24k", "-cutoff", "8000", "-f", "ogg", "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=25)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(proc.stderr.decode(errors="ignore")[:120] or "ffmpeg convert failed")
    return proc.stdout


class handler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        qs = parse_qs(urlparse(self.path).query)
        q = (qs.get("q") or qs.get("query") or qs.get("song") or [""])[0].strip()
        if not q:
            return self._send_json(400, {"success": False, "error": "Missing ?q=song_name"})

        fd, tmp_base = tempfile.mkstemp(dir="/tmp")
        os.close(fd)
        try:
            os.unlink(tmp_base)
        except Exception:
            pass

        audio_file = None
        try:
            # ১) প্রথমে JioSaavn (আল্ট্রা ফাস্ট, বট-চেক নেই)
            title, audio_file = _fetch_jiosaavn(q, tmp_base)
            # ২) না পেলে YouTube / SoundCloud
            if not audio_file:
                title, audio_file = _fetch_yt_or_sc(q, tmp_base)
            if not audio_file or not os.path.exists(audio_file):
                return self._send_json(404, {"success": False, "error": "Song not found"})

            ogg_bytes = _to_ogg_opus(audio_file, max_sec=360)
            return self._send_json(200, {
                "success": True,
                "title": str(title or q),
                "ogg_b64": base64.b64encode(ogg_bytes).decode("ascii"),
            })
        except Exception as e:
            return self._send_json(500, {"success": False, "error": str(e)[:120]})
        finally:
            if audio_file and os.path.exists(audio_file):
                try: os.unlink(audio_file)
                except Exception: pass
