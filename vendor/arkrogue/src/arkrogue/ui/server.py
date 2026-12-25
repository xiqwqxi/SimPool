"""Loopback HTTP server hosting the default browser UI and JSON API."""

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
from urllib.parse import parse_qs, unquote, urlsplit
import webbrowser

from arkrogue.core.errors import DomainError, RemoteError, diagnostic
from arkrogue.core.wire_ids import INPUT_FILE_LIMIT

from .api import UiController


STATIC_DIR = (Path(__file__).resolve().parent / "static").resolve()
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}
TOKEN_PLACEHOLDER = "__ARKROGUE_UI_TOKEN__"


def _valid_host_header(host_header):
    if not host_header:
        return False
    value = host_header.strip().lower()
    if value.startswith("["):
        host, _, rest = value.partition("]")
        host = host + "]"
        if rest and not rest.startswith(":"):
            return False
        return host == "[::1]"
    host = value.split(":", 1)[0]
    return host in {"127.0.0.1", "localhost"}


def _safe_static_path(relative_path):
    clean = relative_path.lstrip("/")
    if not clean:
        return None
    candidate = (STATIC_DIR / clean).resolve()
    try:
        candidate.relative_to(STATIC_DIR)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


class _UiServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, controller, token, *, owns_controller=False):
        self.controller = controller
        self.token = token
        self._owns_controller = owns_controller
        super().__init__(address, _UiRequestHandler)

    @property
    def url(self):
        host, port = self.server_address[:2]
        display_host = f"[{host}]" if ":" in host else host
        return f"http://{display_host}:{port}/"

    def server_close(self):
        try:
            super().server_close()
        finally:
            if self._owns_controller:
                self.controller.close()


class _UiRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _send_bytes(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_error_diagnostic(self, error, *, phase="ui"):
        if isinstance(error, RemoteError):
            item = error.diagnostic.to_dict()
            status = 502
        elif isinstance(error, DomainError):
            item = diagnostic(error, domain="ui", phase=phase).to_dict()
            status = (
                409
                if error.code
                in {
                    "cli.resident_already_running",
                    "ui.serve_in_progress",
                }
                else 400
            )
        elif isinstance(error, FileNotFoundError):
            item = diagnostic(error, domain="ui", phase=phase).to_dict()
            status = 404
        elif isinstance(error, ValueError):
            item = diagnostic(error, domain="ui", phase=phase).to_dict()
            status = 400
        else:
            item = diagnostic(error, domain="ui", phase=phase).to_dict()
            status = 500
        self._send_json(status, item)

    def _check_host(self):
        if not _valid_host_header(self.headers.get("Host", "")):
            self._send_json(403, {"error": "仅允许本机回环 Host 访问"})
            return False
        return True

    def _check_token(self):
        provided = self.headers.get("X-ArkRogue-Token", "")
        if not hmac.compare_digest(provided, self.server.token):
            self._send_json(403, {"error": "无效的会话令牌，请刷新页面后重试"})
            return False
        return True

    def _read_json_body(self):
        raw_length = self.headers.get("Content-Length", "0")
        if not raw_length.isdecimal():
            raise ValueError("请求体长度无效")
        length = int(raw_length)
        if length == 0:
            return {}
        if length > INPUT_FILE_LIMIT:
            raise ValueError("请求体超出大小上限")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError("请求体不是有效的 UTF-8 JSON") from error

    def do_GET(self):
        if not self._check_host():
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        query = {
            key: values[-1]
            for key, values in parse_qs(parsed.query, keep_blank_values=False).items()
        }

        if path == "/" or path == "/index.html":
            index_path = _safe_static_path("index.html")
            if index_path is None:
                self._send_json(404, {"error": "前端首页缺失"})
                return
            html = index_path.read_text(encoding="utf-8").replace(
                TOKEN_PLACEHOLDER, self.server.token
            )
            self._send_bytes(200, html.encode("utf-8"), CONTENT_TYPES[".html"])
            return

        if path.startswith("/static/"):
            rel = unquote(path[len("/static/") :])
            file_path = _safe_static_path(rel)
            if file_path is None:
                self._send_json(404, {"error": "静态资源不存在"})
                return
            content_type = CONTENT_TYPES.get(
                file_path.suffix.lower(), "application/octet-stream"
            )
            self._send_bytes(200, file_path.read_bytes(), content_type)
            return

        controller = self.server.controller
        try:
            if path == "/api/status":
                self._send_json(200, controller.status())
                return
            if path == "/api/topics":
                self._send_json(200, controller.list_topics())
                return
            if path.startswith("/api/topics/"):
                topic_id = unquote(path[len("/api/topics/") :]).strip("/")
                self._send_json(200, controller.describe_topic(topic_id))
                return
            if path.startswith("/api/catalog/stage/"):
                stage_id = unquote(path[len("/api/catalog/stage/") :]).strip("/")
                self._send_json(
                    200,
                    controller.query_catalog(
                        "stage",
                        identifier=stage_id,
                        topic_id=query.get("topic"),
                        full=query.get("full") in {"1", "true"},
                    ),
                )
                return
            if path.startswith("/api/catalog/"):
                kind = unquote(path[len("/api/catalog/") :]).strip("/")
                self._send_json(
                    200,
                    controller.query_catalog(
                        kind,
                        topic_id=query.get("topic"),
                        query=query.get("query"),
                        limit=query.get("limit"),
                        full=query.get("full") in {"1", "true"},
                    ),
                )
                return
            if path == "/api/session/status":
                self._send_json(200, controller.session_status(pid=query.get("pid")))
                return
            self._send_json(404, {"error": f"未知接口路径：{path}"})
        except (OSError, RuntimeError, ValueError) as error:
            self._send_error_diagnostic(error, phase="ui_get")

    def do_POST(self):
        if not self._check_host():
            return
        if not self._check_token():
            return
        path = urlsplit(self.path).path
        controller = self.server.controller
        try:
            payload = self._read_json_body()
            if path == "/api/validate":
                self._send_json(200, controller.validate_spec(payload))
                return
            if path == "/api/operator-attributes":
                self._send_json(200, controller.preview_operator_attributes(payload))
                return
            if path == "/api/serve":
                self._send_json(200, controller.serve(payload))
                return
            if path == "/api/start":
                status_code, body = controller.start_battle(payload)
                self._send_json(status_code, body)
                return
            if path.startswith("/api/session/"):
                action = unquote(path[len("/api/session/") :]).strip("/")
                self._send_json(200, controller.session_action(action, payload))
                return
            self._send_json(404, {"error": f"未知接口路径：{path}"})
        except (OSError, RuntimeError, ValueError) as error:
            self._send_error_diagnostic(error, phase="ui_post")


def create_ui_server(
    state=None,
    *,
    host="127.0.0.1",
    port=0,
    service=None,
    launcher=None,
    token=None,
):
    if host not in LOOPBACK_HOSTS:
        raise ValueError("UI 服务仅允许监听本机回环地址（127.0.0.1 / localhost / ::1）")
    if type(port) is not int or not (0 <= port <= 65535):
        raise ValueError("端口必须为 0–65535 的整数")
    owns = service is None
    if service is None:
        from arkrogue import ArkRogue

        service = ArkRogue(state=state)
    controller = UiController(service, launcher=launcher)
    return _UiServer(
        (host, port),
        controller,
        token or secrets.token_urlsafe(24),
        owns_controller=owns,
    )


def run_ui_server(
    state=None,
    *,
    host="127.0.0.1",
    port=0,
    open_browser=True,
    stream=None,
):
    output = stream or sys.stdout
    server = create_ui_server(state=state, host=host, port=port)
    url = server.url
    print(f"ArkRogue Web UI 已启动：{url}", file=output, flush=True)
    print(
        "按 Ctrl+C 停止页面服务（已打开的常驻战斗窗口不受影响）。",
        file=output,
        flush=True,
    )
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
