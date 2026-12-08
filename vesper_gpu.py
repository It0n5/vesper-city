#!/usr/bin/env python3
"""Vesper GPU Monitor 1.0.2. Python 3.9+, standard library only.

Reads NVIDIA's nvidia-smi utility; never changes GPU settings. Serves one city
HTML file and a bounded, in-memory telemetry API on the loopback interface.
"""
import argparse
import csv
import errno
import hashlib
from html import escape
from http.client import HTTPConnection
import io
import json
import math
import os
import platform
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PROTOCOL = "vesper-gpu/1"
VERSION = "1.0.2"
DEFAULT_PORT = 9165
CONNECTION_FILE = "Vesper-GPU-connection.json"
CORE_FIELDS = ["index", "uuid", "pci.bus_id", "name", "driver_version",
               "temperature.gpu", "utilization.gpu", "memory.used", "memory.total"]
OPTIONAL_FIELDS = ["power.draw", "power.limit", "fan.speed", "pstate"]
MAX_GPUS = 8
RETENTION_SECONDS = 3600


def is_wsl():
    return bool(os.environ.get("WSL_DISTRO_NAME")) or "microsoft" in platform.release().lower()


def city_path(directory, explicit=None):
    """Allow a user-selected page and the numbered copies made by browsers."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    for name in ("index.html", "Vesper-City.html"):
        if (directory / name).is_file():
            return directory / name
    exact = directory / "index.html"
    copies = sorted(p for p in directory.iterdir()
                    if p.is_file() and p.name.lower().startswith("vesper-city") and p.suffix.lower() == ".html")
    # Never guess which of several different city builds the user intends.
    return copies[0] if len(copies) == 1 else exact


def city_file_status(page):
    try:
        with page.open("rb") as file:
            if not file.read(1):
                return {"available": False, "file": page.name, "error": "The city HTML file is empty."}
        return {"available": True, "file": page.name, "error": None}
    except OSError as exc:
        return {"available": False, "file": page.name,
                "error": "City HTML is missing or unreadable. Extract the entire ZIP into one folder. "
                         "Keep the city page (index.html or Vesper-City.html) beside vesper_gpu.py. " + str(exc)[:220]}


def local_health(port, expected_session=None):
    """Verify this HTTP server is responding, without proxies or GPU calls."""
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        raw = response.read(32769)
        if response.status != 200:
            raise RuntimeError(f"Local server returned HTTP {response.status}. If an older collector is open, close it and run the updated launcher.")
        if len(raw) > 32768:
            raise RuntimeError("The local address returned an unexpected response.")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("protocol") != "vesper-gpu-health/1":
            raise RuntimeError("This port is answering, but it is not the updated Vesper collector.")
        city, gpu_status = data.get("city"), data.get("gpu")
        if (not all(isinstance(data.get(key), str) for key in ("version", "platform", "session"))
                or not isinstance(city, dict) or not isinstance(city.get("available"), bool)
                or not isinstance(city.get("file"), str) or "error" not in city
                or not isinstance(gpu_status, dict) or not isinstance(gpu_status.get("ok"), bool)
                or not isinstance(gpu_status.get("deviceCount"), int) or "error" not in gpu_status):
            raise RuntimeError("The local server returned incomplete diagnostics. Restart the updated collector.")
        if expected_session and data.get("session") != expected_session:
            raise RuntimeError("A different collector is answering on this port.")
        return data
    finally:
        conn.close()


def open_local_browser(url):
    """This function may block, so it is called only on a separate thread."""
    if is_wsl() and not os.environ.get("BROWSER"):
        # Open the Windows browser for a WSL launch, when interop is available.
        # No shell, execution-policy changes, or firewall changes are needed.
        powershell = shutil.which("powershell.exe")
        if not powershell:
            candidate = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
            powershell = str(candidate) if candidate.is_file() else None
        wslview = shutil.which("wslview")
        choices = []
        if powershell:
            choices.append([powershell, "-NoProfile", "-NonInteractive", "-Command",
                            "Start-Process -FilePath '" + url.replace("'", "''") + "'"])
        if wslview:
            choices.append([wslview, url])
        for command in choices:
            try:
                result = subprocess.run(command, capture_output=True, timeout=6, check=False)
                if result.returncode == 0:
                    return True
            except (OSError, subprocess.TimeoutExpired):
                pass
    return webbrowser.open(url, new=2)


def start_browser(url):
    def launch():
        try:
            opened = open_local_browser(url)
            if opened:
                print("[INFO] Browser launch requested. If no tab appeared, paste the Open address into Chrome or Edge.", flush=True)
            else:
                print("[INFO] No default browser could be opened. The server is running. Paste this into your browser:\n" + url, flush=True)
        except Exception as exc:
            # A desktop/browser problem must never stop the telemetry server.
            print("[INFO] Browser did not launch: " + str(exc)[:200] + "\nThe server is running. Open: " + url, flush=True)
    thread = threading.Thread(target=launch, name="browser-launch", daemon=True)
    thread.start()
    return thread


def metric(raw, low=0, high=1e9):
    """Unsupported, malformed, and out-of-range values stay unknown."""
    try:
        value = float(raw.strip())
        return value if math.isfinite(value) and low <= value <= high else None
    except (ValueError, AttributeError):
        return None


def known_text(raw):
    value = raw.strip()
    return "" if value.lower() in ("n/a", "[not supported]", "not supported", "") else value[:160]


def parse_devices(output, fields):
    devices = []
    for row in csv.reader(io.StringIO(output), skipinitialspace=True):
        if not row or all(not cell.strip() for cell in row):
            continue
        if len(row) != len(fields):
            raise ValueError("Unexpected nvidia-smi CSV format. Update your NVIDIA driver.")
        data = dict(zip(fields, row))
        index = metric(data["index"], 0, 1024)
        if index is None or not index.is_integer():
            raise ValueError("nvidia-smi returned an invalid GPU index.")
        identity = known_text(data["uuid"]) or known_text(data["pci.bus_id"]) or "index:" + str(int(index))
        stable_id = "nvidia-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        get = lambda key, high=1e9: metric(data.get(key, ""), 0, high)
        used, total = get("memory.used"), get("memory.total")
        if total == 0:
            total = None
        if used is not None and total is not None and used > total:
            used = None
        devices.append({
            "id": stable_id, "index": int(index), "name": known_text(data["name"]) or "NVIDIA GPU",
            "vendor": "NVIDIA", "driver": known_text(data["driver_version"]),
            "identityStable": not identity.startswith("index:"),
            "temperatureC": get("temperature.gpu", 150),
            "utilizationPct": get("utilization.gpu", 100),
            "memoryUsedMiB": used, "memoryTotalMiB": total,
            "powerW": get("power.draw", 10000), "powerLimitW": get("power.limit", 10000),
            "fanPct": get("fan.speed", 100), "performanceState": known_text(data.get("pstate", "")) or None,
        })
    if len({d["id"] for d in devices}) != len(devices):
        raise ValueError("nvidia-smi returned duplicate GPU identities.")
    devices.sort(key=lambda d: d["index"])
    return devices[:MAX_GPUS], max(0, len(devices) - MAX_GPUS)


def find_smi(override=None):
    if override:
        candidate = Path(override).expanduser().resolve()
        if not candidate.is_file():
            raise ValueError("The --smi path does not point to an executable file.")
        return str(candidate)
    found = shutil.which("nvidia-smi")
    if found:
        return found
    candidates = [Path("/usr/lib/wsl/lib/nvidia-smi"), Path("/usr/bin/nvidia-smi")]
    if os.name == "nt":
        candidates += [Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/nvidia-smi.exe",
                       Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "NVIDIA Corporation/NVSMI/nvidia-smi.exe"]
    return next((str(p) for p in candidates if p.is_file()), None)


class GPUReader:
    def __init__(self, executable=None):
        self.executable = executable
        self.optional = True

    def query(self, fields):
        result = subprocess.run(
            [self.executable, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
            env={**os.environ, "LC_ALL": "C"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
        if len(result.stdout) > 131072 or len(result.stderr) > 131072:
            raise RuntimeError("nvidia-smi returned too much data.")
        if result.returncode:
            message = (result.stderr or result.stdout).strip().replace("\n", " ")[:240]
            raise RuntimeError(message or "nvidia-smi failed. Check the NVIDIA driver.")
        return parse_devices(result.stdout, fields)

    def read(self):
        self.executable = self.executable or find_smi()
        if not self.executable:
            raise RuntimeError("nvidia-smi was not found. This module needs an NVIDIA GPU and its driver. Run nvidia-smi in a terminal to check the driver, then reconnect.")
        if self.optional:
            try:
                return self.query(CORE_FIELDS + OPTIONAL_FIELDS)
            except RuntimeError as error:
                # Older drivers may reject an optional field. Only use the fallback
                # for field errors; a stopped driver remains an explicit failure.
                if not any(word in str(error).lower() for word in ("field", "not supported", "invalid argument")):
                    raise
                self.optional = False
        return self.query(CORE_FIELDS)


class Sampler:
    def __init__(self, reader, interval=2):
        self.reader, self.interval = reader, interval
        self.session = str(uuid.uuid4())
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.history = deque(maxlen=math.ceil(RETENTION_SECONDS / interval) + 1)
        self.latest = {"sequence": 0, "capturedAt": int(time.time() * 1000), "ok": False,
                       "error": "Waiting for the first GPU reading.", "gpus": [], "omitted": 0}

    def sample_once(self):
        try:
            devices, omitted = self.reader.read()
            error = None if devices else "No NVIDIA GPUs were reported. Check that the GPU and driver are available to this operating system."
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            devices, omitted = [], 0
            error = "nvidia-smi did not respond within 6 seconds." if isinstance(exc, subprocess.TimeoutExpired) else str(exc)[:450]
        captured = int(time.time() * 1000)
        with self.lock:
            seq = self.latest["sequence"] + 1
            self.latest = {"sequence": seq, "capturedAt": captured, "ok": error is None,
                           "error": error, "gpus": devices, "omitted": omitted}
            self.history.append({"sequence": seq, "t": captured, "ok": error is None,
                                 "values": {d["id"]: [d["temperatureC"], d["utilizationPct"], d["memoryUsedMiB"],
                                                       d["memoryTotalMiB"], d["powerW"], d["fanPct"]] for d in devices}})
            while self.history and self.history[0]["t"] < captured - RETENTION_SECONDS * 1000:
                self.history.popleft()

    def run(self):
        while not self.stop.is_set():
            started = time.monotonic()
            self.sample_once()
            self.stop.wait(max(0.1, self.interval - (time.monotonic() - started)))

    def payload(self, after=0, session=""):
        with self.lock:
            reset = session != self.session or after > self.latest["sequence"]
            threshold = 0 if reset else after
            points = [p for p in self.history if p["sequence"] > threshold]
            earliest = self.history[0]["sequence"] if self.history else 0
            return {"protocol": PROTOCOL, "version": VERSION, "source": "nvidia-smi", "synthetic": False,
                    "session": self.session, "serverTime": int(time.time() * 1000),
                    "intervalSeconds": self.interval, "retentionSeconds": RETENTION_SECONDS,
                    "reset": reset, "historyGap": bool(not reset and after and after < earliest - 1),
                    "historyFields": ["temperatureC", "utilizationPct", "memoryUsedMiB", "memoryTotalMiB", "powerW", "fanPct"],
                    "latest": self.latest, "history": points}


class GPUHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"
    allow_reuse_port = False

    def __init__(self, address, sampler, page):
        super().__init__(address, Handler)
        self.sampler, self.page = sampler, page

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows address reuse can share an existing listener. Require our
            # own port, and let bind(..., 0) choose one when the default is blocked.
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def diagnostics(self):
        with self.sampler.lock:
            latest = self.sampler.latest
            gpu_status = {"ok": latest["ok"], "error": latest["error"],
                          "deviceCount": len(latest["gpus"]), "capturedAt": latest["capturedAt"]}
        return {"protocol": "vesper-gpu-health/1", "service": "vesper-gpu", "version": VERSION,
                "session": self.sampler.session, "httpReady": True, "port": self.server_port,
                "platform": "WSL" if is_wsl() else platform.system(),
                "city": city_file_status(self.page), "gpu": gpu_status}

    def diagnostic_page(self):
        data = self.diagnostics()
        available = data["city"]["available"]
        heading = "Local connection is working." if available else "The city HTML file needs attention."
        city_message = "Ready: " + data["city"]["file"] if available else data["city"]["error"]
        gpu_message = (str(data["gpu"]["deviceCount"]) + " GPU(s) reporting.") if data["gpu"]["ok"] else data["gpu"]["error"] or "Waiting for a GPU reading."
        return ("<!doctype html><html lang='en'><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Vesper / Connection check</title><style>"
                "body{background:#09121e;color:#dbe6ea;font:16px/1.65 system-ui,sans-serif;margin:0;padding:32px}"
                "main{max-width:760px;margin:4vh auto}h1{font-size:32px;line-height:1.2}"
                "article{background:#10232d;padding:16px 22px;border:1px solid #31505b;border-radius:8px;margin:16px 0}"
                "a{color:#bff395}code{color:#85e5d2;overflow-wrap:anywhere}small{color:#8facba}"
                "nav{display:flex;flex-wrap:wrap;gap:22px}strong{color:#bff395}</style><main>"
                "<small>VESPER / LOCAL GPU COLLECTOR " + VERSION + "</small><h1>" + heading + "</h1>"
                "<article><strong>HTTP server: responding</strong><br>Port " + str(self.server_port) +
                " on " + escape(data["platform"]) + ". Keep the collector terminal open.</article>"
                "<article><strong>City page</strong><p>" + escape(city_message) + "</p>"
                "<p>Extract the whole ZIP with <b>Extract All</b>. Run the launcher from the extracted folder. "
                "If you renamed the HTML file, use <code>--html \"your-file.html\"</code> when starting the collector.</p></article>"
                "<article><strong>GPU readings</strong><p>" + escape(gpu_message) + "</p>"
                "<p>The city can open while the GPU is unavailable. Driver errors only affect live telemetry.</p></article>"
                "<nav><a href='/?module=gpu&amp;connect=1'>Open the city</a><a href='/status'>Refresh checks</a>"
                "<a href='/api/health'>Diagnostic JSON</a><a href='/api/gpu'>GPU JSON</a></nav></main></html>").encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "VesperGPU/" + VERSION

    def log_message(self, fmt, *args):
        # Keep the launcher window readable. Errors are also reported in the UI.
        if len(args) > 1 and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)

    def allowed(self):
        port = self.server.server_port
        if self.headers.get("Host", "").lower() not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        origin = self.headers.get("Origin")
        if origin in (None, "null"):
            return True
        try:
            parsed = urlsplit(origin)
            return parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1") and not parsed.username and not parsed.password and parsed.path == "" and not parsed.query and not parsed.fragment
        except ValueError:
            return False

    def send_body(self, code, content, mime="application/json; charset=utf-8"):
        body = content if isinstance(content, bytes) else json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.allowed() and self.headers.get("Origin"):
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Vary", "Origin")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_OPTIONS(self):
        self.send_body(405, {"error": "Only read-only GET requests are supported."})

    def do_POST(self):
        self.send_body(405, {"error": "This collector has no write or command endpoints."})

    def do_GET(self):
        if not self.allowed():
            self.send_body(403, {"error": "Use the city through this collector's localhost address, or open its HTML file locally."})
            return
        try:
            request = urlsplit(self.path)
            if request.path == "/api/health":
                self.send_body(200, self.server.diagnostics())
            elif request.path == "/status":
                self.send_body(200, self.server.diagnostic_page(), "text/html; charset=utf-8")
            elif request.path == "/api/gpu":
                params = parse_qs(request.query, max_num_fields=8)
                after = int(params.get("after", ["0"])[0])
                session = params.get("session", [""])[0]
                if after < 0 or after > 2**53 - 1 or len(session) > 80:
                    raise ValueError("Invalid history cursor.")
                self.send_body(200, self.server.sampler.payload(after, session))
            elif request.path in ("/", "/index.html", "/Vesper-City.html"):
                try:
                    content = self.server.page.read_bytes()
                    if not content:
                        raise ValueError("The city file is empty.")
                except (OSError, ValueError):
                    content = self.server.diagnostic_page()
                self.send_body(200, content, "text/html; charset=utf-8")
            elif request.path == "/favicon.ico":
                self.send_body(204, b"", "image/x-icon")
            else:
                self.send_body(404, {"error": "Available routes: /, /status, /api/health, and /api/gpu"})
        except (ValueError, OverflowError) as exc:
            self.send_body(400, {"error": str(exc)[:200]})


def port_error_kind(exc):
    code = getattr(exc, "winerror", None) or exc.errno
    if code in (errno.EACCES, errno.EPERM, 10013):
        return "denied"
    if code in (errno.EADDRINUSE, 10048):
        return "busy"
    return "other"


def bind_local_server(sampler, page, requested_port=None):
    """Bind once, with one OS-assigned fallback for an unavailable default.

    Keep the bound socket: probing a free port and reopening it has a race.
    Explicit ports remain explicit; --port 0 asks the OS to choose immediately.
    """
    port = DEFAULT_PORT if requested_port is None else requested_port
    attempts = (port, 0) if requested_port is None else (port,)
    for index, port in enumerate(attempts):
        try:
            return GPUHTTPServer(("127.0.0.1", port), sampler, page)
        except OSError as exc:
            kind = port_error_kind(exc)
            if index == 0 and len(attempts) > 1 and kind in ("busy", "denied"):
                print(f"[INFO] Port {port} is unavailable: {exc}\n"
                      "Asking the operating system to assign an available local port.", flush=True)
                continue
            target = f"port {port}" if port else "an OS-assigned port (--port 0)"
            print(f"[FAIL] Cannot start the local listener on 127.0.0.1 using {target}.\n{exc}",
                  file=sys.stderr, flush=True)
            if kind == "busy":
                print("The port is busy. Stop the other collector, or start with --port 0.", file=sys.stderr)
            elif kind == "denied":
                print("Socket access was denied. A reserved port, an exclusive listener, or a local policy may be involved.", file=sys.stderr)
                if port:
                    print("Try: py -3 vesper_gpu.py --open --port 0", file=sys.stderr)
                else:
                    print("Even the OS-assigned port failed. Send this complete output when asking for help.", file=sys.stderr)
                if sys.platform == "win32" or getattr(exc, "winerror", None) == 10013:
                    print("Read-only Windows port reservation check:\n"
                          "  netsh interface ipv4 show excludedportrange protocol=tcp", file=sys.stderr)
            else:
                print("Send this complete output when asking for help.", file=sys.stderr)
            return None


def save_connection(directory, port, session):
    """Remember only local connection metadata; GPU history stays in memory."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         prefix="Vesper-connection-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump({"protocol": "vesper-gpu-connection/1", "port": port, "session": session}, file)
            file.write("\n")
        temporary.replace(directory / CONNECTION_FILE)
    except OSError as exc:
        print(f"[INFO] Could not remember the selected port: {exc}\n"
              f"For diagnostics use: py -3 vesper_gpu.py --check --port {port}", flush=True)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def read_connection(directory):
    try:
        with (directory / CONNECTION_FILE).open("r", encoding="utf-8") as file:
            raw = file.read(4097)
        if len(raw) > 4096:
            return None
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("protocol") != "vesper-gpu-connection/1"
                or type(data.get("port")) is not int or not 1024 <= data["port"] <= 65535
                or not isinstance(data.get("session"), str) or len(data["session"]) > 80):
            return None
        uuid.UUID(data["session"])
        return data
    except (OSError, ValueError, UnicodeError):
        return None


def check_running_collector(port, expected_session=None):
    try:
        data = local_health(port, expected_session=expected_session)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[FAIL] Could not verify the collector at http://127.0.0.1:{port}/\n{exc}\n"
              "Keep the collector window open. If it is an older version, close it with Ctrl+C and run the updated launcher.\n"
              "If using WSL and a Windows browser, try the Windows launcher from the extracted folder.", flush=True)
        return 1
    print(f"[OK] Vesper collector {data['version']} is responding on port {port} ({data['platform']}).", flush=True)
    print(("[OK] City: " + data["city"]["file"]) if data["city"]["available"] else "[ACTION] " + data["city"]["error"], flush=True)
    print(("[OK] GPU readings: " + str(data["gpu"]["deviceCount"]) + " device(s).") if data["gpu"]["ok"] else "[INFO] GPU: " + str(data["gpu"]["error"]), flush=True)
    print(f"Open in your browser: http://127.0.0.1:{port}/?module=gpu&connect=1\n"
          f"Connection details: http://127.0.0.1:{port}/status", flush=True)
    return 0 if data["city"]["available"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="Vesper GPU Monitor " + VERSION)
    parser.add_argument("--port", type=int, help="Local HTTP port; 0 lets the OS choose. Default: 9165, with automatic fallback if unavailable.")
    parser.add_argument("--interval", type=float, default=2, help="Sampling interval in seconds, 1 to 30 (default: 2).")
    parser.add_argument("--open", action="store_true", help="Open the city and connect its GPU module.")
    parser.add_argument("--check", action="store_true", help="Check an already-running collector and print diagnostics, then exit.")
    parser.add_argument("--html", help="Optional explicit path to your city HTML file.")
    parser.add_argument("--smi", help="Optional explicit path to nvidia-smi.")
    args = parser.parse_args()
    if (args.port not in (None, 0) and not 1024 <= args.port <= 65535) or not 1 <= args.interval <= 30:
        parser.error("Use --port 0 for automatic selection, or a port from 1024 to 65535; use an interval from 1 to 30 seconds.")
    directory = Path(__file__).resolve().parent
    if args.check:
        remembered = read_connection(directory) if args.port in (None, 0) else None
        if remembered:
            print(f"[INFO] Checking the last collector started from this folder (port {remembered['port']}).", flush=True)
            return check_running_collector(remembered["port"], remembered["session"])
        return check_running_collector(args.port or DEFAULT_PORT)
    print(f"\nVESPER / GPU MONITOR {VERSION}\nPython: {sys.executable}", flush=True)
    try:
        executable = find_smi(args.smi)
        sampler = Sampler(GPUReader(executable), args.interval)
        page = city_path(directory, args.html)
    except (OSError, ValueError) as exc:
        print(f"[FAIL] Cannot prepare Vesper GPU Monitor: {exc}", file=sys.stderr)
        return 1
    server = bind_local_server(sampler, page, args.port)
    if server is None:
        return 1
    port = server.server_port
    # Serve first. A default browser or WSL desktop integration can block, fail,
    # or never return. It must not prevent even the first HTTP request.
    http_worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2},
                                   name="gpu-http", daemon=True)
    http_worker.start()
    worker = threading.Thread(target=sampler.run, name="gpu-sampler", daemon=True)
    url = f"http://127.0.0.1:{port}/?module=gpu&connect=1"
    try:
        health = local_health(port, expected_session=sampler.session)
        worker.start()
        save_connection(directory, port, sampler.session)
        print(f"[OK] Local HTTP server answered its startup check.\n[OK] Listening on 127.0.0.1:{port}.", flush=True)
        print(("[OK] City: " + health["city"]["file"]) if health["city"]["available"] else "[ACTION] " + health["city"]["error"], flush=True)
        print(f"Open: {url}\nConnection check: http://127.0.0.1:{port}/status\n"
              f"Read-only NVIDIA telemetry every {args.interval:g}s. History: up to 60 minutes, in memory.\n"
              "Leave this window open. Press Ctrl+C to stop.\n", flush=True)
        if not executable:
            print("[INFO] nvidia-smi is missing. The city still opens; GPU readings need an NVIDIA driver.\n", flush=True)
        if is_wsl():
            print("[INFO] Running in WSL. If your Windows browser cannot reach this address, try Start-GPU-Monitor.cmd from the extracted Windows folder.\n", flush=True)
        if args.open:
            print("[INFO] Requesting a browser tab. You can also paste the Open address into your browser.", flush=True)
            start_browser(url)
        else:
            print("[INFO] Auto-open is off. Add --open next time, or paste the Open address into your browser.", flush=True)
        while http_worker.is_alive():
            http_worker.join(timeout=0.5)
        raise RuntimeError("The local HTTP server stopped unexpectedly.")
    except KeyboardInterrupt:
        print("\nStopping GPU Monitor.")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[FAIL] Local startup failed: {exc}\nListener port: {port}. Send this complete output when asking for help.", file=sys.stderr, flush=True)
        return 1
    finally:
        sampler.stop.set()
        server.shutdown()
        server.server_close()
        http_worker.join(timeout=2)
        if worker.ident is not None:
            worker.join(timeout=7)
    return 0


if __name__ == "__main__":
    sys.exit(main())
