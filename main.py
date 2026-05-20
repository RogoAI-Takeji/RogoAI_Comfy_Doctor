import json
import os
import queue
import sys
import re
import base64
import difflib
import secrets
import shutil
import socket
import subprocess
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from pathlib import Path
from tkinter import (
    BOTH,
    END,
    HORIZONTAL,
    LEFT,
    RIGHT,
    TOP,
    VERTICAL,
    X,
    Y,
    BooleanVar,
    Button,
    Entry,
    Frame,
    Label,
    LabelFrame,
    Listbox,
    Radiobutton,
    Scrollbar,
    StringVar,
    Text,
    Toplevel,
    Tk,
    filedialog,
    messagebox,
    ttk,
)


APP_TITLE = "RogoAI Comfy Doctor"
DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
DEFAULT_CODEX_APP_SERVER_URL = "ws://127.0.0.1:8792"
CODEX_MODE_APP_SERVER = "App Server 推奨"
CODEX_MODE_CLI_EXEC = "CLI exec 互換"
CODEX_PERMISSION_READ_ONLY = "a. 読み取り専用"
CODEX_PERMISSION_WORKSPACE = "b. 作業フォルダ内だけ許可"
CODEX_PERMISSION_FULL = "c. 確認つきフル実行"
SETTINGS_PATH = Path(__file__).with_name("settings.json")
BTN_GREEN = {"bg": "#16a34a", "fg": "white", "activebackground": "#15803d", "activeforeground": "white"}
BTN_BLUE = {"bg": "#2563eb", "fg": "white", "activebackground": "#1d4ed8", "activeforeground": "white"}
BTN_RED = {"bg": "#dc2626", "fg": "white", "activebackground": "#b91c1c", "activeforeground": "white"}
BTN_GRAY = {"bg": "#e5e7eb", "fg": "black", "activebackground": "#d1d5db", "activeforeground": "black"}
BTN_YELLOW = {"bg": "#facc15", "fg": "black", "activebackground": "#eab308", "activeforeground": "black"}

# ── Doctor Loop プロトコル ────────────────────────────────────────────────────
# ループモード時に Codex へ渡すシステム指示。
# Codex は必ず以下の JSON を返さなければならない。
#
#   {
#     "status": "in_progress" | "need_user_input" | "completed" | "failed",
#     "message": "ユーザーへの説明（日本語・短め）",
#     "goal_achieved": false | true,
#     "next_action": {                         // status が in_progress の場合のみ
#       "type": "run_command"|"pip_install"|"git_clone"|"queue_workflow"
#               |"safe_patch"|"core_patch"|"none",
#       "command": "...",                      // run_command / pip_install / git_clone
#       "risk": "A"|"B"|"C"|"D",
#       "confirmation_required": true|false,
#       "reason": "なぜこのアクションが必要か",
#       "patches": [...]                       // safe_patch / core_patch 時
#     }
#   }
#
# アプリ側でこの JSON をパースし next_action を自動実行する。
# confirmation_required=true の場合はユーザー確認ダイアログを挟む。
DOCTOR_LOOP_SYSTEM_PROMPT = """\
あなたはRogoAI Comfy Doctorアプリの自律ループエージェントです。
アプリがあなたの指示を解釈して実際にコマンドやworkflow修正を実行します。

【必須ルール】
- 返答は必ず単一のJSONオブジェクトだけ。説明文・Markdown・コードブロック不要。
- JSON以外のテキストを前後に一切含めないこと。
- 1ターンで提案するnext_actionは1つだけ。
- ユーザーのゴール文に「してください」「実行してください」「インストールしてください」など明示的な実行指示が含まれている場合、そのアクションは confirmation_required: false として即実行すること。同じ確認を繰り返して need_user_input を返すことは禁止。

【JSONスキーマ】
{
  "status": "in_progress" | "need_user_input" | "completed" | "failed",
  "message": "ユーザー向けの短い説明（日本語）",
  "goal_achieved": false または true,
  "next_action": {
    "type": "run_command" | "pip_install" | "git_clone" | "queue_workflow" | "safe_patch" | "core_patch" | "launch_comfyui" | "none",
    "command": "実行するコマンド文字列（run_command/pip_install/git_cloneの場合）",
    "risk": "A" | "B" | "C" | "D",
    "confirmation_required": true または false,
    "reason": "このアクションが必要な理由",
    "patches": []
  }
}

【アクション指針】
- ComfyUIを起動する場合は run_command ではなく launch_comfyui を使う。
  launch_comfyui では command フィールドに python.exe のフルパスを入れる。
  例: "type": "launch_comfyui", "command": "D:/venv/Scripts/python.exe",
      "reason": "ComfyUI main.py のパス: D:/venv/ComfyUI/main.py"
  アプリが Popen で起動し「To see the GUI go to:」を検知してから接続確認する。
- run_commandのコマンドはWindowsのPowerShell/cmdで動くものにする。
- goal_achieved が true になったら status を completed にする。
- ユーザーへの確認が必要な場合は need_user_input にして next_action.type を none にする。
- 失敗・不可能な場合は failed にして理由をmessageに書く。
- 外部公開しない安全運用（127.0.0.1）を厳守する。

【コマンド生成の優先順位（重要）】
アプリはコマンドをsubprocessで直接実行する。クォート処理の失敗を防ぐため以下の順で使うこと：

1. python.exe / pip.exe / git.exe を直接フルパスで呼ぶ（最優先・最も安全）
   例: C:/Users/xxx/Python311/python.exe -m venv D:/target
   例: D:/target/Scripts/pip.exe install torch
   ※ Windowsパスはスラッシュ(/)でもバックスラッシュ(\\)でも動く。

2. 上記で対応できない場合のみPowerShellを使う。
   PowerShellは必ず次の形式にする（アプリが自動でEncodedCommandに変換する）:
   powershell -Command "SCRIPT"
   ※ -Command の後のスクリプトは外側を " で囲む。内側の " は \" でエスケープ。

3. cmd.exe /c は使わない（クォートの多重解釈で失敗しやすい）。

【コマンドは1つの操作だけ（重要）】
- if/else や条件分岐をコマンドに含めない。
- 状態確認（フォルダ存在確認など）は診断パックで行う。コマンドは実行のみ。
- 1ターン1コマンド。確認してから次のコマンドを出す。
- venv作成: python.exe -m venv <path> だけ。pip upgradeは次のターンで別コマンドにする。
- git cloneしたフォルダにvenvを作らない。venvとComfyUIは別フォルダに作成する。
  例: venv → D:/Python_VENV/myenv、ComfyUI → D:/Python_VENV/myenv/ComfyUI
- アプリがゴール達成を確認できていない場合でも、「起動確認」ステップが残っているなら起動コマンドを出すこと。
"""


def find_codex_executable():
    candidates = []
    for name in ("codex.exe", "codex.cmd", "codex"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    windows_apps = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WindowsApps"
    if windows_apps.exists():
        candidates.extend(
            str(path)
            for path in windows_apps.glob("OpenAI.Codex_*_x64__2p2nqsd0c76g0/app/resources/codex.exe")
        )

    npm_dir = Path(os.environ.get("APPDATA", "")) / "npm"
    candidates.extend(str(npm_dir / name) for name in ("codex.cmd", "codex.ps1"))

    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def parse_ws_url(value):
    parsed = urllib.parse.urlparse(value.strip())
    if parsed.scheme not in ("ws", "wss"):
        raise ValueError("Codex App Server URLは ws:// または wss:// で指定してください。")
    if parsed.scheme == "wss":
        raise ValueError("このアプリの内蔵クライアントはローカル ws:// 接続だけを扱います。")
    if not parsed.hostname:
        raise ValueError("Codex App Server URLにホスト名がありません。")
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return parsed.hostname, port, path


class SimpleWebSocket:
    def __init__(self, url, timeout=10):
        self.url = url
        self.host, self.port, self.path = parse_ws_url(url)
        self.sock = socket.create_connection((self.host, self.port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._handshake()

    def _handshake(self):
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        request = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            response += chunk
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise ConnectionError(response.decode("utf-8", errors="replace")[:500])

    def send_json(self, payload):
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        header = bytearray([0x81])
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.extend([0x80 | 126])
            header.extend(struct.pack("!H", length))
        else:
            header.extend([0x80 | 127])
            header.extend(struct.pack("!Q", length))
        mask = secrets.token_bytes(4)
        header.extend(mask)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(data))
        self.sock.sendall(header + masked)

    def recv_json(self):
        header = self._recv_exact(2)
        if not header:
            return None
        first, second = header
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if masked else b""
        payload = self._recv_exact(length)
        if masked:
            payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        if opcode == 8:
            return None
        if opcode == 9:
            self._send_pong(payload)
            return {"method": "_ping", "params": {}}
        if opcode != 1:
            return {"method": "_ignored_frame", "params": {"opcode": opcode}}
        return json.loads(payload.decode("utf-8"))

    def _recv_exact(self, length):
        data = b""
        while len(data) < length:
            chunk = self.sock.recv(length - len(data))
            if not chunk:
                raise ConnectionError("Codex App Server connection closed")
            data += chunk
        return data

    def _send_pong(self, payload):
        frame = bytearray([0x8A])
        length = len(payload)
        frame.append(0x80 | length)
        mask = secrets.token_bytes(4)
        frame.extend(mask)
        frame.extend(bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload)))
        self.sock.sendall(frame)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class CodexAppServerClient:
    def __init__(self, url, cwd, base_instructions, timeout=180, sandbox="read-only"):
        self.url = url
        self.cwd = str(cwd)
        self.base_instructions = base_instructions
        self.sandbox = sandbox
        self.timeout = timeout
        self.ws = SimpleWebSocket(url, timeout=10)
        self.next_id = 1
        self.thread_id = None
        self.initialized = False

    def close(self):
        self.ws.close()

    def request(self, method, params, timeout=60):
        request_id = self.next_id
        self.next_id += 1
        self.ws.send_json({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                message = self.ws.recv_json()
            except socket.timeout:
                continue
            if not message:
                raise ConnectionError("Codex App Server connection closed")
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message", message["error"]))
                return message.get("result")
        raise TimeoutError(f"Codex App Server response timeout: {method}")

    def initialize(self):
        if self.initialized:
            return
        self.request(
            "initialize",
            {
                "clientInfo": {
                    "name": "comfy-codex-local-controller",
                    "title": "RogoAI Comfy Doctor",
                    "version": "0.1",
                },
                "capabilities": {"experimentalApi": True},
            },
            timeout=20,
        )
        self.initialized = True

    def ensure_thread(self):
        if self.thread_id:
            return self.thread_id
        result = self.request(
            "thread/start",
            {
                "cwd": self.cwd,
                "approvalPolicy": "never",
                "sandbox": self.sandbox,
                "baseInstructions": self.base_instructions,
                "ephemeral": True,
                "sessionStartSource": "startup",
            },
            timeout=60,
        )
        self.thread_id = result["thread"]["id"]
        return self.thread_id

    def ask(self, prompt):
        self.initialize()
        thread_id = self.ensure_thread()
        self.ws.send_json(
            {
                "jsonrpc": "2.0",
                "id": self.next_id,
                "method": "turn/start",
                "params": {
                    "threadId": thread_id,
                    "input": [{"type": "text", "text": prompt, "text_elements": []}],
                    "approvalPolicy": "never",
                },
            }
        )
        self.next_id += 1
        answer = []
        errors = []
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            try:
                message = self.ws.recv_json()
            except socket.timeout:
                continue
            if not message:
                break
            method = message.get("method")
            params = message.get("params", {})
            if "error" in message:
                raise RuntimeError(message["error"].get("message", message["error"]))
            if method == "item/agentMessage/delta":
                answer.append(params.get("delta", ""))
            elif method == "error":
                errors.append(str(params))
            elif method == "turn/completed":
                turn = params.get("turn", {})
                if turn.get("status") == "failed":
                    raise RuntimeError(json.dumps(turn.get("error"), ensure_ascii=False))
                break
        if errors and not answer:
            raise RuntimeError("\n".join(errors))
        return "".join(answer).strip()


def http_json(method, url, payload=None, timeout=30):
    data = None
    headers = {"User-Agent": "ComfyCodexLocalController/0.1"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read()
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))


def http_bytes(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "ComfyCodexLocalController/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def _build_cmd_list(stripped: str):
    """
    コマンド文字列をsubprocess用のリスト（またはNone=shell=True）に変換する。

    Windows特有の問題:
    - PowerShell: -EncodedCommand (Base64) 経由でスクリプトを渡す
    - python -c "...": shlex.split(posix=False) はクォートを残すため
      手動で -c の後の引数を取り出してリスト化する
    - cmd.exe /c: shell=True（None を返す）
    - その他: shlex.split(posix=False) でリスト化し、各要素の外側クォートを除去
    """
    if os.name != "nt":
        return None  # 非Windows: shell=True

    # ── PowerShell ────────────────────────────────────────────────────────────
    if re.match(r'^(?:powershell|pwsh)(?:\.exe)?\b', stripped, re.IGNORECASE):
        cmd_idx = re.search(r'-[Cc]ommand\s+', stripped)
        if cmd_idx:
            after = stripped[cmd_idx.end():]
            if (after.startswith('"') and after.endswith('"')) or \
               (after.startswith("'") and after.endswith("'")):
                script_body = after[1:-1]
            else:
                script_body = after
        else:
            script_body = ""
        if script_body.strip():
            encoded = base64.b64encode(script_body.encode("utf-16-le")).decode("ascii")
            return [
                "powershell.exe", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded,
            ]
        # -Command なし or 空: 通常リスト分割
        import shlex
        try:
            return shlex.split(stripped, posix=False)
        except ValueError:
            return stripped.split()

    # ── cmd.exe /c ────────────────────────────────────────────────────────────
    if re.match(r'^cmd(?:\.exe)?\s+/[dDcC]\b', stripped, re.IGNORECASE):
        return None  # shell=True で渡す

    # ── python / pythonw の -c 引数 ───────────────────────────────────────────
    # 例: D:/venv/Scripts/python.exe -c "import torch; print(...)"
    # 例: D:/venv/Scripts/python.exe -u -c "..."
    # shlex.split(posix=False) はクォートを残すため手動分解する
    py_c_match = re.match(
        r'^(.+?python(?:w)?(?:\.exe)?)'   # group1: pythonのパス
        r'((?:\s+-\S+)*?)'                # group2: -u 等のフラグ（0個以上）
        r'\s+-[cC]\s+'                    # -c
        r'(.+)$',                         # group3: スクリプト本体
        stripped,
        re.IGNORECASE | re.DOTALL,
    )
    if py_c_match:
        exe     = py_c_match.group(1).strip().strip('"\'')
        options = py_c_match.group(2).strip()   # -u 等のフラグ
        script  = py_c_match.group(3).strip()
        # 外側クォートを除去
        if (script.startswith('"') and script.endswith('"')) or \
           (script.startswith("'") and script.endswith("'")):
            script = script[1:-1]
        parts = [exe]
        if options:
            parts += options.split()
        parts += ["-c", script]
        return parts

    # ── その他: shlex.split + クォート除去 ───────────────────────────────────
    import shlex
    try:
        raw_parts = shlex.split(stripped, posix=False)
    except ValueError:
        raw_parts = stripped.split()
    # posix=False はクォートを残すため外側クォートだけ除去する
    cleaned = []
    for p in raw_parts:
        if len(p) >= 2 and ((p.startswith('"') and p.endswith('"')) or
                             (p.startswith("'") and p.endswith("'"))):
            cleaned.append(p[1:-1])
        else:
            cleaned.append(p)
    return cleaned


def _run_command_safe(command: str, timeout: int = 900):
    """
    コマンド文字列を安全に実行する。_build_cmd_list でリスト化してから subprocess.run へ渡す。
    """
    stripped = command.strip()
    cmd_list = _build_cmd_list(stripped)
    if cmd_list is None:
        return subprocess.run(
            stripped, shell=True, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    return subprocess.run(
        cmd_list, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )


def _run_command_streaming(command: str, log_fn, timeout: int = 900):
    """
    コマンドをストリーミング実行し、stdout/stderr を行単位で log_fn へリアルタイム送出する。
    pip install / git clone など進捗が長いコマンド向け。

    戻り値: {"returncode": int, "stdout": str, "stderr": str}
    log_fn: 1行のテキストを受け取るコールバック（例: self.log）
    """
    stripped = command.strip()
    stdout_lines = []
    stderr_lines = []

    cmd_list = _build_cmd_list(stripped)

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"  # pip等のバッファリングを無効化
    env["NO_COLOR"] = "1"           # ANSIエスケープシーケンスを抑制

    try:
        if cmd_list:
            proc = subprocess.Popen(
                cmd_list,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
        else:
            proc = subprocess.Popen(
                stripped,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
    except Exception as exc:
        log_fn(f"[起動失敗] {exc}")
        return {"returncode": -1, "stdout": "", "stderr": str(exc)}

    # stdout / stderr を別スレッドで並行読み取り
    def read_stream(stream, lines_list, prefix=""):
        for line in stream:
            stripped_line = line.rstrip()
            if stripped_line:
                lines_list.append(stripped_line)
                log_fn(prefix + stripped_line)

    t_out = threading.Thread(target=read_stream, args=(proc.stdout, stdout_lines, ""), daemon=True)
    t_err = threading.Thread(target=read_stream, args=(proc.stderr, stderr_lines, "[stderr] "), daemon=True)
    t_out.start()
    t_err.start()

    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        log_fn(f"[タイムアウト] {timeout}秒を超えました。プロセスを強制終了しました。")
    finally:
        t_out.join(timeout=5)
        t_err.join(timeout=5)

    return {
        "returncode": proc.returncode,
        "stdout": "\n".join(stdout_lines),
        "stderr": "\n".join(stderr_lines),
    }


def normalize_comfy_url(value):
    value = value.strip().rstrip("/")
    if not value:
        return DEFAULT_COMFY_URL
    if not value.startswith("http://") and not value.startswith("https://"):
        value = "http://" + value
    return value.rstrip("/")


def normalize_codex_app_server_url(value):
    value = value.strip().rstrip("/")
    if not value:
        return DEFAULT_CODEX_APP_SERVER_URL
    if not value.startswith("ws://") and not value.startswith("wss://"):
        value = "ws://" + value
    parse_ws_url(value)
    return value


def find_python_for_main(main_path):
    path = Path(main_path)
    root = path.parent
    candidates = [
        # ComfyUIフォルダの隣にvenv/がある（慣習的な構造）
        root / "venv" / "Scripts" / "python.exe",
        root / ".venv" / "Scripts" / "python.exe",
        root / "python_embeded" / "python.exe",
        # 親フォルダの隣にvenv/がある
        root.parent / "venv" / "Scripts" / "python.exe",
        root.parent / ".venv" / "Scripts" / "python.exe",
        root.parent / "python_embeded" / "python.exe",
        # 親フォルダ自体がvenv（例: for_codex_test_01\ComfyUI\main.py の場合
        # for_codex_test_01 が python -m venv で直接作成されたvenv）
        root.parent / "Scripts" / "python.exe",
        # 祖父フォルダ自体がvenvのケースも念のため
        root.parent.parent / "Scripts" / "python.exe",
    ]
    # pyvenv.cfg が存在するフォルダ = 正規のvenv として優先する
    for candidate in candidates:
        if candidate.exists():
            venv_root = candidate.parent.parent  # Scripts の親がvenvルート
            if (venv_root / "pyvenv.cfg").exists():
                return str(candidate)
    # pyvenv.cfg なしでも python.exe があれば使う
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return shutil.which("python") or "python"


def is_api_workflow(data):
    if not isinstance(data, dict) or not data:
        return False
    for node_id, node in data.items():
        if not isinstance(node_id, str):
            return False
        if not isinstance(node, dict):
            return False
        if "class_type" not in node or "inputs" not in node:
            return False
    return True


def is_ui_workflow(data):
    return isinstance(data, dict) and isinstance(data.get("nodes"), list)


def workflow_summary(data):
    if is_api_workflow(data):
        classes = {}
        for node in data.values():
            cls = node.get("class_type", "Unknown")
            classes[cls] = classes.get(cls, 0) + 1
        top = ", ".join(f"{k} x{v}" for k, v in sorted(classes.items())[:20])
        return f"API format workflow. Nodes: {len(data)}. Classes: {top}"
    if is_ui_workflow(data):
        classes = {}
        for node in data.get("nodes", []):
            cls = node.get("type", "Unknown")
            classes[cls] = classes.get(cls, 0) + 1
        top = ", ".join(f"{k} x{v}" for k, v in sorted(classes.items())[:20])
        return f"UI format workflow. Nodes: {len(data.get('nodes', []))}. Classes: {top}"
    return "Unknown workflow format."


MODEL_INPUT_KEYS = {
    "ckpt_name": "main",
    "checkpoint": "main",
    "unet_name": "unet",
    "diffusion_model_name": "diffusion_model",
    "model_name": "model",
    "vae_name": "vae",
    "clip_name": "clip",
    "clip_name1": "clip",
    "clip_name2": "clip",
    "clip_name3": "clip",
    "text_encoder_name": "text_encoder",
    "t5_name": "text_encoder",
    "lora_name": "lora",
    "control_net_name": "controlnet",
    "controlnet_name": "controlnet",
    "upscale_model_name": "upscaler",
    "clip_vision_name": "clip_vision",
    "style_model_name": "style_model",
    "gligen_name": "gligen",
    "audio_encoder_name": "audio_encoder",
}


MODEL_NODE_HINTS = {
    "CheckpointLoaderSimple": "main",
    "UNETLoader": "unet",
    "DiffusionModelLoader": "diffusion_model",
    "VAELoader": "vae",
    "CLIPLoader": "clip",
    "DualCLIPLoader": "clip",
    "TripleCLIPLoader": "clip",
    "LoraLoader": "lora",
    "LoraLoaderModelOnly": "lora",
    "Power Lora Loader (rgthree)": "lora",
    "ControlNetLoader": "controlnet",
    "UpscaleModelLoader": "upscaler",
    "CLIPVisionLoader": "clip_vision",
    "StyleModelLoader": "style_model",
    "GLIGENLoader": "gligen",
}

PROMPT_FIELD_NAMES = {
    "text",
    "prompt",
    "positive",
    "negative",
    "caption",
    "description",
}

NON_PROMPT_NODE_PATTERNS = re.compile(
    r"(LoadImage|LoadVideo|SaveImage|PreviewImage|VHS_|VideoCombine|Image Save|LoadAudio)",
    re.I,
)

GENERATION_NODE_PATTERNS = re.compile(
    r"(TextEncode|CLIPTextEncode|Prompt|Sampler|Gemini|ImageGenerator|Video|LTX|Wan|Flux|Qwen|Hunyuan|KSampler)",
    re.I,
)

SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-[0-9A-Za-z_\-]{20,}"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)[\"'\s:=]+[0-9A-Za-z_\-]{8,}"),
]


def _looks_like_model_value(value):
    if not isinstance(value, str):
        return False
    lowered = value.lower()
    return any(
        token in lowered
        for token in (
            ".safetensors",
            ".ckpt",
            ".pt",
            ".pth",
            ".bin",
            ".gguf",
            ".onnx",
            ".engine",
        )
    )


def mask_secret(value):
    if not isinstance(value, str):
        return value
    masked = value
    for pattern in SECRET_PATTERNS:
        masked = pattern.sub("[REDACTED_SECRET]", masked)
    return masked


def looks_like_secret(value):
    return isinstance(value, str) and mask_secret(value) != value


def looks_like_file_or_path(value):
    if not isinstance(value, str):
        return False
    text = value.strip()
    lowered = text.lower()
    if re.search(r"\.(png|jpg|jpeg|webp|gif|mp4|mov|avi|wav|mp3|flac|json|safetensors|ckpt|pt|pth|gguf)$", lowered):
        return True
    if "/" in text or "\\" in text:
        return True
    if "%date:" in lowered:
        return True
    return False


def is_prompt_field(class_type, field, value):
    if not isinstance(value, str) or len(value.strip()) < 8:
        return False
    if looks_like_secret(value) or looks_like_file_or_path(value):
        return False
    field_leaf = field.split(".")[-1]
    if field_leaf.startswith("inputs."):
        field_leaf = field_leaf.split(".", 1)[1]
    if field_leaf not in PROMPT_FIELD_NAMES:
        return False
    if NON_PROMPT_NODE_PATTERNS.search(class_type or ""):
        return False
    if GENERATION_NODE_PATTERNS.search(class_type or ""):
        return True
    return field_leaf in {"positive", "negative", "prompt"}


def sanitize_for_codex(obj):
    if isinstance(obj, dict):
        return {k: sanitize_for_codex(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_for_codex(v) for v in obj]
    if isinstance(obj, str):
        return mask_secret(obj)
    return obj


def expand_date_tokens(text):
    def repl(match):
        fmt = match.group(1)
        py_fmt = fmt
        replacements = {
            "yyyy": "%Y",
            "yy": "%y",
            "MM": "%m",
            "dd": "%d",
            "HH": "%H",
            "mm": "%M",
            "ss": "%S",
        }
        for src, dst in replacements.items():
            py_fmt = py_fmt.replace(src, dst)
        try:
            return time.strftime(py_fmt)
        except Exception:
            return time.strftime("%y%m%d")
    return re.sub(r"%date:([^%]+)%", repl, text)


def sanitize_filename_prefix(prefix):
    if not isinstance(prefix, str):
        return prefix
    prefix = expand_date_tokens(prefix)
    parts = re.split(r"[\\/]+", prefix)
    safe_parts = []
    for part in parts:
        part = re.sub(r'[<>:"|?*]', "_", part).strip()
        if part:
            safe_parts.append(part)
    return "/".join(safe_parts) if safe_parts else "ComfyUI"


def normalize_save_image_prefixes(api_data):
    warnings = []
    if not is_api_workflow(api_data):
        return warnings
    for node_id, node in api_data.items():
        if not isinstance(node, dict):
            continue
        class_type = node.get("class_type", "")
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            continue
        for key in ("filename_prefix", "filename", "prefix"):
            if key in inputs and isinstance(inputs[key], str):
                old = inputs[key]
                new = sanitize_filename_prefix(old)
                if new != old:
                    inputs[key] = new
                    warnings.append(f"{class_type} node {node_id}: {key} を '{old}' から '{new}' に補正しました。")
    return warnings


def extract_first_json_object(text):
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = []
    if fenced:
        candidates.append(fenced.group(1))
    candidates.append(text)
    decoder = json.JSONDecoder()
    for candidate in candidates:
        for index, char in enumerate(candidate):
            if char != "{":
                continue
            try:
                obj, _end = decoder.raw_decode(candidate[index:])
                if isinstance(obj, dict):
                    return obj
            except Exception:
                continue
    return None


def safe_patch_label(patch):
    action = patch.get("action", "")
    node_id = patch.get("node_id", "")
    input_name = patch.get("input", "")
    value = patch.get("value", "")
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    value = str(value)
    if len(value) > 80:
        value = value[:80] + "..."
    return f"{action} node={node_id} input={input_name} value={value}"


def risky_action_label(action):
    kind = action.get("type", action.get("action", ""))
    command = action.get("command", "")
    target = action.get("target", action.get("path", action.get("url", "")))
    risk = action.get("risk", "")
    rank = action.get("rank") or classify_risky_action_rank(action)
    return f"ランク{rank} {kind} {target or command} / risk={risk}"


def classify_risky_action_rank(action):
    kind = str(action.get("type", action.get("action", ""))).lower()
    command = str(action.get("command", "")).lower()
    text = " ".join(str(action.get(key, "")).lower() for key in ("risk", "note", "reason", "target", "url"))
    joined = " ".join([kind, command, text])
    if "torch" in joined or "pytorch" in joined or "cuda" in joined:
        return "D"
    if any(token in joined for token in ("sageattention", "xformers", "flash-attn", "flash_attn", "triton", "attention")):
        return "C"
    if kind in {"git_clone", "pip_install"} or "git clone" in joined or "pip install" in joined or "requirements.txt" in joined:
        return "B"
    return "B"


def extract_workflow_inventory(data):
    inventory = {
        "format": "api" if is_api_workflow(data) else "ui" if is_ui_workflow(data) else "unknown",
        "nodes": [],
        "node_classes": {},
        "models": [],
        "loras": [],
        "prompts": [],
        "warnings": [],
    }

    def add_node(node_id, class_type):
        inventory["nodes"].append({"id": str(node_id), "class_type": class_type})
        inventory["node_classes"][class_type] = inventory["node_classes"].get(class_type, 0) + 1

    def add_model(kind, name, node_id, class_type, key, extra=None):
        if not name:
            return
        entry = {
            "kind": kind,
            "name": str(name),
            "node_id": str(node_id),
            "class_type": class_type,
            "field": key,
        }
        if extra:
            entry.update(extra)
        bucket = "loras" if kind == "lora" else "models"
        identity = (entry["kind"], entry["name"], entry["node_id"], entry["field"])
        existing = {
            (x["kind"], x["name"], x["node_id"], x["field"])
            for x in inventory[bucket]
        }
        if identity not in existing:
            inventory[bucket].append(entry)

    if is_api_workflow(data):
        for node_id, node in data.items():
            class_type = node.get("class_type", "Unknown")
            add_node(node_id, class_type)
            inputs = node.get("inputs", {})
            if not isinstance(inputs, dict):
                continue
            node_hint = MODEL_NODE_HINTS.get(class_type)
            for key, value in inputs.items():
                key_kind = MODEL_INPUT_KEYS.get(key)
                kind = key_kind or node_hint
                if isinstance(value, str):
                    if kind and (key_kind or _looks_like_model_value(value) or kind == "lora"):
                        add_model(kind, mask_secret(value), node_id, class_type, key)
                    if is_prompt_field(class_type, key, value):
                        inventory["prompts"].append({
                            "node_id": str(node_id),
                            "class_type": class_type,
                            "field": key,
                            "text": mask_secret(value),
                        })
                elif kind == "lora" and isinstance(value, list):
                    add_model("lora", json.dumps(value, ensure_ascii=False), node_id, class_type, key)
            if "lora" in class_type.lower():
                for key, value in inputs.items():
                    if isinstance(value, str) and _looks_like_model_value(value):
                        extra = {
                            "strength_model": inputs.get("strength_model"),
                            "strength_clip": inputs.get("strength_clip"),
                        }
                        add_model("lora", value, node_id, class_type, key, extra)
    elif is_ui_workflow(data):
        for node in data.get("nodes", []):
            node_id = node.get("id", "")
            class_type = node.get("type", "Unknown")
            add_node(node_id, class_type)
            widgets = node.get("widgets_values", [])
            if not isinstance(widgets, list):
                continue
            node_hint = MODEL_NODE_HINTS.get(class_type)
            for index, value in enumerate(widgets):
                field = f"widgets_values[{index}]"
                if isinstance(value, str):
                    if (node_hint or _looks_like_model_value(value)) and (
                        _looks_like_model_value(value) or node_hint in {"lora", "main", "vae", "clip", "unet", "diffusion_model"}
                    ):
                        add_model(node_hint or "model", mask_secret(value), node_id, class_type, field)
                    if is_prompt_field(class_type, field, value):
                        inventory["prompts"].append({
                            "node_id": str(node_id),
                            "class_type": class_type,
                            "field": field,
                            "text": mask_secret(value),
                        })
    else:
        inventory["warnings"].append("workflow形式を判定できません。")

    if inventory["format"] == "ui":
        inventory["warnings"].append("UI保存形式です。Codex診断は可能ですが、Queue実行にはAPI形式保存が必要です。")
    if not inventory["models"] and not inventory["loras"]:
        inventory["warnings"].append("workflowからモデル名を抽出できませんでした。UI形式や特殊ノードでは手動確認が必要です。")
    return inventory


def find_prompt_candidates(data):
    candidates = []
    if is_api_workflow(data):
        for node_id, node in data.items():
            cls = node.get("class_type", "")
            inputs = node.get("inputs", {})
            if not isinstance(inputs, dict):
                continue
            for key, value in inputs.items():
                if isinstance(value, str) and len(value.strip()) >= 8:
                    if is_prompt_field(cls, key, value):
                        label = f"{node_id} / {cls} / inputs.{key}"
                        candidates.append((label, ("api", node_id, key), value))
    elif is_ui_workflow(data):
        for node in data.get("nodes", []):
            node_id = str(node.get("id", ""))
            cls = node.get("type", "")
            widgets = node.get("widgets_values", [])
            if not isinstance(widgets, list):
                continue
            for index, value in enumerate(widgets):
                if isinstance(value, str) and len(value.strip()) >= 8:
                    field = f"widgets_values[{index}]"
                    if is_prompt_field(cls, field, value):
                        label = f"{node_id} / {cls} / {field}"
                        candidates.append((label, ("ui", node, index), value))
    return candidates


def apply_prompt_candidate(data, ref, new_prompt):
    kind = ref[0]
    if kind == "api":
        _, node_id, key = ref
        data[node_id]["inputs"][key] = new_prompt
        return True
    if kind == "ui":
        _, node, index = ref
        node["widgets_values"][index] = new_prompt
        return True
    return False


def ordered_input_names_from_object_info(class_info):
    names = []
    inputs = class_info.get("input", {}) if isinstance(class_info, dict) else {}
    for group in ("required", "optional"):
        group_inputs = inputs.get(group, {})
        if isinstance(group_inputs, dict):
            names.extend(group_inputs.keys())
    return names


def input_config_map_from_object_info(class_info):
    result = {}
    inputs = class_info.get("input", {}) if isinstance(class_info, dict) else {}
    for group in ("required", "optional"):
        group_inputs = inputs.get(group, {})
        if isinstance(group_inputs, dict):
            for name, config in group_inputs.items():
                result[name] = config
    return result


def enum_values_from_config(config):
    if isinstance(config, list) and config and isinstance(config[0], list):
        return config[0]
    if isinstance(config, tuple) and config and isinstance(config[0], list):
        return config[0]
    return []


def score_widget_input_match(input_name, config, value):
    name = input_name.lower()
    if isinstance(value, str):
        if looks_like_secret(value) and ("key" in name or "token" in name or "secret" in name):
            return 100
        enum_values = enum_values_from_config(config)
        if enum_values and value in enum_values:
            return 90
        lowered = value.lower()
        if input_name in {"prompt", "text"} and len(value.strip()) >= 20 and not looks_like_file_or_path(value):
            return 85
        if ("model" in name or input_name == "model") and any(token in lowered for token in ("gemini", "imagen", "banana", "flash", "preview")):
            return 80
        if ("save" in name or "filename" in name or "prefix" in name) and ("/" in value or "%date:" in lowered):
            return 75
        if ("image" in name or input_name == "image") and looks_like_file_or_path(value):
            return 70
    if isinstance(value, int):
        if any(token in name for token in ("num", "count", "batch")):
            return 80
        if "seed" in name:
            return 50
    if isinstance(value, float):
        if any(token in name for token in ("strength", "cfg", "denoise")):
            return 80
    if isinstance(value, bool):
        enum_values = enum_values_from_config(config)
        if not enum_values:
            return 30
    return 0


def semantic_widget_mapping(class_info, existing_inputs, widgets):
    configs = input_config_map_from_object_info(class_info)
    available = [name for name in ordered_input_names_from_object_info(class_info) if name not in existing_inputs]
    mapping = {}
    used = set()
    for index, value in enumerate(widgets):
        best_name = None
        best_score = 0
        for name in available:
            if name in used:
                continue
            score = score_widget_input_match(name, configs.get(name), value)
            if score > best_score:
                best_name = name
                best_score = score
        if best_name and best_score >= 50:
            mapping[index] = best_name
            used.add(best_name)
    remaining = [name for name in available if name not in used]
    for index, value in enumerate(widgets):
        if index in mapping:
            continue
        if remaining:
            mapping[index] = remaining.pop(0)
    return mapping


def get_comfy_object_info(comfy_url):
    try:
        return http_json("GET", f"{normalize_comfy_url(comfy_url)}/object_info", timeout=20)
    except Exception:
        return None


UI_ONLY_NODE_TYPES = {
    "SetNode",
    "GetNode",
    "PrimitiveNode",
    "MarkdownNote",
    "Note",
    "Note Plus",
    "Reroute",
    "RerouteNode",
}


def node_key_from_widgets(node):
    widgets = node.get("widgets_values", [])
    if not isinstance(widgets, list):
        return ""
    for value in widgets:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def primitive_value_from_widgets(node):
    widgets = node.get("widgets_values", [])
    if not isinstance(widgets, list) or not widgets:
        return None
    if node.get("type") in {"SetNode", "GetNode"} and len(widgets) >= 2:
        return widgets[1]
    return widgets[0]


def convert_ui_to_api_workflow(data, object_info=None):
    if not is_ui_workflow(data):
        return data, ["API形式または不明形式のため変換しませんでした。"]
    nodes = data.get("nodes", [])
    links = data.get("links", [])
    node_by_id = {str(node.get("id", "")): node for node in nodes if isinstance(node, dict)}
    link_by_id = {}
    incoming_by_node = {}
    set_nodes_by_key = {}
    warnings = [
        "UI形式workflowからAPI形式への変換を試しました。",
        "Doctor AppがQueue用API workflowを自動生成します。",
        "SetNode/GetNode/PrimitiveNode等のUI専用ノードは、可能な範囲で自動結線してAPI送信から除外します。",
    ]
    if not object_info:
        warnings.append("/object_infoを取得できなかったため、widgets_valuesの変換精度が落ちます。")
    for link in links:
        if isinstance(link, list) and len(link) >= 6:
            link_id = link[0]
            link_by_id[link_id] = {
                "origin_id": str(link[1]),
                "origin_slot": link[2],
                "target_id": str(link[3]),
                "target_slot": link[4],
                "type": link[5],
            }
            incoming_by_node.setdefault(str(link[3]), []).append(link_id)

    for node in nodes:
        if not isinstance(node, dict) or node.get("type") != "SetNode":
            continue
        key = node_key_from_widgets(node)
        if key:
            set_nodes_by_key[key] = node

    def resolve_origin(origin_id, origin_slot=0, seen=None):
        seen = seen or set()
        origin_id = str(origin_id)
        if origin_id in seen:
            return None, f"循環参照の可能性: node {origin_id}"
        seen.add(origin_id)
        node = node_by_id.get(origin_id)
        if not node:
            return ["link", [origin_id, origin_slot]], ""
        class_type = node.get("type", "")
        if class_type not in UI_ONLY_NODE_TYPES:
            return ["link", [origin_id, origin_slot]], ""

        if class_type == "GetNode":
            key = node_key_from_widgets(node)
            setter = set_nodes_by_key.get(key)
            if setter:
                setter_id = str(setter.get("id", ""))
                setter_inputs = incoming_by_node.get(setter_id, [])
                if setter_inputs:
                    upstream = link_by_id.get(setter_inputs[0])
                    if upstream:
                        return resolve_origin(upstream["origin_id"], upstream["origin_slot"], seen)
                value = primitive_value_from_widgets(setter)
                if value is not None:
                    return ["const", value], f"GetNode `{key}` をSetNode値へ自動結線"
            value = primitive_value_from_widgets(node)
            if value is not None:
                return ["const", value], f"GetNode `{key}` をwidget値へ自動結線"
            return None, f"GetNode `{key}` の参照先を解決できませんでした"

        if class_type in {"SetNode", "PrimitiveNode"}:
            node_inputs = incoming_by_node.get(origin_id, [])
            if node_inputs:
                upstream = link_by_id.get(node_inputs[0])
                if upstream:
                    return resolve_origin(upstream["origin_id"], upstream["origin_slot"], seen)
            value = primitive_value_from_widgets(node)
            if value is not None:
                return ["const", value], f"{class_type} node {origin_id} を値へ自動結線"
            return None, f"{class_type} node {origin_id} を解決できませんでした"

        node_inputs = incoming_by_node.get(origin_id, [])
        if node_inputs:
            upstream = link_by_id.get(node_inputs[0])
            if upstream:
                return resolve_origin(upstream["origin_id"], upstream["origin_slot"], seen)
        return None, f"{class_type} node {origin_id} はUI専用として除外しました"

    link_map = {}
    for link_id, record in link_by_id.items():
        resolved, note = resolve_origin(record["origin_id"], record["origin_slot"])
        if note:
            warnings.append(note)
        if resolved:
            link_map[link_id] = resolved

    api = {}
    for node in nodes:
        node_id = str(node.get("id", ""))
        class_type = node.get("type")
        if not node_id or not class_type:
            continue
        if class_type in UI_ONLY_NODE_TYPES:
            warnings.append(f"{class_type} node {node_id}: UI専用ノードとしてAPI送信から除外しました。")
            continue
        inputs = {}
        for raw_input in node.get("inputs", []) or []:
            if not isinstance(raw_input, dict):
                continue
            name = raw_input.get("name")
            if not name:
                continue
            if "link" in raw_input and raw_input.get("link") in link_map:
                resolved = link_map[raw_input.get("link")]
                if resolved[0] == "link":
                    inputs[name] = resolved[1]
                elif resolved[0] == "const":
                    inputs[name] = resolved[1]

        widgets = node.get("widgets_values", [])
        if isinstance(widgets, list):
            mapped_widget_count = 0
            class_info = object_info.get(class_type, {}) if isinstance(object_info, dict) else {}
            widget_mapping = semantic_widget_mapping(class_info, inputs, widgets)

            for index, value in enumerate(widgets):
                key = None
                if index in widget_mapping:
                    key = widget_mapping[index]
                elif isinstance(value, str) and len(value.strip()) >= 8:
                    key = "text" if "text" not in inputs else f"widget_{index}"
                elif isinstance(value, (int, float, bool)):
                    key = f"widget_{index}"
                if key and key not in inputs:
                    inputs[key] = value
                    mapped_widget_count += 1
            if widgets and mapped_widget_count < len(widgets):
                warnings.append(f"{class_type} node {node_id}: widget {len(widgets)}個中 {mapped_widget_count}個をAPI入力へ割り当てました。")

        api[node_id] = {"class_type": class_type, "inputs": inputs}

    if not api:
        warnings.append("変換結果が空です。元workflowの形式を確認してください。")
    return api, warnings


def sanitize_api_workflow_for_execution(api_data):
    if not is_api_workflow(api_data):
        return api_data, []
    warnings = []
    sanitized = json.loads(json.dumps(api_data, ensure_ascii=False))

    def resolve_api_value(value, seen=None):
        if not (isinstance(value, list) and value and str(value[0]) in sanitized):
            return value
        seen = seen or set()
        node_id = str(value[0])
        if node_id in seen:
            warnings.append(f"API自動結線: node {node_id} で循環参照の可能性があります。")
            return value
        seen.add(node_id)
        node = sanitized.get(node_id, {})
        class_type = node.get("class_type", "")
        if class_type not in UI_ONLY_NODE_TYPES:
            return value
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            warnings.append(f"API自動結線: {class_type} node {node_id} はinputsが不正なため除外のみ行います。")
            return None
        linked_values = [item for item in inputs.values() if isinstance(item, list) and item and str(item[0]) in sanitized]
        if linked_values:
            warnings.append(f"API自動結線: {class_type} node {node_id} を上流リンクへバイパスしました。")
            return resolve_api_value(linked_values[0], seen)
        for key in ("value", "text", "primitive", "widget_1", "widget_0"):
            if key in inputs and inputs[key] not in (None, ""):
                warnings.append(f"API自動結線: {class_type} node {node_id} を {key} の値へ置換しました。")
                return inputs[key]
        scalar_values = [item for item in inputs.values() if not isinstance(item, (list, dict))]
        if scalar_values:
            warnings.append(f"API自動結線: {class_type} node {node_id} を保持値へ置換しました。")
            return scalar_values[-1]
        warnings.append(f"API自動結線: {class_type} node {node_id} は値を解決できないため参照を削除しました。")
        return None

    for node_id, node in list(sanitized.items()):
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            continue
        for input_name, value in list(inputs.items()):
            resolved = resolve_api_value(value)
            if resolved is None:
                del inputs[input_name]
            else:
                inputs[input_name] = resolved

    for node_id, node in list(sanitized.items()):
        if isinstance(node, dict) and node.get("class_type") in UI_ONLY_NODE_TYPES:
            warnings.append(f"API自動結線: {node.get('class_type')} node {node_id} をAPI送信から除外しました。")
            del sanitized[node_id]
    return sanitized, warnings


def api_output_path_for(source_path):
    path = Path(source_path)
    if path.name.lower().endswith(".api.json"):
        return path
    return path.with_name(path.stem + ".api.json")


def save_api_workflow(source_path, api_data):
    target = api_output_path_for(source_path)
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(api_data, handle, ensure_ascii=False, indent=2)
    return target


def doctor_ui_output_path_for(source_path):
    path = Path(source_path)
    name = path.name.lower()
    if name.endswith(".doctor.ui.json"):
        return path
    if name.endswith(".api.json"):
        return path.with_name(path.name[:-9] + ".doctor.ui.json")
    return path.with_name(path.stem + ".doctor.ui.json")


def ui_workflow_path_for_api(source_path):
    path = Path(source_path)
    name = path.name
    if name.lower().endswith(".api.json"):
        candidate = path.with_name(name[:-9] + ".json")
        if candidate.exists():
            return candidate
    return None


def save_doctor_ui_workflow(source_path, ui_data):
    target = doctor_ui_output_path_for(source_path)
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(ui_data, handle, ensure_ascii=False, indent=2)
    return target


def find_comfy_input_dir(main_py_path):
    if not main_py_path:
        return None
    root = Path(main_py_path).parent
    for candidate in (root / "input", root.parent / "input"):
        if candidate.exists() and candidate.is_dir():
            return candidate
    candidate = root / "input"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except Exception:
        return None


def find_local_file_near_workflow(workflow_path, filename):
    if not workflow_path or not filename or "/" in filename or "\\" in filename:
        return None
    root = Path(workflow_path).parent
    direct = root / filename
    if direct.exists():
        return direct
    try:
        matches = list(root.rglob(filename))
        if matches:
            return matches[0]
    except Exception:
        return None
    return None


def ensure_load_images_available(api_data, workflow_path, main_py_path):
    copied = []
    warnings = []
    input_dir = find_comfy_input_dir(main_py_path)
    if not input_dir:
        warnings.append("ComfyUI inputフォルダを特定できませんでした。LoadImageの画像は手動配置が必要です。")
        return copied, warnings
    for node_id, node in api_data.items():
        if not isinstance(node, dict) or node.get("class_type") != "LoadImage":
            continue
        inputs = node.get("inputs", {})
        image_name = inputs.get("image")
        if not isinstance(image_name, str) or not image_name:
            continue
        target = input_dir / image_name
        if target.exists():
            continue
        source = find_local_file_near_workflow(workflow_path, image_name)
        if not source:
            warnings.append(f"LoadImage node {node_id}: {image_name} がComfyUI inputにもworkflow周辺にも見つかりません。")
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            copied.append((str(source), str(target)))
        except Exception as exc:
            warnings.append(f"LoadImage node {node_id}: {image_name} のコピーに失敗: {exc}")
    return copied, warnings


def load_image_exists_for_comfy(image_name, workflow_path, main_py_path):
    if not isinstance(image_name, str) or not image_name:
        return False
    input_dir = find_comfy_input_dir(main_py_path)
    if input_dir and (input_dir / image_name).exists():
        return True
    return find_local_file_near_workflow(workflow_path, image_name) is not None


def input_is_optional_image(class_type, input_name, object_info):
    if not isinstance(object_info, dict):
        return False
    class_info = object_info.get(class_type, {})
    inputs = class_info.get("input", {}) if isinstance(class_info, dict) else {}
    optional = inputs.get("optional", {})
    if not isinstance(optional, dict) or input_name not in optional:
        return False
    config = optional.get(input_name)
    if isinstance(config, (list, tuple)) and config:
        return config[0] == "IMAGE"
    return False


def input_is_image(class_type, input_name, object_info):
    if not isinstance(object_info, dict):
        return False, False
    class_info = object_info.get(class_type, {})
    inputs = class_info.get("input", {}) if isinstance(class_info, dict) else {}
    for group, is_optional in (("required", False), ("optional", True)):
        group_inputs = inputs.get(group, {})
        if not isinstance(group_inputs, dict) or input_name not in group_inputs:
            continue
        config = group_inputs.get(input_name)
        if isinstance(config, (list, tuple)) and config:
            return config[0] == "IMAGE", is_optional
    return False, False


def validate_and_fix_image_inputs(api_data, object_info):
    warnings = []
    blocking_errors = []
    if not is_api_workflow(api_data) or not isinstance(object_info, dict):
        return warnings, blocking_errors
    for node_id, node in api_data.items():
        if not isinstance(node, dict):
            continue
        class_type = node.get("class_type", "")
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            continue
        for input_name, value in list(inputs.items()):
            is_image, is_optional = input_is_image(class_type, input_name, object_info)
            if not is_image:
                continue
            valid_link = isinstance(value, list) and len(value) >= 2 and isinstance(value[0], str)
            if valid_link:
                continue
            if is_optional:
                del inputs[input_name]
                warnings.append(
                    f"{class_type} node {node_id}: optional IMAGE入力 {input_name} に画像リンクではない値が入っていたため削除しました。"
                )
            else:
                blocking_errors.append(
                    f"{class_type} node {node_id}: required IMAGE入力 {input_name} が画像リンク形式ではありません。値={value!r}"
                )
    return warnings, blocking_errors


def adapt_optional_image_refs(api_data, object_info, workflow_path, main_py_path):
    warnings = []
    if not is_api_workflow(api_data):
        return warnings

    missing_load_nodes = set()
    for node_id, node in api_data.items():
        if not isinstance(node, dict) or node.get("class_type") != "LoadImage":
            continue
        image_name = node.get("inputs", {}).get("image")
        if not load_image_exists_for_comfy(image_name, workflow_path, main_py_path):
            missing_load_nodes.add(str(node_id))
            warnings.append(f"LoadImage node {node_id}: {image_name} が見つからないため、任意参照ならT2Iとして外します。")

    if not missing_load_nodes:
        return warnings

    for node_id, node in api_data.items():
        if not isinstance(node, dict):
            continue
        class_type = node.get("class_type", "")
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            continue
        for input_name, value in list(inputs.items()):
            if (
                isinstance(value, list)
                and len(value) >= 2
                and str(value[0]) in missing_load_nodes
                and input_is_optional_image(class_type, input_name, object_info)
            ):
                del inputs[input_name]
                warnings.append(f"{class_type} node {node_id}: 任意参照画像 {input_name} を外してT2I扱いにしました。")
    return warnings


def normalize_api_inputs_with_object_info(api_data, object_info):
    warnings = []
    if not is_api_workflow(api_data) or not isinstance(object_info, dict):
        return warnings
    for node_id, node in api_data.items():
        if not isinstance(node, dict):
            continue
        class_type = node.get("class_type", "")
        class_info = object_info.get(class_type, {})
        if not class_info:
            continue
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            continue
        configs = input_config_map_from_object_info(class_info)
        official_names = set(configs.keys())

        pseudo_widgets = []
        for key in list(inputs.keys()):
            if re.match(r"^widget_\d+$", key):
                pseudo_widgets.append((int(key.split("_", 1)[1]), key, inputs[key]))
        if pseudo_widgets:
            pseudo_widgets.sort(key=lambda x: x[0])
            widget_values = [x[2] for x in pseudo_widgets]
            mapping = semantic_widget_mapping(class_info, inputs, widget_values)
            for logical_index, (_widget_index, widget_key, value) in enumerate(pseudo_widgets):
                target = mapping.get(logical_index)
                if target and target not in inputs:
                    inputs[target] = value
                    warnings.append(f"{class_type} node {node_id}: {widget_key} を {target} に補正しました。")
                del inputs[widget_key]

        for key, value in list(inputs.items()):
            if key not in official_names:
                continue
            enum_values = enum_values_from_config(configs.get(key))
            if not enum_values or value in enum_values:
                continue
            moved = False
            for other_name, other_config in configs.items():
                if other_name == key or other_name in inputs:
                    continue
                other_enum = enum_values_from_config(other_config)
                if other_enum and value in other_enum:
                    inputs[other_name] = value
                    if isinstance(configs.get(key), (list, tuple)) and len(configs[key]) > 1 and isinstance(configs[key][1], dict):
                        inputs[key] = configs[key][1].get("default", enum_values[0])
                    else:
                        inputs[key] = enum_values[0]
                    warnings.append(f"{class_type} node {node_id}: {key} の値 {value} を {other_name} へ移し、{key} を既定値へ戻しました。")
                    moved = True
                    break
            if not moved:
                default_value = enum_values[0]
                if isinstance(configs.get(key), (list, tuple)) and len(configs[key]) > 1 and isinstance(configs[key][1], dict):
                    default_value = configs[key][1].get("default", default_value)
                inputs[key] = default_value
                warnings.append(f"{class_type} node {node_id}: {key} の不正値 {value} を {default_value} に補正しました。")
    return warnings


def collect_output_files(history_item):
    files = []
    outputs = history_item.get("outputs", {})
    if not isinstance(outputs, dict):
        return files
    for output in outputs.values():
        if not isinstance(output, dict):
            continue
        for bucket in ("images", "gifs", "videos", "audio"):
            for item in output.get(bucket, []) or []:
                if isinstance(item, dict) and item.get("filename"):
                    files.append(item)
    return files


OUTPUT_NODE_PATTERNS = re.compile(
    r"(Save|Preview|VideoCombine|VHS_|Image Save|SaveImage|PreviewImage|SaveAnimated|SaveVideo|SaveAudio)",
    re.I,
)


def collect_output_nodes(workflow_data):
    nodes = []
    if is_api_workflow(workflow_data):
        for node_id, node in workflow_data.items():
            class_type = node.get("class_type", "")
            if OUTPUT_NODE_PATTERNS.search(class_type):
                nodes.append({
                    "node_id": str(node_id),
                    "class_type": class_type,
                    "inputs": node.get("inputs", {}),
                })
    elif is_ui_workflow(workflow_data):
        for node in workflow_data.get("nodes", []):
            class_type = node.get("type", "")
            if OUTPUT_NODE_PATTERNS.search(class_type):
                nodes.append({
                    "node_id": str(node.get("id", "")),
                    "class_type": class_type,
                    "inputs": {},
                })
    return nodes


def summarize_output_nodes(workflow_data):
    nodes = collect_output_nodes(workflow_data)
    if not nodes:
        return "出力ノード候補: なし\nAPI実行しても生成物を取得できない可能性があります。SaveImage / PreviewImage / VideoCombine などを確認してください。"
    lines = [f"出力ノード候補: {len(nodes)}件"]
    for node in nodes[:40]:
        inputs = node.get("inputs", {})
        prefix = inputs.get("filename_prefix") or inputs.get("text") or inputs.get("filename") or ""
        suffix = f" / {prefix}" if prefix else ""
        lines.append(f"- node {node['node_id']} / {node['class_type']}{suffix}")
    if len(nodes) > 40:
        lines.append(f"...他 {len(nodes) - 40}件")
    return "\n".join(lines)


def summarize_history_errors(history_item):
    if not isinstance(history_item, dict):
        return ""
    lines = []
    status = history_item.get("status")
    if isinstance(status, dict):
        status_str = status.get("status_str")
        completed = status.get("completed")
        if status_str or completed is not None:
            lines.append(f"history status: {status_str}, completed={completed}")
        messages = status.get("messages")
        if isinstance(messages, list):
            for message in messages[-30:]:
                text = json.dumps(message, ensure_ascii=False)
                if re.search(r"error|exception|failed|invalid|traceback|エラー|失敗", text, re.I):
                    lines.append(text[:2000])
    return "\n".join(lines)


def extract_stack_trace_locations(error_text):
    if not error_text:
        return []
    pattern = re.compile(r'File "([^"]+)", line (\d+), in ([^\n]+)')
    locations = []
    seen = set()
    for match in pattern.finditer(error_text):
        path = match.group(1).replace("/", "\\")
        line_no = int(match.group(2))
        func = match.group(3).strip()
        key = (path.lower(), line_no, func)
        if key in seen:
            continue
        seen.add(key)
        locations.append({"path": path, "line": line_no, "function": func})
    return locations


def read_code_context(path, line_no, radius=12):
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        return None
    try:
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return None
    start = max(1, line_no - radius)
    end = min(len(lines), line_no + radius)
    body = []
    for number in range(start, end + 1):
        marker = ">>" if number == line_no else "  "
        body.append(f"{marker} {number:5d}: {lines[number - 1]}")
    return {
        "path": str(file_path),
        "line": line_no,
        "start": start,
        "end": end,
        "code": "\n".join(body),
    }


def find_lines_matching(path, pattern, limit=30):
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        return []
    try:
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    regex = re.compile(pattern)
    matches = []
    for index, line in enumerate(lines, start=1):
        if regex.search(line):
            matches.append({"line": index, "text": line.strip()})
            if len(matches) >= limit:
                break
    return matches


def is_comfy_runtime_path(path):
    lowered = str(path).replace("/", "\\").lower()
    return "\\comfy\\" in lowered or "\\custom_nodes\\" in lowered or lowered.endswith("\\execution.py")


def parse_queue_error(error_text):
    if not error_text:
        return {}
    match = re.search(r"(\{.*\})", error_text, re.S)
    if match:
        try:
            data = json.loads(match.group(1))
            err = data.get("error", {}) if isinstance(data, dict) else {}
            if isinstance(err, dict):
                return {
                    "type": err.get("type", ""),
                    "message": err.get("message", ""),
                    "details": err.get("details", ""),
                    "extra_info": err.get("extra_info", {}),
                }
        except Exception:
            pass
    if "missing_node_type" in error_text or "not found" in error_text:
        class_match = re.search(r"Node '([^']+)' not found", error_text)
        return {
            "type": "missing_node_type",
            "message": class_match.group(0) if class_match else error_text[:500],
            "details": "",
            "extra_info": {"class_type": class_match.group(1) if class_match else ""},
        }
    return {"type": "unknown", "message": error_text[:1000], "details": "", "extra_info": {}}


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1440x820")

        self.message_queue = queue.Queue()
        self.comfy_process = None
        self.codex_app_server_process = None
        self.workflow_path = None
        self.workflow_data = None
        self.original_workflow_data = None
        self.workflow_inventory = None
        self.prompt_candidates = []
        self.comfy_log_lines = []
        self.last_prompt_error = ""
        self.last_history = None
        self.last_queue_error_summary = ""
        self.last_queue_status = ""
        self.manual_preflight_errors = []
        self.last_change_summary = ""
        self.last_api_detail = ""
        self.runtime_code_context = {}
        self.runtime_diagnosis_text = ""
        self.ui_api_notes = ""
        self.client_id = str(uuid.uuid4())
        self.last_prompt_id = None
        self.last_codex_answer = ""
        self.proposed_safe_patches = []
        self.proposed_risky_actions = []
        self.setup_plan_steps = []
        self.undo_stack = []
        self.next_action_patch = None
        self.search_roots = []
        self.current_comfy_target_signature = None
        self.folder_scan_result = {
            "roots": [],
            "model_file_candidates": [],
            "lora_file_candidates": [],
            "missing_node_classes": [],
            "custom_node_candidates": [],
            "warnings": [],
        }
        self.loaded_faq_choice = ""
        self._doctor_loop_stop = False
        self._doctor_loop_running = False

        self.comfy_url = StringVar(value=DEFAULT_COMFY_URL)
        self.comfy_main_path = StringVar(value="")
        self.comfy_python_path = StringVar(value="")
        self.codex_path = StringVar(value=find_codex_executable() or "")
        self.codex_mode = StringVar(value=CODEX_MODE_APP_SERVER)
        self.codex_exec_permission = StringVar(value=CODEX_PERMISSION_WORKSPACE)
        self.codex_app_server_url = StringVar(value=DEFAULT_CODEX_APP_SERVER_URL)
        self.comfy_target_mode = StringVar(value="running")
        self.output_dir = StringVar(value="")
        self.workflow_file = StringVar(value="")
        self.search_root_input = StringVar(value="")
        self.repair_models_path = StringVar(value="")
        self.repair_custom_nodes_path = StringVar(value="")
        self.setup_target_dir = StringVar(value=str(Path.home() / "Desktop" / "ComfyUI_Doctor_Target"))
        self.setup_profile = StringVar(value="workflowから推定")
        self.setup_status_text = StringVar(value="新規ComfyUI環境の構築計画を作れます。実行は必ず確認付きです。")
        self.next_action_text = StringVar(value="まず workflow JSON を読み込んでください。")
        self.api_status_text = StringVar(value="API workflow未読込")
        self.manual_error_text = StringVar(value="未診断")
        self.repair_rank_text = StringVar(value="未診断")
        self.status_text = StringVar(value="Ready")
        self.autofetch_outputs = BooleanVar(value=True)

        self.load_settings()
        self.build_ui()
        self.current_comfy_target_signature = self.comfy_target_signature()
        self.root.after(150, self.process_messages)
        if self.loaded_faq_choice and hasattr(self, "faq_choice"):
            self.faq_choice.set(self.loaded_faq_choice)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def build_ui(self):
        self.root_tabs = ttk.Notebook(self.root)
        self.root_tabs.pack(fill=BOTH, expand=True, padx=8, pady=6)

        main_tab = Frame(self.root_tabs)
        internal_tab = Frame(self.root_tabs)
        self.root_tabs.add(main_tab, text="Main 作業")
        self.root_tabs.add(internal_tab, text="内部状態")

        paned = ttk.PanedWindow(main_tab, orient=HORIZONTAL)
        paned.pack(fill=BOTH, expand=True)
        left = Frame(paned)
        right = Frame(paned)
        paned.add(left, weight=2)
        paned.add(right, weight=3)
        self.main_paned = paned

        self.build_startup_panel(left)
        self.build_settings_panel(left)
        self.build_chat_panel(right)
        self.build_log_panel(right)

        Label(
            internal_tab,
            text="ここは編集不要、Codex自動作業用です。通常はMain 作業タブだけ使ってください。",
            bg="#fef3c7",
            fg="#7c2d12",
            anchor="w",
            justify=LEFT,
            padx=10,
            pady=8,
        ).pack(fill=X, padx=4, pady=(4, 0))
        self.build_detail_state_panel(internal_tab)

        bottom = Frame(self.root)
        bottom.pack(side=TOP, fill=X, padx=8, pady=(0, 8))
        Label(bottom, textvariable=self.status_text).pack(side=LEFT)
        self.root.after(300, self.equalize_main_columns)

    def equalize_main_columns(self):
        width = self.main_paned.winfo_width()
        if width > 300:
            self.main_paned.sashpos(0, (width * 2) // 5)

    def build_startup_panel(self, parent):
        box = LabelFrame(parent, text="01. RogoAI Comfy Doctor 起動")
        box.pack(fill=X, padx=4, pady=4)

        codex_row = Frame(box)
        codex_row.pack(fill=X, padx=6, pady=3)
        Label(codex_row, text="Codex接続方式").pack(side=LEFT)
        self.codex_mode_combo = ttk.Combobox(
            codex_row,
            textvariable=self.codex_mode,
            state="readonly",
            values=[CODEX_MODE_APP_SERVER, CODEX_MODE_CLI_EXEC],
            width=14,
        )
        self.codex_mode_combo.pack(side=LEFT, padx=4)
        self.codex_mode_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_codex_mode_ui())

        self.codex_app_server_frame = Frame(codex_row)
        self.codex_app_server_frame.pack(side=LEFT)
        Label(self.codex_app_server_frame, text="App Server").pack(side=LEFT, padx=(6, 0))
        Entry(self.codex_app_server_frame, textvariable=self.codex_app_server_url, width=22).pack(side=LEFT, padx=4)

        self.codex_cli_frame = Frame(codex_row)
        Label(self.codex_cli_frame, text="Codex CLI").pack(side=LEFT, padx=(6, 0))
        Entry(self.codex_cli_frame, textvariable=self.codex_path, width=30).pack(side=LEFT, padx=4)
        Button(self.codex_cli_frame, text="自動検出", command=self.detect_codex_cli).pack(side=LEFT)
        self.refresh_codex_mode_ui()

        permission_row = Frame(box)
        permission_row.pack(fill=X, padx=6, pady=3)
        Label(permission_row, text="Codex実行権限").pack(side=LEFT)
        self.codex_permission_combo = ttk.Combobox(
            permission_row,
            textvariable=self.codex_exec_permission,
            state="readonly",
            values=[CODEX_PERMISSION_READ_ONLY, CODEX_PERMISSION_WORKSPACE, CODEX_PERMISSION_FULL],
            width=22,
        )
        self.codex_permission_combo.pack(side=LEFT, padx=4)
        Label(permission_row, text="cは1回実行後にbへ戻ります。").pack(side=LEFT, padx=4)

        action_row = Frame(box)
        action_row.pack(fill=X, padx=6, pady=3)
        Button(action_row, text="起動", command=self.launch_codex_app_server, **BTN_GREEN).pack(side=LEFT)
        Button(action_row, text="ログイン", command=self.login_codex_app_server, **BTN_BLUE).pack(side=LEFT, padx=4)
        Button(action_row, text="接続確認", command=self.check_codex, **BTN_BLUE).pack(side=LEFT, padx=4)
        Button(action_row, text="停止", command=self.stop_codex_app_server, **BTN_RED).pack(side=LEFT, padx=4)

        comfy_box = LabelFrame(parent, text="02. 対象 ComfyUI")
        comfy_box.pack(fill=X, padx=4, pady=4)

        common_row = Frame(comfy_box)
        common_row.pack(fill=X, padx=6, pady=(5, 2))
        Button(common_row, text="接続確認", command=self.check_comfy, **BTN_BLUE).pack(side=LEFT)
        Button(common_row, text="停止", command=self.stop_comfy, **BTN_RED).pack(side=LEFT, padx=4)

        comfy_row = Frame(comfy_box)
        comfy_row.pack(fill=X, padx=6, pady=3)
        Radiobutton(comfy_row, text="起動済", variable=self.comfy_target_mode, value="running").pack(side=LEFT)
        Label(comfy_row, text="URL").pack(side=LEFT)
        Entry(comfy_row, textvariable=self.comfy_url, width=22).pack(side=LEFT, padx=4)

        main_row = Frame(comfy_box)
        main_row.pack(fill=X, padx=6, pady=3)
        Radiobutton(main_row, text="未起動", variable=self.comfy_target_mode, value="not_running").pack(side=LEFT)
        Label(main_row, text="ComfyUI main.py").pack(side=LEFT)
        Entry(main_row, textvariable=self.comfy_main_path).pack(side=LEFT, fill=X, expand=True, padx=4)
        Button(main_row, text="選択", command=self.select_main_py).pack(side=LEFT)
        Button(main_row, text="起動", command=self.launch_comfy, **BTN_GREEN).pack(side=LEFT, padx=4)

    def build_settings_panel(self, parent):
        box = LabelFrame(parent, text="03. 設定")
        box.pack(fill=X, padx=4, pady=4)

        Label(
            box,
            text=(
                "Workflow を実行した場合の出力保存先を指定できます。Model や custom node をジャンクションリンクで呼び出している場合は、"
                "オリジナル フォルダを指定してください。a. b. c. が未記入の場合は default path を使用します。"
            ),
            wraplength=420,
            justify=LEFT,
        ).pack(anchor="w", padx=6, pady=(6, 4))

        out_row = Frame(box)
        out_row.pack(fill=X, padx=6, pady=3)
        Label(out_row, text="a. 出力保存先", width=18, anchor="w").pack(side=LEFT)
        Entry(out_row, textvariable=self.output_dir).pack(side=LEFT, fill=X, expand=True, padx=4)
        Button(out_row, text="選択", command=self.select_output_dir).pack(side=LEFT)

        models_row = Frame(box)
        models_row.pack(fill=X, padx=6, pady=3)
        Label(models_row, text="b. Models フォルダ", width=18, anchor="w").pack(side=LEFT)
        Entry(models_row, textvariable=self.repair_models_path).pack(side=LEFT, fill=X, expand=True, padx=4)
        Button(models_row, text="選択", command=self.select_repair_models_path).pack(side=LEFT)

        nodes_row = Frame(box)
        nodes_row.pack(fill=X, padx=6, pady=3)
        Label(nodes_row, text="c. Custom_Nodes", width=18, anchor="w").pack(side=LEFT)
        Entry(nodes_row, textvariable=self.repair_custom_nodes_path).pack(side=LEFT, fill=X, expand=True, padx=4)
        Button(nodes_row, text="選択", command=self.select_repair_custom_nodes_path).pack(side=LEFT)

        action_row = Frame(box)
        action_row.pack(fill=X, padx=6, pady=(6, 6))
        Button(action_row, text="設定保存", command=self.save_settings_clicked, **BTN_BLUE).pack(side=LEFT)
        Button(action_row, text="設定初期化", command=self.reset_settings_clicked, **BTN_YELLOW).pack(side=LEFT, padx=6)

    def build_detail_state_panel(self, parent):
        box = LabelFrame(parent, text="詳細状態（旧03〜07）")
        box.pack(fill=BOTH, expand=True, padx=4, pady=4)

        detail_tabs = ttk.Notebook(box)
        detail_tabs.pack(fill=BOTH, expand=True, padx=6, pady=6)

        workflow_tab = Frame(detail_tabs)
        queue_tab = Frame(detail_tabs)
        error_tab = Frame(detail_tabs)
        internal_tab = Frame(detail_tabs)
        detail_tabs.add(workflow_tab, text="workflow")
        detail_tabs.add(queue_tab, text="Queue/出力")
        detail_tabs.add(error_tab, text="Error")
        detail_tabs.add(internal_tab, text="内部状態")

        self.build_workflow_panel(workflow_tab, compact=True)
        self.build_queue_panel(queue_tab, compact=True)
        self.build_error_repair_panel(error_tab, compact=True)
        self.build_environment_assistant_panel(internal_tab, compact=True)

    def build_queue_panel(self, parent, compact=False):
        return self._build_queue_panel(parent, compact=compact)

    def _build_queue_panel(self, parent, compact=False):
        box = LabelFrame(parent, text="Queue 実行 / 出力")
        box.pack(fill=BOTH if compact else X, expand=compact, padx=4, pady=4)
        row = Frame(box)
        row.pack(fill=X, padx=6, pady=4)
        ttk.Checkbutton(row, text="完了後に出力を保存", variable=self.autofetch_outputs).pack(side=LEFT)
        Button(
            row,
            text="Queue実行",
            command=self.queue_workflow,
            **BTN_GREEN,
            font=("TkDefaultFont", 11, "bold"),
            padx=18,
            pady=4,
        ).pack(side=LEFT, padx=8)
        Label(box, text="取得した出力").pack(anchor="w", padx=6)
        self.output_list = Listbox(box, height=9 if compact else 4)
        self.output_list.pack(fill=BOTH if compact else X, expand=compact, padx=6, pady=(0, 6))

    def create_scrolled_text(self, parent, height, fill=BOTH, expand=True, padx=6, pady=(0, 6)):
        frame = Frame(parent)
        frame.pack(fill=fill, expand=expand, padx=padx, pady=pady)
        text = Text(frame, height=height, wrap="word")
        scrollbar = Scrollbar(frame, orient=VERTICAL, command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side=LEFT, fill=BOTH, expand=True)
        scrollbar.pack(side=RIGHT, fill=Y)
        return text

    def build_log_panel(self, parent):
        box = LabelFrame(parent, text="進捗 / ログ")
        box.pack(fill=BOTH, expand=False, padx=4, pady=4)
        row = Frame(box)
        row.pack(fill=X, padx=6, pady=(4, 2))
        Button(row, text="ログ消去", command=lambda: self.run_log.delete("1.0", END), **BTN_GRAY).pack(side=LEFT)
        self.progress = ttk.Progressbar(row, mode="indeterminate")
        self.progress.pack(side=LEFT, fill=X, expand=True, padx=6)
        self.run_log = self.create_scrolled_text(box, height=6, fill=BOTH, expand=True, padx=6, pady=(0, 6))

    def build_error_repair_panel(self, parent, compact=False):
        error_box = LabelFrame(parent, text="取得 Error / 修復状態")
        error_box.pack(fill=BOTH, expand=True, padx=4, pady=4)

        Label(error_box, text="a. 手動修正が必要な Error").pack(anchor="w", padx=6, pady=(6, 2))
        manual = Label(
            error_box,
            textvariable=self.manual_error_text,
            bg="white",
            anchor="nw",
            justify=LEFT,
            wraplength=380 if compact else 430,
            height=5 if compact else 6,
            relief="sunken",
            bd=1,
        )
        manual.pack(fill=X, padx=6, pady=(0, 8))

        Label(error_box, text="b. 自動修正を試みる Error").pack(anchor="w", padx=6, pady=(0, 2))
        repair = Label(
            error_box,
            textvariable=self.repair_rank_text,
            bg="white",
            anchor="nw",
            justify=LEFT,
            wraplength=380 if compact else 430,
            height=10 if compact else 13,
            relief="sunken",
            bd=1,
        )
        repair.pack(fill=X, padx=6, pady=(0, 8))

        action_box = LabelFrame(parent, text="裏側の修復状態")
        action_box.pack(fill=X, padx=4, pady=4)

        self.search_root_list = Listbox(action_box, height=1)
        self.search_result = Text(action_box, height=1, wrap="word")

        Label(
            action_box,
            text=(
                "ここはCodex Agentが裏で使う状態表示です。\n"
                "修復相談は右の `04. Codex Agent` から行います。"
            ),
            wraplength=380 if compact else 430,
            justify=LEFT,
        ).pack(fill=X, padx=6, pady=(8, 4))

        Button(
            action_box,
            text="Codex Agentへ送る",
            command=self.consult_codex_for_repair,
            **BTN_BLUE,
            font=("TkDefaultFont", 10, "bold"),
        ).pack(fill=X, padx=50, pady=2)

        self.safe_patch_list = Listbox(action_box, height=1, selectmode="extended")
        self.risky_action_list = Listbox(action_box, height=1)

        Button(action_box, text="Queue再検査", command=self.queue_workflow, **BTN_GREEN).pack(fill=X, padx=50, pady=(2, 6))

    def build_environment_assistant_panel(self, parent, compact=False):
        box = LabelFrame(parent, text="裏側 assistant / skill")
        box.pack(fill=X, padx=4, pady=4)

        target_row = Frame(box)
        target_row.pack(fill=X, padx=6, pady=(6, 2))
        Label(target_row, text="target folder", width=14, anchor="w").pack(side=LEFT)
        Entry(target_row, textvariable=self.setup_target_dir).pack(side=LEFT, fill=X, expand=True, padx=4)
        Button(target_row, text="選択", command=self.select_setup_target_dir).pack(side=LEFT)

        profile_row = Frame(box)
        profile_row.pack(fill=X, padx=6, pady=2)
        Label(profile_row, text="profile", width=14, anchor="w").pack(side=LEFT)
        self.setup_profile_combo = ttk.Combobox(
            profile_row,
            textvariable=self.setup_profile,
            state="readonly",
            values=["workflowから推定", "標準 ComfyUI", "NanoBanana2", "LTX2.3"],
            width=20,
        )
        self.setup_profile_combo.pack(side=LEFT, padx=4)
        Button(profile_row, text="計画を作る", command=self.generate_comfy_setup_plan).pack(side=LEFT, padx=4)
        Button(profile_row, text="Codexに相談", command=self.ask_codex_comfy_setup_plan, **BTN_BLUE).pack(side=LEFT, padx=4)

        Label(box, textvariable=self.setup_status_text, wraplength=380 if compact else 430, justify=LEFT).pack(fill=X, padx=6, pady=(4, 2))

        self.setup_step_list = Listbox(box, height=5)
        self.setup_step_list.pack(fill=X, padx=6, pady=(0, 4))

        action_row = Frame(box)
        action_row.pack(fill=X, padx=6, pady=(0, 6))
        Button(action_row, text="選択ステップを危険操作へ登録", command=self.register_selected_setup_step_as_risky).pack(side=LEFT)
        Button(action_row, text="計画を保存", command=self.save_setup_plan_file, **BTN_BLUE).pack(side=LEFT, padx=4)
        Button(action_row, text="実行リストを見る", command=self.refresh_patch_lists).pack(side=RIGHT)

    def refresh_codex_mode_ui(self):
        if self.codex_mode.get() == CODEX_MODE_CLI_EXEC:
            self.codex_app_server_frame.pack_forget()
            self.codex_cli_frame.pack(side=LEFT)
        else:
            self.codex_cli_frame.pack_forget()
            self.codex_app_server_frame.pack(side=LEFT)

    def detect_codex_cli(self):
        path = find_codex_executable()
        if path:
            self.codex_path.set(path)
            self.log(f"Codex CLI自動検出: {path}")
        else:
            self.log("Codex CLIを自動検出できませんでした。`codex --version` が動く環境を確認してください。")

    def build_workflow_panel(self, parent, compact=False):
        box = LabelFrame(parent, text="workflow解析状態")
        box.pack(fill=BOTH, expand=True, padx=4, pady=4)

        row = Frame(box)
        row.pack(fill=X, padx=6, pady=6)
        Entry(row, textvariable=self.workflow_file).pack(side=LEFT, fill=X, expand=True)
        Button(row, text="選択", command=self.select_workflow).pack(side=LEFT, padx=4)
        Button(row, text="解析", command=self.load_workflow, **BTN_BLUE).pack(side=LEFT)

        self.context_tabs = ttk.Notebook(box)
        self.context_tabs.pack(fill=BOTH, expand=True, padx=6, pady=4)

        prompt_tab = Frame(self.context_tabs)
        models_tab = Frame(self.context_tabs)
        lora_tab = Frame(self.context_tabs)
        nodes_tab = Frame(self.context_tabs)
        self.context_tabs.add(prompt_tab, text="Prompts")
        self.context_tabs.add(models_tab, text="Models")
        self.context_tabs.add(lora_tab, text="LoRA")
        self.context_tabs.add(nodes_tab, text="Nodes")

        Label(prompt_tab, text="検出されたプロンプト候補").pack(anchor="w", padx=4)
        self.prompt_list = Listbox(prompt_tab, height=5 if compact else 8)
        self.prompt_list.pack(fill=BOTH, expand=True, padx=4, pady=4)

        self.models_tree = ttk.Treeview(models_tab, columns=("kind", "name", "node", "field"), show="headings", height=7 if compact else 10)
        for col, width in (("kind", 90), ("name", 260), ("node", 80), ("field", 140)):
            self.models_tree.heading(col, text=col)
            self.models_tree.column(col, width=width, anchor="w")
        self.models_tree.pack(fill=BOTH, expand=True, padx=4, pady=4)

        self.lora_tree = ttk.Treeview(lora_tab, columns=("name", "strength_model", "strength_clip", "node"), show="headings", height=7 if compact else 10)
        for col, width in (("name", 270), ("strength_model", 110), ("strength_clip", 110), ("node", 90)):
            self.lora_tree.heading(col, text=col)
            self.lora_tree.column(col, width=width, anchor="w")
        self.lora_tree.pack(fill=BOTH, expand=True, padx=4, pady=4)

        self.nodes_tree = ttk.Treeview(nodes_tab, columns=("class_type", "count"), show="headings", height=7 if compact else 10)
        for col, width in (("class_type", 260), ("count", 80)):
            self.nodes_tree.heading(col, text=col)
            self.nodes_tree.column(col, width=width, anchor="w")
        self.nodes_tree.pack(fill=BOTH, expand=True, padx=4, pady=4)

    def build_chat_panel(self, parent):
        box = LabelFrame(parent, text="04. Codex Agent")
        box.pack(fill=BOTH, expand=True, padx=4, pady=4)

        Label(box, text="質問").pack(anchor="w", padx=6, pady=(6, 0))
        self.chat_input = self.create_scrolled_text(box, height=8, fill=X, expand=False, padx=6, pady=(0, 4))

        row = Frame(box)
        row.pack(fill=X, padx=6, pady=(0, 2))
        Label(row, text="よくある質問").pack(side=LEFT)
        self.faq_choice = ttk.Combobox(
            row,
            state="readonly",
            values=[
                "新しいComfyUI環境を作成したい",
                "sage attentionやffmpegなどの推奨環境を導入したい",
                "既存ComfyUIでworkflowを動かしたい",
                "動かないworkflowの原因探索と修復を行いたい",
                "必要なmodelsとcustom_nodesを確認したい",
                "ComfyUI本体やcustom nodeのpython修復が必要か調べたい",
                "次に何をすればいい？",
            ],
            width=42,
        )
        self.faq_choice.pack(side=LEFT, padx=4, fill=X, expand=True)
        Button(row, text="質問欄へ", command=self.insert_faq_question, **BTN_BLUE).pack(side=LEFT, padx=4)

        row2 = Frame(box)
        row2.pack(fill=X, padx=6, pady=(4, 6))
        Button(row2, text="質問消去", command=lambda: self.chat_input.delete("1.0", END), **BTN_GRAY).pack(side=LEFT, padx=4)
        Button(row2, text="回答消去", command=lambda: self.chat_log.delete("1.0", END), **BTN_GRAY).pack(side=LEFT, padx=4)
        self.doctor_loop_btn = Button(
            row2,
            text="🤖 Doctorに任せる",
            command=self.start_doctor_loop,
            bg="#7c3aed",
            fg="white",
            activebackground="#6d28d9",
            activeforeground="white",
            font=("TkDefaultFont", 10, "bold"),
            padx=10,
        )
        self.doctor_loop_btn.pack(side=LEFT, padx=4)
        self.doctor_loop_stop_btn = Button(
            row2,
            text="■ 中断",
            command=self.stop_doctor_loop,
            **BTN_RED,
            font=("TkDefaultFont", 10, "bold"),
            padx=8,
            state="disabled",
        )
        self.doctor_loop_stop_btn.pack(side=LEFT, padx=2)
        Button(
            row2,
            text="質問する",
            command=self.ask_codex_custom,
            **BTN_BLUE,
            font=("TkDefaultFont", 10, "bold"),
            padx=14,
        ).pack(side=RIGHT, padx=4)

        Label(box, text="回答").pack(anchor="w", padx=6)
        self.chat_log = self.create_scrolled_text(box, height=22, fill=BOTH, expand=True, padx=6, pady=(0, 4))

        row3 = Frame(box)
        row3.pack(fill=X, padx=6, pady=(0, 6))
        Button(
            row3,
            text="Workflow Queue実行",
            command=self.queue_workflow,
            **BTN_GREEN,
            font=("TkDefaultFont", 10, "bold"),
            padx=14,
        ).pack(side=LEFT, padx=4)

    def build_run_panel(self, parent):
        box = LabelFrame(parent, text="ComfyUI実行")
        box.pack(fill=BOTH, expand=True, padx=4, pady=4)

        guide_box = LabelFrame(box, text="簡易診断ガイド")
        guide_box.pack(fill=X, padx=6, pady=6)
        guide_row = Frame(guide_box)
        guide_row.pack(fill=X, padx=6, pady=6)
        Button(
            guide_row,
            text="1. 診断開始",
            command=self.start_guided_diagnosis,
            **BTN_BLUE,
            font=("TkDefaultFont", 11, "bold"),
            padx=18,
            pady=6,
        ).pack(side=LEFT, fill=X, expand=True, padx=(0, 4))
        Button(
            guide_row,
            text="2. 再診断",
            command=self.rediagnose_after_queue,
            bg="#f97316",
            fg="white",
            activebackground="#ea580c",
            activeforeground="white",
            font=("TkDefaultFont", 11, "bold"),
            padx=18,
            pady=6,
        ).pack(side=LEFT, fill=X, expand=True, padx=(4, 0))
        Label(
            guide_box,
            text="流れ: workflow読込 → API出力確認 → 指定フォルダ探索 → 1手適用 → Queue実行 → エラー取得 → 再診断",
            wraplength=420,
            justify=LEFT,
        ).pack(anchor="w", padx=6, pady=(0, 6))

        next_box = LabelFrame(box, text="次にやる1手")
        next_box.pack(fill=X, padx=6, pady=(0, 6))
        Label(next_box, textvariable=self.next_action_text, wraplength=420, justify=LEFT).pack(fill=X, padx=6, pady=6)
        next_row = Frame(next_box)
        next_row.pack(fill=X, padx=6, pady=(0, 6))
        Button(next_row, text="1手を更新", command=self.update_next_action).pack(side=LEFT)
        Button(
            next_row,
            text="この1手を適用",
            command=self.apply_next_action,
            bg="#7c3aed",
            fg="white",
            activebackground="#6d28d9",
            activeforeground="white",
        ).pack(side=RIGHT)

        row = Frame(box)
        row.pack(fill=X, padx=6, pady=6)
        Label(row, text="出力保存先").pack(side=LEFT)
        Entry(row, textvariable=self.output_dir).pack(side=LEFT, fill=X, expand=True, padx=4)
        Button(row, text="選択", command=self.select_output_dir).pack(side=LEFT)

        row2 = Frame(box)
        row2.pack(fill=X, padx=6, pady=4)
        ttk.Checkbutton(row2, text="完了後に出力を保存", variable=self.autofetch_outputs).pack(side=LEFT)
        Button(
            row2,
            text="Queue実行",
            command=self.queue_workflow,
            **BTN_GREEN,
            font=("TkDefaultFont", 10, "bold"),
            padx=14,
        ).pack(side=RIGHT)

        api_box = LabelFrame(box, text="API実行確認")
        api_box.pack(fill=X, padx=6, pady=4)
        Label(api_box, textvariable=self.api_status_text, wraplength=420, justify=LEFT).pack(fill=X, padx=6, pady=4)
        self.api_info = Text(api_box, height=7, wrap="word")
        self.api_info.pack(fill=X, padx=6, pady=(0, 6))

        error_box = LabelFrame(box, text="06. 取得Error")
        error_box.pack(fill=X, padx=6, pady=4)
        Label(error_box, text="a. 手動修正が必要なError").pack(anchor="w", padx=6)
        Label(error_box, textvariable=self.manual_error_text, wraplength=420, justify=LEFT).pack(fill=X, padx=6, pady=(0, 6))
        Label(error_box, text="b. 自動修正を試みるError").pack(anchor="w", padx=6)
        Label(error_box, textvariable=self.repair_rank_text, wraplength=420, justify=LEFT).pack(fill=X, padx=6, pady=(0, 6))

        action_box = LabelFrame(box, text="07. Error 自動修復の実行")
        action_box.pack(fill=X, padx=6, pady=4)
        Button(action_box, text="ランクA 安全な修復のみ", command=lambda: self.execute_repair_rank("A"), bg="#22c55e", fg="black", activebackground="#16a34a").pack(fill=X, padx=6, pady=2)
        Button(action_box, text="ランクB + git clone / 依存関係修復", command=lambda: self.execute_repair_rank("B"), bg="#67e8f9", fg="black", activebackground="#22d3ee").pack(fill=X, padx=6, pady=2)
        Button(action_box, text="ランクC + attention等の推奨環境", command=lambda: self.execute_repair_rank("C"), bg="#f472b6", fg="black", activebackground="#ec4899").pack(fill=X, padx=6, pady=2)
        Button(action_box, text="ランクD + PyTorch交換（Undo不可）", command=lambda: self.execute_repair_rank("D"), bg="#fca5a5", fg="black", activebackground="#f87171").pack(fill=X, padx=6, pady=2)
        Button(action_box, text="ランクE Codex Agentと相談しながら修復", command=self.consult_codex_for_repair, bg="#a5b4fc", fg="black", activebackground="#818cf8").pack(fill=X, padx=6, pady=(2, 6))

        patch_box = LabelFrame(box, text="Codex修正案")
        patch_box.pack(fill=X, padx=6, pady=4)
        patch_row = Frame(patch_box)
        patch_row.pack(fill=X, padx=4, pady=4)
        Button(patch_row, text="回答から抽出", command=self.extract_patch_proposal, **BTN_BLUE).pack(side=LEFT)
        Button(patch_row, text="モデルパス補正候補", command=self.create_model_path_patch_candidates, **BTN_BLUE).pack(side=LEFT, padx=4)
        Button(patch_row, text="workflowへ適用", command=self.apply_selected_safe_patches, **BTN_GREEN).pack(side=LEFT, padx=4)
        Button(patch_row, text="Undo", command=self.undo_last_patch, **BTN_GRAY).pack(side=LEFT, padx=4)
        Button(patch_row, text="危険操作を実行", command=self.execute_selected_risky_action, **BTN_RED).pack(side=RIGHT)

        patch_lists = ttk.PanedWindow(patch_box, orient=HORIZONTAL)
        patch_lists.pack(fill=X, padx=4, pady=(0, 4))
        safe_frame = Frame(patch_lists)
        risky_frame = Frame(patch_lists)
        patch_lists.add(safe_frame, weight=1)
        patch_lists.add(risky_frame, weight=1)
        Label(safe_frame, text="安全なworkflow修正").pack(anchor="w")
        self.safe_patch_list = Listbox(safe_frame, height=5, selectmode="extended")
        self.safe_patch_list.pack(fill=X)
        Label(risky_frame, text="毎回許可が必要な操作").pack(anchor="w")
        self.risky_action_list = Listbox(risky_frame, height=5)
        self.risky_action_list.pack(fill=X)

        Label(box, text="取得した出力").pack(anchor="w", padx=6)
        self.output_list = Listbox(box, height=8)
        self.output_list.pack(fill=X, padx=6, pady=(0, 6))

    def log(self, text):
        self.comfy_log_lines.append(str(text))
        if len(self.comfy_log_lines) > 1200:
            self.comfy_log_lines = self.comfy_log_lines[-1200:]
        self.message_queue.put(("run", text))

    def chat(self, who, text):
        self.message_queue.put(("chat", f"{who}: {text}\n\n"))

    def process_messages(self):
        try:
            while True:
                kind, text = self.message_queue.get_nowait()
                if kind == "run":
                    self.run_log.insert(END, text + "\n")
                    self.run_log.see(END)
                elif kind == "chat":
                    self.chat_log.insert(END, text)
                    self.chat_log.see(END)
                elif kind == "search_result":
                    self.search_result.delete("1.0", END)
                    self.search_result.insert(END, text)
                elif kind == "next_action":
                    self.update_next_action()
                    self.repair_rank_text.set(self.build_repair_rank_summary())
                elif kind == "api_info":
                    self.append_auto_repair_info(text)
                elif kind == "status":
                    self.status_text.set(text)
                elif kind == "progress_start":
                    self.progress.start(10)
                elif kind == "progress_stop":
                    self.progress.stop()
                elif kind == "output":
                    self.output_list.insert(END, text)
                elif kind == "codex_permission_workspace":
                    self.codex_exec_permission.set(CODEX_PERMISSION_WORKSPACE)
                    self.status_text.set("Codex実行権限を b. 作業フォルダ内だけ許可 に戻しました。")
                elif kind == "loop_started":
                    if hasattr(self, "doctor_loop_btn"):
                        self.doctor_loop_btn.config(state="disabled")
                    if hasattr(self, "doctor_loop_stop_btn"):
                        self.doctor_loop_stop_btn.config(state="normal")
                elif kind == "loop_stopped":
                    if hasattr(self, "doctor_loop_btn"):
                        self.doctor_loop_btn.config(state="normal")
                    if hasattr(self, "doctor_loop_stop_btn"):
                        self.doctor_loop_stop_btn.config(state="disabled")
        except queue.Empty:
            pass
        self.root.after(150, self.process_messages)

    def comfy_target_signature(self):
        try:
            url = normalize_comfy_url(self.comfy_url.get())
        except Exception:
            url = self.comfy_url.get().strip()
        main_path = self.comfy_main_path.get().strip()
        resolved_main = ""
        if main_path:
            try:
                resolved_main = str(Path(main_path).resolve())
            except Exception:
                resolved_main = main_path
        return (url, resolved_main)

    def settings_payload(self):
        return {
            "codex_mode": self.codex_mode.get(),
            "codex_exec_permission": self.codex_exec_permission.get(),
            "codex_app_server_url": self.codex_app_server_url.get(),
            "codex_path": self.codex_path.get(),
            "comfy_target_mode": self.comfy_target_mode.get(),
            "comfy_url": self.comfy_url.get(),
            "comfy_main_path": self.comfy_main_path.get(),
            "output_dir": self.output_dir.get(),
            "models_path": self.repair_models_path.get(),
            "custom_nodes_path": self.repair_custom_nodes_path.get(),
            "last_workflow": self.workflow_file.get(),
            "autofetch_outputs": bool(self.autofetch_outputs.get()),
            "faq_choice": self.faq_choice.get() if hasattr(self, "faq_choice") else "",
        }

    def apply_settings_payload(self, data):
        if not isinstance(data, dict):
            return
        for key, var in (
            ("codex_mode", self.codex_mode),
            ("codex_exec_permission", self.codex_exec_permission),
            ("codex_app_server_url", self.codex_app_server_url),
            ("codex_path", self.codex_path),
            ("comfy_target_mode", self.comfy_target_mode),
            ("comfy_url", self.comfy_url),
            ("comfy_main_path", self.comfy_main_path),
            ("output_dir", self.output_dir),
            ("models_path", self.repair_models_path),
            ("custom_nodes_path", self.repair_custom_nodes_path),
            ("last_workflow", self.workflow_file),
        ):
            value = data.get(key)
            if isinstance(value, str):
                var.set(value)
        if "autofetch_outputs" in data:
            self.autofetch_outputs.set(bool(data.get("autofetch_outputs")))
        if isinstance(data.get("faq_choice"), str):
            self.loaded_faq_choice = data.get("faq_choice")
            if hasattr(self, "faq_choice"):
                self.faq_choice.set(self.loaded_faq_choice)

    def load_settings(self):
        if not SETTINGS_PATH.exists():
            return
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            self.apply_settings_payload(data)
        except Exception as exc:
            print(f"settings load failed: {exc}", file=sys.stderr)

    def save_settings(self):
        SETTINGS_PATH.write_text(
            json.dumps(self.settings_payload(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def save_settings_clicked(self):
        try:
            self.save_settings()
            self.status_text.set(f"設定を保存しました: {SETTINGS_PATH}")
            self.log(f"設定保存: {SETTINGS_PATH}")
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"設定保存に失敗しました。\n{exc}")

    def reset_settings_clicked(self):
        if not messagebox.askyesno(APP_TITLE, "保存済み設定を初期化しますか？\nAPIキーやログ、workflow本体は削除しません。"):
            return
        try:
            if SETTINGS_PATH.exists():
                SETTINGS_PATH.unlink()
            self.codex_mode.set(CODEX_MODE_APP_SERVER)
            self.codex_exec_permission.set(CODEX_PERMISSION_WORKSPACE)
            self.codex_app_server_url.set(DEFAULT_CODEX_APP_SERVER_URL)
            self.codex_path.set(find_codex_executable() or "")
            self.comfy_target_mode.set("running")
            self.comfy_url.set(DEFAULT_COMFY_URL)
            self.comfy_main_path.set("")
            self.output_dir.set("")
            self.repair_models_path.set("")
            self.repair_custom_nodes_path.set("")
            self.workflow_file.set("")
            self.autofetch_outputs.set(True)
            if hasattr(self, "faq_choice"):
                self.faq_choice.set("")
            self.refresh_codex_mode_ui()
            self.status_text.set("設定を初期化しました。")
            self.log("設定初期化: settings.jsonを削除しました。")
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"設定初期化に失敗しました。\n{exc}")

    def on_close(self):
        try:
            self.save_settings()
        except Exception as exc:
            print(f"settings save failed: {exc}", file=sys.stderr)
        self.root.destroy()

    def ensure_current_target_context(self):
        signature = self.comfy_target_signature()
        if self.current_comfy_target_signature is None:
            self.current_comfy_target_signature = signature
            return
        if signature != self.current_comfy_target_signature:
            self.reset_diagnosis_cache_for_target(signature)

    def reset_diagnosis_cache_for_target(self, signature=None):
        self.current_comfy_target_signature = signature or self.comfy_target_signature()
        self.last_prompt_error = ""
        self.last_history = None
        self.last_queue_error_summary = ""
        self.last_queue_status = ""
        self.manual_preflight_errors = []
        self.last_change_summary = ""
        self.last_api_detail = ""
        self.runtime_code_context = {}
        self.runtime_diagnosis_text = ""
        self.last_prompt_id = None
        self.last_codex_answer = ""
        self.proposed_safe_patches = []
        self.proposed_risky_actions = []
        self.next_action_patch = None
        self.folder_scan_result = {
            "roots": [],
            "model_file_candidates": [],
            "lora_file_candidates": [],
            "missing_node_classes": [],
            "custom_node_candidates": [],
            "warnings": [],
        }
        self.search_roots = []
        try:
            self.search_root_list.delete(0, END)
        except Exception:
            pass
        try:
            self.safe_patch_list.delete(0, END)
            self.risky_action_list.delete(0, END)
        except Exception:
            pass
        self.repair_models_path.set("")
        self.repair_custom_nodes_path.set("")
        main_path = self.comfy_main_path.get().strip()
        if main_path:
            comfy_root = Path(main_path).parent
            self.add_search_root_path(comfy_root / "models", silent=True)
            self.add_search_root_path(comfy_root / "custom_nodes", silent=True)
        self.ensure_default_repair_paths()
        self.manual_error_text.set("ターゲットComfyUIを変更しました。Queue実行後に新しいproject基準で診断します。")
        self.repair_rank_text.set("診断キャッシュをクリアしました。必要ならworkflowを再解析してからQueue実行してください。")
        self.next_action_text.set("次の1手: workflow再解析またはQueue実行\n新しいComfyUI project基準で診断します。")
        self.log("ComfyUIターゲット変更を検出: 診断キャッシュをクリアしました。")

    def select_main_py(self):
        path = filedialog.askopenfilename(
            title="ComfyUI main.pyを選択",
            filetypes=[("Python", "main.py"), ("Python files", "*.py"), ("All files", "*.*")]
        )
        if path:
            self.comfy_main_path.set(path)
            self.comfy_python_path.set(find_python_for_main(path))
            self.log(f"ComfyUI Python検出: {self.comfy_python_path.get()}")
            self.reset_diagnosis_cache_for_target()

    def select_workflow(self):
        path = filedialog.askopenfilename(
            title="Workflow JSONを選択",
            filetypes=[("JSON", "*.json"), ("All files", "*.*")]
        )
        if path:
            self.workflow_file.set(path)

    def select_output_dir(self):
        path = filedialog.askdirectory(title="出力保存先を選択")
        if path:
            self.output_dir.set(path)

    def get_output_dir_path(self):
        value = self.output_dir.get().strip()
        if value:
            return Path(value).expanduser()
        # Desktop は日本語Windowsでパスが異なる場合があるため
        # アプリ本体と同じフォルダ配下をデフォルトとする
        return Path(__file__).parent / "comfy_codex_outputs"

    def select_setup_target_dir(self):
        path = filedialog.askdirectory(title="新規ComfyUI環境のtarget folderを選択")
        if path:
            self.setup_target_dir.set(path)

    def select_search_root(self):
        path = filedialog.askdirectory(title="探索フォルダを選択")
        if path:
            self.search_root_input.set(path)

    def select_repair_models_path(self):
        path = filedialog.askdirectory(title="Modelsフォルダを選択")
        if path:
            self.repair_models_path.set(path)
            self.add_search_root_path(path, silent=True)

    def select_repair_custom_nodes_path(self):
        path = filedialog.askdirectory(title="Custom_Nodesフォルダを選択")
        if path:
            self.repair_custom_nodes_path.set(path)
            self.add_search_root_path(path, silent=True)

    def ensure_default_repair_paths(self):
        defaults = []
        main_path = self.comfy_main_path.get().strip()
        if main_path:
            comfy_root = Path(main_path).parent
            defaults.extend([comfy_root / "models", comfy_root / "custom_nodes"])
        if not self.repair_models_path.get().strip():
            for path in defaults:
                if path.name == "models" and path.exists():
                    self.repair_models_path.set(str(path))
                    self.add_search_root_path(path, silent=True)
                    break
        if not self.repair_custom_nodes_path.get().strip():
            for path in defaults:
                if path.name == "custom_nodes" and path.exists():
                    self.repair_custom_nodes_path.set(str(path))
                    self.add_search_root_path(path, silent=True)
                    break
        for value in (self.repair_models_path.get().strip(), self.repair_custom_nodes_path.get().strip()):
            if value:
                self.add_search_root_path(value, silent=True)

    def append_auto_repair_info(self, text):
        if not text:
            return
        current = self.repair_rank_text.get()
        if current and text in current:
            return
        prefix = "" if not current or current == "未診断" else current + "\n\n"
        self.repair_rank_text.set((prefix + "API実行確認 / 修正差分:\n" + text).strip())

    def normalize_setup_target_dir(self):
        value = self.setup_target_dir.get().strip().strip('"')
        if not value:
            raise ValueError("target folderを指定してください。")
        target = Path(value).expanduser()
        if target.anchor and str(target.resolve()) in {target.anchor, str(Path.home().anchor)}:
            raise ValueError("target folderにドライブ直下は指定できません。専用フォルダを選んでください。")
        return target

    def workflow_setup_hints(self):
        hints = {
            "models": [],
            "loras": [],
            "node_classes": [],
            "warnings": [],
        }
        inventory = self.workflow_inventory
        if not inventory and self.workflow_data is not None:
            inventory = extract_workflow_inventory(self.workflow_data)
        if not inventory:
            return hints
        hints["models"] = [item.get("name", "") for item in inventory.get("models", []) if item.get("name")]
        hints["loras"] = [item.get("name", "") for item in inventory.get("loras", []) if item.get("name")]
        hints["node_classes"] = sorted(inventory.get("node_classes", {}).keys())[:200]
        hints["warnings"] = inventory.get("warnings", [])
        return hints

    def infer_setup_profile(self):
        profile = self.setup_profile.get()
        if profile != "workflowから推定":
            return profile
        text = " ".join(self.workflow_setup_hints().get("node_classes", []))
        text += " " + " ".join(self.workflow_setup_hints().get("models", []))
        lowered = text.lower()
        if "ltx" in lowered:
            return "LTX2.3"
        if "banana" in lowered or "nanobanana" in lowered:
            return "NanoBanana2"
        return "標準 ComfyUI"

    def generate_comfy_setup_plan(self):
        try:
            target = self.normalize_setup_target_dir()
        except Exception as exc:
            messagebox.showwarning(APP_TITLE, str(exc))
            return
        profile = self.infer_setup_profile()
        comfy_dir = target / "ComfyUI"
        venv_python = comfy_dir / "venv" / "Scripts" / "python.exe"
        steps = [
            {
                "title": "復元用メモを作る",
                "type": "manual",
                "rank": "A",
                "description": "target folder、profile、実行ログを残し、失敗時にどこまで戻すか確認します。",
                "undo": "target folder全体を使い捨てにできます。既存ComfyUIは触りません。",
            },
            {
                "title": "target folderを作る",
                "type": "command",
                "rank": "B",
                "command": f'if not exist "{target}" mkdir "{target}"',
                "description": "新規ComfyUI専用の親フォルダを作ります。",
                "risk": "指定したtarget folderを新規作成します。既にある場合は変更しません。",
                "undo": "中身が不要ならtarget folderを削除できます。",
            },
            {
                "title": "ComfyUI本体をclone",
                "type": "git_clone",
                "rank": "B",
                "command": f'git clone https://github.com/comfyanonymous/ComfyUI.git "{comfy_dir}"',
                "description": "新しい専用フォルダへComfyUI本体を取得します。",
                "risk": "ネットワーク取得。target folder内に新しいファイルを作ります。",
                "undo": "target folder内のComfyUIフォルダを削除すれば戻せます。",
            },
            {
                "title": "venvを作る",
                "type": "command",
                "rank": "B",
                "command": f'python -m venv "{comfy_dir / "venv"}"',
                "description": "新規ComfyUI専用のPython仮想環境を作ります。",
                "risk": "target folder内にvenvを作ります。既存Python環境は変更しません。",
                "undo": "venvフォルダを削除すれば戻せます。",
            },
            {
                "title": "pipを更新",
                "type": "pip_install",
                "rank": "B",
                "command": f'"{venv_python}" -m pip install --upgrade pip setuptools wheel',
                "snapshot_python": str(venv_python),
                "description": "新規venv内だけのpip基本ツールを更新します。",
                "risk": "venv内のpip構成を変更します。",
                "undo": "venvを作り直すのが確実です。",
            },
            {
                "title": "ComfyUI requirementsを入れる",
                "type": "pip_install",
                "rank": "B",
                "command": f'"{venv_python}" -m pip install -r "{comfy_dir / "requirements.txt"}"',
                "snapshot_python": str(venv_python),
                "description": "ComfyUI本体のrequirementsを新規venvに導入します。",
                "risk": "venv内の依存関係を変更します。torch系が変わる可能性があります。",
                "undo": "venv作り直しが確実です。実行前後に環境スナップショットを保存します。",
            },
            {
                "title": "起動確認",
                "type": "command",
                "rank": "B",
                "command": f'start "ComfyUI Doctor Test" /D "{comfy_dir}" "{venv_python}" "{comfy_dir / "main.py"}" --listen 127.0.0.1 --port 8188',
                "description": "新規ComfyUIがローカルだけで起動できるか確認します。",
                "risk": "ローカルプロセスを起動します。外部公開はしません。",
                "undo": "起動したプロセスを停止します。",
            },
        ]
        if profile == "LTX2.3":
            steps.insert(1, {
                "title": "LTX2.3用構成をCodexで具体化",
                "type": "manual",
                "rank": "E",
                "description": "workflow内のLTX系node/model名から、必要custom node、モデル配置、torch/CUDA条件を先に確定します。",
                "undo": "計画のみ。環境は変更しません。",
            })
        elif profile == "NanoBanana2":
            steps.insert(1, {
                "title": "NanoBanana2用構成をCodexで具体化",
                "type": "manual",
                "rank": "E",
                "description": "workflow内のnode/model名から、必要custom node、APIキー有無、モデル配置を先に確定します。",
                "undo": "計画のみ。環境は変更しません。",
            })

        self.setup_plan_steps = steps
        self.setup_step_list.delete(0, END)
        for index, step in enumerate(steps, 1):
            marker = "登録可" if step.get("command") or step.get("type") == "git_clone" else "相談"
            self.setup_step_list.insert(END, f"{index}. [{marker}] {step['title']} - {step.get('description', '')}")
        self.setup_status_text.set(
            f"profile: {profile}\ntarget: {target}\n"
            "実行したいステップを選び、危険操作へ登録してから確認付きで実行してください。"
        )
        self.log(f"新規環境構築計画を作成: profile={profile}, target={target}")

    def register_selected_setup_step_as_risky(self):
        if not self.setup_plan_steps:
            self.generate_comfy_setup_plan()
            if not self.setup_plan_steps:
                return
        selection = self.setup_step_list.curselection()
        if not selection:
            messagebox.showwarning(APP_TITLE, "登録するステップを1つ選んでください。")
            return
        added = 0
        for index in selection:
            step = self.setup_plan_steps[index]
            command = step.get("command")
            kind = step.get("type", "command")
            if not command and kind != "git_clone":
                self.log(f"計画ステップは手動確認です: {step.get('title')}")
                continue
            action = {
                "type": kind,
                "rank": step.get("rank", "B"),
                "command": command,
                "description": step.get("description", step.get("title", "")),
                "risk": step.get("risk", "ローカル環境を変更する可能性があります。"),
                "undo": step.get("undo", "実行前にログとスナップショットを確認してください。"),
                "source": "ComfyUI新規環境構築アシスタント",
            }
            if step.get("snapshot_python"):
                action["snapshot_python"] = step.get("snapshot_python")
            if action not in self.proposed_risky_actions:
                self.proposed_risky_actions.append(action)
                added += 1
        self.refresh_patch_lists()
        self.repair_rank_text.set(self.build_repair_rank_summary())
        self.setup_status_text.set(f"{added}件を毎回許可が必要な操作へ登録しました。実行前に内容を確認してください。")
        self.log(f"新規環境構築ステップを危険操作へ登録: {added}件")

    def save_setup_plan_file(self):
        if not self.setup_plan_steps:
            self.generate_comfy_setup_plan()
            if not self.setup_plan_steps:
                return
        try:
            target = self.normalize_setup_target_dir()
        except Exception as exc:
            messagebox.showwarning(APP_TITLE, str(exc))
            return
        plan = {
            "app": APP_TITLE,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "target_dir": str(target),
            "profile": self.setup_profile.get(),
            "inferred_profile": self.infer_setup_profile(),
            "workflow_path": str(self.workflow_path) if self.workflow_path else "",
            "workflow_hints": self.workflow_setup_hints(),
            "steps": self.setup_plan_steps,
            "safety": [
                "Executable steps are registered as risky_actions first.",
                "Each risky action requires user confirmation before execution.",
                "Pip/torch steps save before/after environment snapshots.",
                "Command execution logs are saved under the app snapshot folder.",
            ],
        }
        folder = self.snapshots_dir() / "setup_plans"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (time.strftime("%Y%m%d_%H%M%S") + "_comfy_setup_plan.json")
        path.write_text(json.dumps(sanitize_for_codex(plan), ensure_ascii=False, indent=2), encoding="utf-8")
        self.setup_status_text.set(f"構築計画を保存しました: {path}")
        self.log(f"新規環境構築計画を保存: {path}")

    def ask_codex_comfy_setup_plan(self):
        try:
            target = self.normalize_setup_target_dir()
        except Exception as exc:
            messagebox.showwarning(APP_TITLE, str(exc))
            return
        if not self.setup_plan_steps:
            self.generate_comfy_setup_plan()
        hints = self.workflow_setup_hints()
        question = (
            "ComfyUI新規環境構築アシスタントとして、以下のtarget folderに新規ComfyUI環境を作る計画をレビューしてください。\n"
            "危険操作は必ず risky_actions に分け、各ステップの確認事項、復元方法、失敗時の切り戻しを明記してください。\n"
            "git clone、venv作成、requirements導入、PyTorch/CUDA選定、起動確認、custom node/model配置を段階化してください。\n"
            "NanoBanana2やLTX2.3に見える場合は、必要構成を推定ではなく確認事項として分けてください。\n\n"
            f"target_folder: {target}\n"
            f"profile: {self.infer_setup_profile()}\n"
            f"workflow_hints: {json.dumps(sanitize_for_codex(hints), ensure_ascii=False, indent=2)}\n"
            f"draft_plan: {json.dumps(sanitize_for_codex(self.setup_plan_steps), ensure_ascii=False, indent=2)}\n"
        )
        self.ask_codex(question, include_diagnostic_pack=True)

    def add_search_root(self):
        path = self.search_root_input.get().strip().strip('"')
        if not path:
            return
        self.add_search_root_path(path)
        self.search_root_input.set("")

    def add_search_root_path(self, path, silent=False):
        root = Path(path).expanduser()
        if not root.exists() or not root.is_dir():
            if not silent:
                messagebox.showwarning(APP_TITLE, "探索フォルダが見つかりません。")
            return False
        resolved = str(root.resolve())
        if resolved not in self.search_roots:
            self.search_roots.append(resolved)
            self.search_root_list.insert(END, resolved)
            self.log(f"探索フォルダ追加: {resolved}")
        return True

    def remove_search_root(self):
        selection = list(self.search_root_list.curselection())
        if not selection:
            return
        for index in reversed(selection):
            value = self.search_root_list.get(index)
            self.search_root_list.delete(index)
            if value in self.search_roots:
                self.search_roots.remove(value)

    def scan_search_roots(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "先にworkflow JSONを読み込んでください。")
            return
        self.ensure_default_repair_paths()
        if not self.search_roots:
            messagebox.showwarning(APP_TITLE, "探索フォルダを追加してください。")
            return
        self.log("指定フォルダ探索を開始します。")
        threading.Thread(target=self.scan_search_roots_worker, daemon=True).start()

    def scan_search_roots_worker(self):
        self.message_queue.put(("progress_start", ""))
        try:
            self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
            result = self.build_folder_scan_result()
            self.folder_scan_result = result
            self.message_queue.put(("search_result", self.format_folder_scan_result(result)))
            self.log(
                "指定フォルダ探索完了: "
                f"model候補 {len(result.get('model_file_candidates', []))}件, "
                f"LoRA候補 {len(result.get('lora_file_candidates', []))}件, "
                f"node候補 {len(result.get('custom_node_candidates', []))}件"
            )
            self.message_queue.put(("next_action", ""))
        except Exception as exc:
            self.log(f"指定フォルダ探索に失敗: {exc}")
        finally:
            self.message_queue.put(("progress_stop", ""))

    def build_folder_scan_result(self):
        roots = [Path(path) for path in self.search_roots if Path(path).exists()]
        inventory = self.workflow_inventory or extract_workflow_inventory(self.workflow_data)
        requested_models = self.unique_names(item.get("name") for item in inventory.get("models", []))
        requested_loras = self.unique_names(item.get("name") for item in inventory.get("loras", []))
        object_info = get_comfy_object_info(self.comfy_url.get())
        warnings = []
        workflow_classes = set((inventory.get("node_classes") or {}).keys())
        if isinstance(object_info, dict):
            object_classes = set(object_info.keys())
            missing_node_classes = sorted(class_name for class_name in workflow_classes if class_name not in object_classes)
        else:
            missing_node_classes = []
            warnings.append("ComfyUI /object_info を取得できないため、欠損ノード判定は保留しました。ComfyUI接続後に再診断してください。")
        files, node_dirs, scan_warnings = self.collect_search_root_files(roots)
        warnings.extend(scan_warnings)
        model_files = [item for item in files if item["kind"] == "model"]
        text_files = [item for item in files if item["kind"] == "text"]
        model_candidates = self.match_requested_files(requested_models, model_files)
        lora_candidates = self.match_requested_files(requested_loras, model_files)
        return {
            "roots": [str(root) for root in roots],
            "requested_models": requested_models,
            "requested_loras": requested_loras,
            "missing_node_classes": missing_node_classes,
            "model_file_candidates": model_candidates,
            "lora_file_candidates": lora_candidates,
            "model_path_patch_candidates": self.build_model_path_patch_candidates(inventory, model_files),
            "custom_node_candidates": self.match_missing_nodes(missing_node_classes, node_dirs, text_files),
            "warnings": warnings,
        }

    def collect_search_root_files(self, roots):
        model_exts = {".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx"}
        text_exts = {".py", ".json", ".txt", ".toml", ".yaml", ".yml", ".md"}
        files = []
        node_dirs = []
        warnings = []
        max_files = 6000
        for root in roots:
            count = 0
            try:
                for path in root.rglob("*"):
                    if count >= max_files:
                        warnings.append(f"{root}: ファイル数が多いため {max_files} 件で打ち切りました。")
                        break
                    try:
                        if path.is_dir():
                            if (path / "__init__.py").exists() or (path / "requirements.txt").exists() or (path / "pyproject.toml").exists():
                                node_dirs.append({"name": path.name, "path": str(path)})
                            continue
                        suffix = path.suffix.lower()
                        if suffix in model_exts:
                            files.append({"kind": "model", "name": path.name, "stem": path.stem, "path": str(path)})
                            count += 1
                        elif suffix in text_exts and path.stat().st_size <= 500_000:
                            files.append({"kind": "text", "name": path.name, "stem": path.stem, "path": str(path)})
                            count += 1
                    except OSError:
                        continue
            except Exception as exc:
                warnings.append(f"{root}: 探索失敗 {exc}")
        return files, node_dirs, warnings

    def match_requested_files(self, requested_names, candidate_files):
        matches = []
        candidate_keys = []
        for item in candidate_files:
            lower_name = item["name"].lower()
            lower_stem = item["stem"].lower()
            candidate_keys.append((lower_name, lower_stem, item))
        for requested in requested_names:
            req = requested.lower()
            req_stem = Path(requested).stem.lower()
            exact = []
            partial = []
            for lower_name, lower_stem, item in candidate_keys:
                if req == lower_name or req_stem == lower_stem:
                    exact.append({"requested": requested, "candidate": item["path"], "match": "exact"})
                elif req_stem and (req_stem in lower_stem or lower_stem in req_stem):
                    partial.append({"requested": requested, "candidate": item["path"], "match": "partial"})
            close = []
            if not exact and not partial:
                names = [item["name"] for _lower_name, _lower_stem, item in candidate_keys]
                for name in difflib.get_close_matches(requested, names, n=5, cutoff=0.62):
                    item = next((candidate for _ln, _ls, candidate in candidate_keys if candidate["name"] == name), None)
                    if item:
                        close.append({"requested": requested, "candidate": item["path"], "match": "close_name"})
            matches.extend(exact[:10] + partial[:10] + close[:5])
        return matches[:200]

    def build_model_path_patch_candidates(self, inventory, candidate_files):
        patches = []
        entries = list(inventory.get("models", [])) + list(inventory.get("loras", []))
        for entry in entries:
            requested = entry.get("name", "")
            if not requested:
                continue
            match = self.best_model_file_match(requested, candidate_files)
            if not match:
                continue
            relative_value = self.comfy_model_relative_value(match["path"], entry.get("kind", ""))
            if not relative_value:
                continue
            if self.normalize_model_value(relative_value) == self.normalize_model_value(requested):
                continue
            patches.append({
                "action": "set_input",
                "node_id": entry.get("node_id", ""),
                "input": entry.get("field", ""),
                "value": relative_value,
                "reason": f"{requested} は現在のComfyUIから {relative_value} として見えます。",
                "source_path": match["path"],
                "match": match["match"],
            })
        return self.dedupe_patches(patches)

    def best_model_file_match(self, requested, candidate_files):
        req = requested.lower()
        req_stem = Path(requested).stem.lower()
        exact = []
        partial = []
        for item in candidate_files:
            lower_name = item["name"].lower()
            lower_stem = item["stem"].lower()
            if req == lower_name or req_stem == lower_stem:
                exact.append({"path": item["path"], "match": "exact"})
            elif req_stem and (req_stem in lower_stem or lower_stem in req_stem):
                partial.append({"path": item["path"], "match": "partial"})
        if exact:
            return self.prefer_visible_model_path(exact)
        if partial:
            return self.prefer_visible_model_path(partial)
        return None

    def prefer_visible_model_path(self, matches):
        def score(item):
            path = item["path"].lower()
            points = 0
            main_path = self.comfy_main_path.get().strip()
            if main_path:
                comfy_root = str(Path(main_path).parent).lower()
                if path.startswith(comfy_root):
                    points -= 10
            if "\\models\\" in path or "/models/" in path:
                points -= 5
            return points, len(path)
        return sorted(matches, key=score)[0]

    def comfy_model_relative_value(self, full_path, kind):
        path = Path(full_path)
        parts = list(path.parts)
        lowered = [part.lower() for part in parts]
        category_aliases = {
            "main": {"checkpoints"},
            "model": {"checkpoints", "diffusion_models", "unet"},
            "unet": {"unet", "diffusion_models"},
            "diffusion_model": {"diffusion_models", "unet"},
            "vae": {"vae"},
            "clip": {"clip", "text_encoders"},
            "text_encoder": {"text_encoders", "clip"},
            "lora": {"loras"},
            "controlnet": {"controlnet", "controlnet"},
            "upscaler": {"upscale_models"},
            "clip_vision": {"clip_vision"},
            "style_model": {"style_models", "style_model"},
        }
        preferred = category_aliases.get(kind, set())
        best_index = None
        for index, part in enumerate(lowered[:-1]):
            if part == "models" and index + 1 < len(lowered):
                category = lowered[index + 1]
                if category in preferred:
                    best_index = index + 1
                    break
                if best_index is None:
                    best_index = index + 1
        if best_index is None:
            return path.name
        return str(Path(*parts[best_index + 1:]))

    def normalize_model_value(self, value):
        return str(value).replace("/", "\\").strip().lower()

    def dedupe_patches(self, patches):
        result = []
        seen = set()
        for patch in patches:
            key = (patch.get("action"), str(patch.get("node_id")), patch.get("input"), patch.get("value"))
            if key not in seen:
                seen.add(key)
                result.append(patch)
        return result

    def match_missing_nodes(self, missing_classes, node_dirs, text_files):
        candidates = []
        for class_name in missing_classes:
            class_lower = class_name.lower()
            for node_dir in node_dirs:
                name_lower = node_dir["name"].lower()
                if class_lower in name_lower or name_lower in class_lower:
                    candidates.append({
                        "missing_class": class_name,
                        "candidate_folder": node_dir["path"],
                        "match": "folder_name",
                        "evidence": node_dir["name"],
                    })
            hits = 0
            for item in text_files:
                if hits >= 8:
                    break
                try:
                    text = Path(item["path"]).read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    continue
                if class_name in text:
                    folder = str(Path(item["path"]).parent)
                    candidates.append({
                        "missing_class": class_name,
                        "candidate_folder": folder,
                        "match": "source_text",
                        "evidence": item["name"],
                    })
                    hits += 1
        deduped = []
        seen = set()
        for item in candidates:
            key = (item["missing_class"], item["candidate_folder"], item["match"])
            if key not in seen:
                seen.add(key)
                deduped.append(item)
        return deduped[:200]

    def unique_names(self, values):
        result = []
        seen = set()
        for value in values:
            if not value:
                continue
            text = str(value).strip()
            if not text or text.lower() in seen:
                continue
            seen.add(text.lower())
            result.append(text)
        return result

    def format_folder_scan_result(self, result):
        lines = ["指定フォルダ探索結果", ""]
        if result.get("roots"):
            lines.append("探索フォルダ:")
            lines.extend(f"- {root}" for root in result["roots"])
            lines.append("")
        lines.append("不足/要求モデル候補:")
        for item in result.get("model_file_candidates", [])[:40]:
            lines.append(f"- {item['requested']} -> {item['candidate']} ({item['match']})")
        if not result.get("model_file_candidates"):
            lines.append("- 候補なし")
        lines.append("")
        lines.append("LoRA候補:")
        for item in result.get("lora_file_candidates", [])[:40]:
            lines.append(f"- {item['requested']} -> {item['candidate']} ({item['match']})")
        if not result.get("lora_file_candidates"):
            lines.append("- 候補なし")
        lines.append("")
        lines.append("workflowモデルパス補正候補:")
        for patch in result.get("model_path_patch_candidates", [])[:40]:
            lines.append(
                f"- node {patch.get('node_id')} / {patch.get('input')}: "
                f"{patch.get('value')} ({patch.get('match')})"
            )
        if not result.get("model_path_patch_candidates"):
            lines.append("- 候補なし")
        lines.append("")
        lines.append("欠損ノード候補:")
        for item in result.get("custom_node_candidates", [])[:60]:
            lines.append(f"- {item['missing_class']} -> {item['candidate_folder']} ({item['match']}: {item['evidence']})")
        if not result.get("custom_node_candidates"):
            missing = result.get("missing_node_classes") or []
            lines.append("- 候補なし" + (f" / object_info未検出: {', '.join(missing[:20])}" if missing else ""))
        for warning in result.get("warnings", []):
            lines.append(f"注意: {warning}")
        return "\n".join(lines)

    def check_codex(self):
        if self.codex_mode.get() == CODEX_MODE_CLI_EXEC:
            self.check_codex_cli()
            return
        def worker():
            try:
                self.ensure_codex_app_server()
                client = CodexAppServerClient(
                    normalize_codex_app_server_url(self.codex_app_server_url.get()),
                    Path.cwd(),
                    "接続確認です。短く返答してください。",
                    timeout=45,
                )
                try:
                    client.initialize()
                    account_info = client.request("account/read", {"refreshToken": True}, timeout=30)
                    account = account_info.get("account")
                    if not account:
                        self.log("Codex App Server接続OK。ただしアカウントが未認証です。`ログイン` を押してブラウザ認証してください。")
                        return
                finally:
                    client.close()
                email = account.get("email", "authenticated")
                plan = account.get("planType") or account.get("type", "")
                self.log(f"Codex App Server接続確認OK: {email} {plan}")
            except Exception as exc:
                self.log(f"Codex App Server接続確認失敗: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def check_codex_cli(self):
        def worker():
            path = self.codex_path.get().strip() or find_codex_executable()
            if not path:
                self.log("Codex CLIが見つかりません。`codex --version` が動く環境を確認してください。")
                return
            self.codex_path.set(path)
            try:
                result = subprocess.run(
                    [path, "--version"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                text = result.stdout.strip() or result.stderr.strip() or f"exit={result.returncode}"
                self.log("Codex CLI接続確認OK: " + text)
            except Exception as exc:
                self.log(f"Codex CLI接続確認失敗: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def launch_codex_app_server(self):
        try:
            self.ensure_codex_app_server()
        except Exception as exc:
            self.log(f"Codex App Server起動失敗: {exc}")

    def login_codex_app_server(self):
        def worker():
            try:
                self.ensure_codex_app_server()
                client = CodexAppServerClient(
                    normalize_codex_app_server_url(self.codex_app_server_url.get()),
                    Path.cwd(),
                    "",
                    timeout=60,
                )
                try:
                    client.initialize()
                    result = client.request("account/login/start", {"type": "chatgpt"}, timeout=30)
                finally:
                    client.close()
                auth_url = result.get("authUrl")
                if auth_url:
                    self.log("Codexログイン用ブラウザを開きます。認証後、もう一度 `接続確認` を押してください。")
                    webbrowser.open(auth_url)
                else:
                    self.log("Codexログイン開始: " + json.dumps(result, ensure_ascii=False))
            except Exception as exc:
                self.log(f"Codexログイン開始失敗: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def ensure_codex_app_server(self):
        url = normalize_codex_app_server_url(self.codex_app_server_url.get())
        self.codex_app_server_url.set(url)
        if self.codex_app_server_process and self.codex_app_server_process.poll() is None:
            return
        try:
            ws = SimpleWebSocket(url, timeout=2)
            ws.close()
            self.log(f"既存のCodex App Serverに接続します: {url}")
            return
        except Exception:
            pass
        codex_exe = self.codex_path.get().strip() or find_codex_executable()
        if not codex_exe:
            raise FileNotFoundError("Codexが見つかりません。先に Codex CLI をインストールして `codex --version` が動く状態にしてください。")
        self.codex_path.set(codex_exe)
        # 新バージョンの Codex CLI は ws://IP:PORT 形式を要求する
        _host, _port, _path = parse_ws_url(url)
        listen_addr = f"ws://{_host}:{_port}"
        self.codex_app_server_process = subprocess.Popen(
            [
                codex_exe,
                "app-server",
                "--listen",
                listen_addr,
            ],
            cwd=str(Path.cwd()),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self.log(f"Codex App Server起動: {url}")
        threading.Thread(target=self.read_codex_app_server_log, daemon=True).start()
        for _attempt in range(10):
            time.sleep(0.5)
            try:
                ws = SimpleWebSocket(url, timeout=2)
                ws.close()
                self.log("Codex App Server 起動確認OK")
                return
            except Exception:
                pass
        self.log("Codex App Server 起動確認タイムアウト。接続を試みます。")

    def read_codex_app_server_log(self):
        process = self.codex_app_server_process
        if not process or not process.stdout:
            return
        for line in process.stdout:
            self.log("[Codex App Server] " + line.rstrip())

    def stop_codex_app_server(self):
        process = self.codex_app_server_process
        if process and process.poll() is None:
            process.terminate()
            self.log("Codex App Server停止を要求しました。")
        self.codex_app_server_process = None

    def check_comfy(self):
        self.ensure_current_target_context()
        def worker():
            url = normalize_comfy_url(self.comfy_url.get())
            try:
                info = http_json("GET", f"{url}/system_stats", timeout=8)
                self.message_queue.put(("status", f"ComfyUI connected: {url}"))
                self.log("接続確認OK")
                self.log(json.dumps(info, ensure_ascii=False, indent=2)[:1500])
            except Exception as exc:
                self.message_queue.put(("status", "ComfyUI接続失敗"))
                self.log(f"接続確認失敗: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def launch_comfy(self):
        self.ensure_current_target_context()
        main_path = self.comfy_main_path.get().strip()
        if not main_path:
            messagebox.showwarning(APP_TITLE, "ComfyUI main.pyを選択してください。")
            return
        path = Path(main_path)
        if not path.exists():
            messagebox.showerror(APP_TITLE, "main.pyが見つかりません。")
            return
        if self.comfy_process and self.comfy_process.poll() is None:
            messagebox.showinfo(APP_TITLE, "ComfyUIはすでに起動中です。")
            return
        try:
            python_exe = self.comfy_python_path.get().strip() or find_python_for_main(path)
            self.comfy_python_path.set(python_exe)
            self.comfy_process = subprocess.Popen(
                [python_exe, str(path)],
                cwd=str(path.parent),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            self.log(f"ComfyUI起動: {path}")
            self.log(f"使用Python: {python_exe}")
            threading.Thread(target=self.pipe_comfy_log, daemon=True).start()
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"ComfyUI起動に失敗しました:\n{exc}")

    def stop_comfy(self):
        if not self.comfy_process:
            self.log("このアプリから起動したComfyUIプロセスはありません。既に外部で起動している場合は、そのターミナルで停止してください。")
            return
        if self.comfy_process.poll() is not None:
            self.log("ComfyUIプロセスは既に終了しています。")
            self.comfy_process = None
            return
        if not messagebox.askyesno(APP_TITLE, "このアプリから起動したComfyUIを停止しますか？"):
            return
        try:
            self.log("ComfyUI停止を要求しています...")
            self.comfy_process.terminate()
            try:
                self.comfy_process.wait(timeout=8)
                self.log("ComfyUIを停止しました。")
            except subprocess.TimeoutExpired:
                self.log("通常停止できないため強制終了します。")
                self.comfy_process.kill()
                self.comfy_process.wait(timeout=5)
                self.log("ComfyUIを強制終了しました。")
        except Exception as exc:
            self.log(f"ComfyUI停止に失敗: {exc}")
        finally:
            self.comfy_process = None

    def pipe_comfy_log(self):
        if not self.comfy_process or not self.comfy_process.stdout:
            return
        for line in self.comfy_process.stdout:
            if line.strip():
                self.log("[ComfyUI] " + line.rstrip())

    def load_workflow(self):
        path = self.workflow_file.get().strip()
        if not path:
            messagebox.showwarning(APP_TITLE, "workflow JSONを選択してください。")
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                self.workflow_data = json.load(handle)
            self.original_workflow_data = json.loads(json.dumps(self.workflow_data, ensure_ascii=False))
            self.workflow_path = Path(path)
            linked_ui_path = ui_workflow_path_for_api(self.workflow_path)
            if linked_ui_path:
                try:
                    with open(linked_ui_path, "r", encoding="utf-8") as handle:
                        linked_ui_data = json.load(handle)
                    if is_ui_workflow(linked_ui_data):
                        self.original_workflow_data = linked_ui_data
                        self.log(f"対応するUI workflowを検出: {linked_ui_path}")
                    else:
                        self.log(f"対応候補はありますがUI workflow形式ではありません: {linked_ui_path}")
                except Exception as exc:
                    self.log(f"対応するUI workflowの読込に失敗: {linked_ui_path} / {exc}")
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"workflowを読み込めません:\n{exc}")
            return

        self.last_prompt_error = ""
        self.last_history = None
        self.last_queue_error_summary = ""
        self.last_queue_status = ""
        self.runtime_code_context = {}
        self.runtime_diagnosis_text = ""

        if is_ui_workflow(self.workflow_data):
            self.ui_api_notes = (
                "UI workflowとして解析だけ行いました。"
                "ComfyUIへの送信、API形式への変換、Error取得は 05. Queue実行 を押すまで行いません。"
            )
            self.log("UI形式workflowを解析しました。Queue実行はまだ行っていません。")
        elif is_api_workflow(self.workflow_data):
            self.ui_api_notes = (
                "API workflowとして解析だけ行いました。"
                "入力補正、ComfyUIへの送信、Error取得は 05. Queue実行 を押すまで行いません。"
            )
            self.log("API形式workflowを解析しました。Queue実行はまだ行っていません。")

        self.prompt_candidates = find_prompt_candidates(self.workflow_data)
        self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
        self.prompt_list.delete(0, END)
        for label, _ref, value in self.prompt_candidates:
            short = value.replace("\n", " ")
            if len(short) > 80:
                short = short[:80] + "..."
            self.prompt_list.insert(END, f"{label}: {short}")

        self.refresh_inventory_views()
        self.refresh_api_execution_info()
        info = workflow_summary(self.workflow_data)
        self.log(f"Workflow読込: {path}")
        self.log(info)
        self.update_next_action()
        self.repair_rank_text.set(self.build_repair_rank_summary())

    def refresh_api_execution_info(self):
        if self.workflow_data is None:
            self.api_status_text.set("API workflow未読込")
            self.last_api_detail = ""
            self.manual_preflight_errors = []
            self.manual_error_text.set("未診断")
            self.repair_rank_text.set("未診断")
            return
        output_summary = summarize_output_nodes(self.workflow_data)
        format_name = "API形式" if is_api_workflow(self.workflow_data) else "UI形式" if is_ui_workflow(self.workflow_data) else "不明形式"
        output_count = len(collect_output_nodes(self.workflow_data))
        if is_api_workflow(self.workflow_data) and output_count:
            self.api_status_text.set(f"{format_name}: Doctor AppからQueue実行できます。出力ノード候補 {output_count}件。")
        elif is_api_workflow(self.workflow_data):
            self.api_status_text.set(f"{format_name}: 出力ノード候補が見つかりません。Queue前に確認してください。")
        else:
            self.api_status_text.set(f"{format_name}: ブラウザ確認用です。Queue実行時にAPI変換が必要です。")
        lines = []
        if self.ui_api_notes:
            lines.append("UI/API対応メモ:")
            lines.append(self.ui_api_notes)
            lines.append("")
        lines.append(output_summary)
        if self.last_change_summary:
            lines.append("")
            lines.append("直近の修正差分:")
            lines.append(self.last_change_summary)
        if self.last_queue_status:
            lines.append("")
            lines.append("Queue状態:")
            lines.append(self.last_queue_status)
        if self.last_queue_error_summary:
            lines.append("")
            lines.append("直近のエラー:")
            lines.append(self.last_queue_error_summary[:3000])
        if self.runtime_diagnosis_text:
            lines.append("")
            lines.append("Runtimeコード診断:")
            lines.append(self.runtime_diagnosis_text)
        self.last_api_detail = "\n".join(lines)
        self.manual_error_text.set(self.build_manual_error_summary())
        self.repair_rank_text.set(self.build_repair_rank_summary())

    def build_manual_error_summary(self):
        items = []
        for error in self.manual_preflight_errors:
            items.append(error)
        if self.workflow_data is not None and not collect_output_nodes(self.workflow_data):
            items.append("出力ノード不足: SaveImage / PreviewImage / VideoCombine等は人間が目的に応じて追加")
        prompts = (self.workflow_inventory or {}).get("prompts", []) if self.workflow_inventory else []
        for prompt in prompts:
            text = str(prompt.get("text", "")).strip()
            if not text or text in {"[REDACTED_SECRET]", "None", "null"}:
                items.append(f"プロンプト不足: node {prompt.get('node_id')} / {prompt.get('field')}")
        error_text = self.last_prompt_error or ""
        lower = error_text.lower()
        if "api_key" in lower or "api key" in lower:
            items.append("APIキー不足/無効: APIキーは人間が確認して入力")
        if "invalid image file" in lower or "loadimage" in lower or "image -" in lower:
            items.append("参照画像不足/パス不一致: 使う画像は人間が選択。任意参照ならT2I扱いへ")
        if "required image" in lower or "required image入力" in lower or "画像リンク形式ではありません" in lower:
            items.append("必須IMAGE入力不足: 参照画像または前段画像の接続を人間がUI workflowで確認")
        if "prompt" in lower and "required input is missing" in lower:
            items.append("生成プロンプト不足: 内容は人間が指定")
        if not items:
            return "現時点で明確な手動修正Errorはありません。Queue失敗が出たらここを更新します。"
        deduped = []
        for item in items:
            if item not in deduped:
                deduped.append(item)
        return "\n".join(f"- {item}" for item in deduped[:8])

    def build_repair_rank_summary(self, api_detail=None):
        if api_detail is None:
            api_detail = self.last_api_detail
        lines = []
        next_action = self.next_action_text.get().strip()
        if next_action and next_action != "まず workflow JSON を読み込んでください。":
            lines.append("次にやる1手:")
            lines.append(next_action)
            lines.append("")
        if api_detail:
            lines.append("API実行確認 / 修正差分:")
            lines.append(api_detail)
            lines.append("")
        if self.proposed_safe_patches:
            lines.append(f"ランクA: safe_patches {len(self.proposed_safe_patches)}件")
            for patch in self.proposed_safe_patches[:8]:
                lines.append(f"  - {safe_patch_label(patch)}")
        risky_by_rank = {"B": 0, "C": 0, "D": 0}
        for action in self.proposed_risky_actions:
            rank = action.get("rank") or classify_risky_action_rank(action)
            if rank in risky_by_rank:
                risky_by_rank[rank] += 1
        if risky_by_rank["B"]:
            lines.append(f"ランクB: git clone / 依存関係修復 {risky_by_rank['B']}件")
        if risky_by_rank["C"]:
            lines.append(f"ランクC: attention等の推奨環境 {risky_by_rank['C']}件")
        if risky_by_rank["D"]:
            lines.append(f"ランクD: PyTorch交換 {risky_by_rank['D']}件（Undo不可）")
        if self.proposed_risky_actions:
            lines.append("危険操作注意:")
            for action in self.proposed_risky_actions[:8]:
                rank = action.get("rank") or classify_risky_action_rank(action)
                lines.append(f"  - ランク{rank}: {risky_action_label(action)}")
        if self.runtime_diagnosis_text:
            lines.append("Runtimeコード診断:")
            lines.append(self.runtime_diagnosis_text)
        parsed = parse_queue_error(self.last_prompt_error)
        if parsed.get("type") == "missing_node_type":
            class_type = (parsed.get("extra_info") or {}).get("class_type", "custom node")
            candidate = self.best_custom_node_candidate_for(class_type)
            if candidate:
                lines.append(f"ランクB候補: {class_type} は {Path(candidate.get('candidate_folder', '')).name} の更新/有効化が必要かもしれません")
        if lines:
            lines.append("")
            lines.append("進め方:")
            lines.append("1. `Codex Agentの診断` で方針を確認")
            lines.append("2. workflow修正、依存関係修復、Core PatchのどれかをCodex Agentに具体化させる")
            lines.append("3. 実行が必要な操作は、復元方法を確認してから個別に進める")
        if not lines:
            return "自動修正候補はまだありません。診断開始、Queue実行、再診断の順に進めてください。"
        return "\n".join(lines)

    def refresh_inventory_views(self):
        inv = self.workflow_inventory or {"models": [], "loras": [], "node_classes": {}}
        for tree in (self.models_tree, self.lora_tree, self.nodes_tree):
            for item in tree.get_children():
                tree.delete(item)
        for model in inv.get("models", []):
            self.models_tree.insert(
                "",
                END,
                values=(model.get("kind", ""), model.get("name", ""), model.get("node_id", ""), model.get("field", "")),
            )
        for lora in inv.get("loras", []):
            self.lora_tree.insert(
                "",
                END,
                values=(
                    lora.get("name", ""),
                    lora.get("strength_model", ""),
                    lora.get("strength_clip", ""),
                    lora.get("node_id", ""),
                ),
            )
        for class_type, count in sorted(inv.get("node_classes", {}).items()):
            self.nodes_tree.insert("", END, values=(class_type, count))

    def on_prompt_select(self, _event=None):
        selection = self.prompt_list.curselection()
        if not selection:
            return
        _label, _ref, value = self.prompt_candidates[selection[0]]
        self.status_text.set(f"プロンプト候補: {value[:120]}")

    def apply_prompt(self):
        messagebox.showinfo(APP_TITLE, "プロンプト書き換えUIは削除しました。プロンプトはworkflow側で手動編集してください。")

    def load_candidates_without_reloading_file(self):
        self.prompt_candidates = find_prompt_candidates(self.workflow_data)
        self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
        self.refresh_inventory_views()
        self.refresh_api_execution_info()
        self.prompt_list.delete(0, END)
        for label, _ref, value in self.prompt_candidates:
            short = value.replace("\n", " ")
            if len(short) > 80:
                short = short[:80] + "..."
            self.prompt_list.insert(END, f"{label}: {short}")

    def save_prepared_workflows(self):
        if not self.workflow_path:
            return
        try:
            saved = save_api_workflow(self.workflow_path, self.workflow_data)
            self.log(f"送信用API JSONを保存: {saved}")
            if is_ui_workflow(self.original_workflow_data):
                ui_saved = save_doctor_ui_workflow(self.workflow_path, self.original_workflow_data)
                self.log(f"確認用UI workflowを保存: {ui_saved}")
                self.announce_ui_api_paths(saved, ui_saved)
            else:
                ui_path = ui_workflow_path_for_api(self.workflow_path)
                if ui_path and ui_path.exists():
                    self.log(f"対応する元UI workflowを検出: {ui_path}")
                    self.chat(
                        "Doctor",
                        "送信用API JSONを保存しました。\n\n"
                        f"実行用API workflow:\n{saved}\n\n"
                        f"対応する元UI workflow:\n{ui_path}\n\n"
                        "API形式はComfyUIブラウザで開くと空キャンパスに見えることがあります。"
                    )
                else:
                    self.log("確認用UI workflowは保存しませんでした。元UIキャンパス情報を検出できません。")
        except Exception as exc:
            self.log(f"送信用workflow保存に失敗: {exc}")

    def announce_ui_api_paths(self, api_path, ui_path):
        self.chat(
            "Doctor",
            "Queue実行用にAPI形式workflowを自動生成しました。\n"
            "これは内部処理なので、ComfyUIブラウザで開く必要はありません。\n\n"
            f"実行用API workflow:\n{api_path}\n\n"
            f"確認用UI workflow:\n{ui_path}\n\n"
            "Doctorが修正した内容をブラウザで確認する場合は、"
            "元のworkflowではなく、この doctor.ui.json をComfyUIで開いてください。"
        )

    def queue_workflow(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "workflowを読み込んでください。")
            return
        self.ensure_current_target_context()
        self.ensure_default_repair_paths()
        self.manual_preflight_errors = []
        self.log("Queue実行準備: ComfyUIへ送信する前の入力補正を開始します。")
        object_info = get_comfy_object_info(self.comfy_url.get())
        if not is_api_workflow(self.workflow_data):
            self.log("UI→API変換: Queue実行用に内部で自動変換します。")
            converted, warnings = convert_ui_to_api_workflow(self.workflow_data, object_info=object_info)
            self.workflow_data = converted
            for warning in warnings:
                self.log("変換メモ: " + warning)
            if warnings:
                self.chat(
                    "Doctor",
                    "UI→API自動変換で以下のメモが発生しました。\n"
                    "変換に失敗している場合は、ComfyUIブラウザでworkflowを開き、\n"
                    "API形式で保存し直してから再試行してください。\n\n"
                    + "\n".join(f"- {w}" for w in warnings)
                )
        if is_api_workflow(self.workflow_data):
            sanitized, sanitize_warnings = sanitize_api_workflow_for_execution(self.workflow_data)
            self.workflow_data = sanitized
            for warning in sanitize_warnings:
                self.log(warning)
            normalize_warnings = normalize_api_inputs_with_object_info(self.workflow_data, object_info)
            image_warnings = adapt_optional_image_refs(
                self.workflow_data,
                object_info,
                self.workflow_path,
                self.comfy_main_path.get().strip(),
            )
            image_input_warnings, image_input_errors = validate_and_fix_image_inputs(self.workflow_data, object_info)
            filename_warnings = normalize_save_image_prefixes(self.workflow_data)
            if image_warnings or image_input_warnings or filename_warnings or sanitize_warnings:
                self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
                self.refresh_inventory_views()
            for warning in normalize_warnings:
                self.log("API補正メモ: " + warning)
            for warning in image_warnings:
                self.log("参照画像メモ: " + warning)
            for warning in image_input_warnings:
                self.log("IMAGE入力補正: " + warning)
            for warning in filename_warnings:
                self.log("保存名補正: " + warning)
            if image_input_errors:
                for error in image_input_errors:
                    self.log("IMAGE入力エラー: " + error)
                self.manual_preflight_errors = [
                    "必須IMAGE入力不足: " + error for error in image_input_errors
                ]
                self.last_prompt_error = "\n".join(image_input_errors)
                self.last_queue_error_summary = "Queue送信前に安全停止:\n" + "\n".join(image_input_errors)
                self.last_queue_status = "Queue送信前に安全停止: 手動修正が必要なIMAGE入力があります。"
                self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
                self.refresh_inventory_views()
                if is_api_workflow(self.workflow_data) and self.workflow_path:
                    self.save_prepared_workflows()
                self.refresh_api_execution_info()
                self.log("Queue送信前に安全停止しました。手動修正が必要なError欄を確認してください。")
                messagebox.showwarning(
                    APP_TITLE,
                    "required IMAGE入力が不正です。ログの IMAGE入力エラー を確認してください。Queue実行を中止します。"
                )
                return
            self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
            self.refresh_inventory_views()
            if is_api_workflow(self.workflow_data) and self.workflow_path:
                self.save_prepared_workflows()
            if not is_api_workflow(self.workflow_data):
                self.log("UI→API変換失敗: API形式への変換後もapi_workflow判定を通過しませんでした。")
                self.chat(
                    "Doctor",
                    "UI→API変換に失敗しました。\n\n"
                    "原因として以下が考えられます：\n"
                    "- SetNode / GetNode / Reroute 等の特殊ノードが未対応の接続構造になっている\n"
                    "- workflow内に孤立ノードや未接続の必須入力がある\n"
                    "- ComfyUIに接続されていないため object_info を取得できていない\n\n"
                    "ComfyUIブラウザでworkflowを開き、メニューから「Save (API format)」で\n"
                    "API形式JSONを保存してから再度読み込んでください。"
                )
                messagebox.showwarning(
                    APP_TITLE,
                    "UI→API変換に失敗しました。\n"
                    "回答欄に詳細と対処法を表示しました。"
                )
                return
        output_nodes = collect_output_nodes(self.workflow_data)
        self.refresh_api_execution_info()
        if not output_nodes:
            if not messagebox.askyesno(
                APP_TITLE,
                "API workflow内に SaveImage / PreviewImage / VideoCombine などの出力ノード候補が見つかりません。\n"
                "このままQueue実行しても出力を取得できない可能性があります。\n\n"
                "それでも実行しますか？"
            ):
                return
        if not messagebox.askyesno(APP_TITLE, "ComfyUIにQueue実行してよいですか？"):
            return
        self.last_queue_status = "Queue実行中: ComfyUIへ送信しています。"
        self.refresh_api_execution_info()
        self.log("Queue実行開始: ComfyUIへworkflowを送信します。")
        threading.Thread(target=self.queue_worker, daemon=True).start()

    def queue_worker(self):
        url = normalize_comfy_url(self.comfy_url.get())
        payload = {"prompt": self.workflow_data, "client_id": self.client_id}
        self.message_queue.put(("progress_start", ""))
        self.last_prompt_error = ""
        self.last_history = None
        self.last_queue_error_summary = ""
        self.last_queue_status = "Queue実行中: prompt送信中"
        try:
            result = http_json("POST", f"{url}/prompt", payload=payload, timeout=30)
            prompt_id = result.get("prompt_id")
            self.last_prompt_id = prompt_id
            self.last_queue_status = f"Queue実行中: prompt_id={prompt_id}"
            self.log(f"Queue投入: prompt_id={prompt_id}")
            self.poll_history(url, prompt_id)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            self.last_prompt_error = f"HTTP {exc.code}\n{body}"
            self.last_queue_error_summary = self.last_prompt_error
            self.last_queue_status = f"Queue実行終了: HTTP {exc.code} エラー"
            self.log(f"Queue失敗: HTTP {exc.code}\n{body}")
        except Exception as exc:
            self.last_prompt_error = str(exc)
            self.last_queue_error_summary = str(exc)
            self.last_queue_status = "Queue実行終了: エラー"
            self.log(f"Queue失敗: {exc}")
        finally:
            if not self.last_queue_status.startswith("Queue実行終了"):
                if self.last_queue_error_summary:
                    self.last_queue_status = "Queue実行終了: エラーあり"
                elif self.last_history is not None:
                    self.last_queue_status = "Queue実行終了: 完了"
                else:
                    self.last_queue_status = "Queue実行終了: 結果未取得"
            if self.last_prompt_error:
                self.analyze_runtime_error()
            self.log(self.last_queue_status)
            self.refresh_api_execution_info()
            self.post_queue_result_to_chat()
            self.message_queue.put(("next_action", ""))
            self.message_queue.put(("progress_stop", ""))

    def poll_history(self, url, prompt_id):
        if not prompt_id:
            return
        poll_start = time.time()
        POLL_MAX = 360
        NOTIFY_INTERVAL = 30  # 秒ごとに経過時間をチャット欄へ出す
        last_notify = poll_start
        for attempt in range(POLL_MAX):
            try:
                history = http_json("GET", f"{url}/history/{prompt_id}", timeout=15)
                if isinstance(history, dict) and prompt_id in history:
                    self.last_history = history[prompt_id]
                    history_errors = summarize_history_errors(self.last_history)
                    if history_errors:
                        self.last_queue_error_summary = history_errors
                        self.last_prompt_error = history_errors
                        self.log("実行履歴エラー:\n" + history_errors)
                        self.analyze_runtime_error()
                    self.log("生成完了を検出しました。")
                    if self.autofetch_outputs.get():
                        self.fetch_outputs(url, history[prompt_id])
                    self.last_queue_status = "Queue実行終了: 完了"
                    self.refresh_api_execution_info()
                    self.message_queue.put(("next_action", ""))
                    return
                queue_info = http_json("GET", f"{url}/queue", timeout=15)
                running = len(queue_info.get("queue_running", [])) if isinstance(queue_info, dict) else "?"
                pending = len(queue_info.get("queue_pending", [])) if isinstance(queue_info, dict) else "?"
                self.last_queue_status = f"Queue実行中: running={running}, pending={pending}"
                self.refresh_api_execution_info()
                self.log(f"進捗確認中: running={running}, pending={pending}")
            except Exception as exc:
                self.log(f"進捗確認エラー: {exc}")
            now = time.time()
            elapsed = int(now - poll_start)
            if now - last_notify >= NOTIFY_INTERVAL:
                last_notify = now
                remaining = int((POLL_MAX * 2 - elapsed) / 60)
                self.chat(
                    "Doctor",
                    f"ComfyUI生成中です（経過 {elapsed}秒）。\n"
                    f"ComfyUIが意図せず停止した場合は、ComfyUI側を確認して「停止」を押してください。\n"
                    f"タイムアウトまで残り約 {max(remaining, 0)} 分。"
                )
            time.sleep(2)
        self.log("タイムアウト: /historyに結果が出ませんでした。")
        self.last_prompt_error = "タイムアウト: /historyに結果が出ませんでした。"
        self.last_queue_error_summary = self.last_prompt_error
        self.last_queue_status = "Queue実行終了: タイムアウト"
        self.refresh_api_execution_info()
        self.message_queue.put(("next_action", ""))

    def fetch_outputs(self, url, history_item):
        out_dir = self.get_output_dir_path()
        out_dir.mkdir(parents=True, exist_ok=True)
        files = collect_output_files(history_item)
        if not files:
            self.log("取得できる出力ファイルがありませんでした。")
            self.message_queue.put(("output", "出力なし: historyに取得可能な画像/動画/音声がありません。"))
            return
        for item in files:
            params = {
                "filename": item.get("filename", ""),
                "subfolder": item.get("subfolder", ""),
                "type": item.get("type", "output"),
            }
            view_url = f"{url}/view?{urllib.parse.urlencode(params)}"
            try:
                data = http_bytes(view_url)
                dest = out_dir / item.get("filename", "output.bin")
                dest.write_bytes(data)
                self.log(f"出力保存: {dest}")
                self.message_queue.put(("output", str(dest)))
            except Exception as exc:
                self.log(f"出力取得失敗: {item.get('filename')} / {exc}")

    def post_queue_result_to_chat(self):
        lines = [
            "Queue実行が終了しました。",
            "",
            f"状態: {self.last_queue_status or '不明'}",
        ]
        error_text = (self.last_queue_error_summary or self.last_prompt_error or "").strip()
        if error_text:
            short = error_text
            if len(short) > 3500:
                short = short[:3500] + "\n...TRUNCATED..."
            lines.extend([
                "",
                "結果:",
                "エラーを検出しました。",
                "",
                "確定エラー:",
                short,
                "",
                "次におすすめ:",
                "よくある質問から「動かないworkflowの原因探索と修復を行いたい」を選んで、Codex Agentに送ってください。",
            ])
        else:
            lines.extend(["", "結果:", "エラーは検出されませんでした。"])
            if self.last_history is not None:
                files = collect_output_files(self.last_history)
                if files:
                    lines.extend(["", "出力:"])
                    for item in files[:20]:
                        filename = item.get("filename", "")
                        subfolder = item.get("subfolder", "")
                        item_type = item.get("type", "")
                        label = "/".join(part for part in (subfolder, filename) if part)
                        lines.append(f"- {label} ({item_type})")
                else:
                    lines.extend(["", "出力: 取得可能な出力ファイルは見つかりませんでした。"])
        self.chat("Doctor", "\n".join(lines))

    def analyze_runtime_error(self):
        error_text = self.last_prompt_error or self.last_queue_error_summary or ""
        locations = extract_stack_trace_locations(error_text)
        contexts = []
        for location in locations:
            if not is_comfy_runtime_path(location["path"]):
                continue
            context = read_code_context(location["path"], location["line"], radius=10)
            if context:
                context["function"] = location.get("function", "")
                context["matches"] = []
                if Path(location["path"]).name in {"av_model.py", "model.py"}:
                    context["matches"].extend(find_lines_matching(location["path"], r"caption_channels|cross_attention_dim|audio_cross_attention_dim|view\(|reshape\(|torch\.split|split_with_sizes", limit=40))
                contexts.append(context)
            if len(contexts) >= 8:
                break
        self.runtime_code_context = {
            "stack_locations": locations[:30],
            "code_contexts": contexts,
        }
        diagnosis = []
        lowered = error_text.lower()
        if "split_with_sizes" in lowered and "av_model.py" in lowered:
            diagnosis.append("LTX-AV Runtime候補: av_model.py のcontext分割サイズと実テンソル次元が不一致です。workflow修正だけでなくComfyUI本体コード/モデル検出の問題を疑います。")
            self.add_ltx_av_core_patch_candidates(contexts)
        if "view size is not compatible" in lowered and ("av_model.py" in lowered or "model.py" in lowered):
            diagnosis.append("LTX Runtime候補: torch.split後などの非連続テンソルに view() を使っている可能性があります。reshape() へのCore Patch候補です。")
            self.add_ltx_av_core_patch_candidates(contexts)
        if contexts and not diagnosis:
            first = contexts[0]
            diagnosis.append(f"Runtimeコード調査候補: {first['path']}:{first['line']} 周辺コードを診断パックに追加しました。")
        if diagnosis:
            self.runtime_diagnosis_text = "\n".join(f"- {item}" for item in diagnosis)
            self.log("Runtimeコード診断を追加しました。")
            self.refresh_patch_lists()

    def add_ltx_av_core_patch_candidates(self, contexts):
        paths = {Path(context["path"]).name: context["path"] for context in contexts}
        actions = []
        av_path = paths.get("av_model.py")
        model_path = paths.get("model.py")
        if av_path:
            actions.append({
                "type": "core_patch",
                "rank": "D",
                "risk": "ComfyUI本体ファイルを編集します。git pullで上書きされる可能性があります。",
                "target": av_path,
                "description": "LTX-AV context split fallback と a_context view→reshape",
                "patches": [
                    {
                        "path": av_path,
                        "old": (
                            "        v_context_dim = self.caption_channels if self.caption_proj_before_connector is False else video_dim\n"
                            "        a_context_dim = self.caption_channels if self.caption_proj_before_connector is False else audio_dim\n"
                            "        v_context, a_context = torch.split(\n"
                            "            context, [v_context_dim, a_context_dim], len(context.shape) - 1\n"
                            "        )\n"
                        ),
                        "new": (
                            "        total_context_dim = context.shape[-1]\n"
                            "        v_context_dim = self.caption_channels if self.caption_proj_before_connector is False else video_dim\n"
                            "        a_context_dim = self.caption_channels if self.caption_proj_before_connector is False else audio_dim\n"
                            "        if v_context_dim + a_context_dim != total_context_dim:\n"
                            "            v_context_dim = total_context_dim // 2\n"
                            "            a_context_dim = total_context_dim - v_context_dim\n"
                            "\n"
                            "        v_context, a_context = torch.split(\n"
                            "            context, [v_context_dim, a_context_dim], len(context.shape) - 1\n"
                            "        )\n"
                        ),
                    },
                    {
                        "path": av_path,
                        "old": "        a_context = a_context.view(batch_size, -1, audio_dim)\n",
                        "new": "        a_context = a_context.reshape(batch_size, -1, audio_dim)\n",
                    },
                ],
            })
        if model_path:
            actions.append({
                "type": "core_patch",
                "rank": "D",
                "risk": "ComfyUI本体ファイルを編集します。git pullで上書きされる可能性があります。",
                "target": model_path,
                "description": "LTX model context view→reshape",
                "patches": [
                    {
                        "path": model_path,
                        "old": "        context = context.view(batch_size, -1, x.shape[-1])\n",
                        "new": "        context = context.reshape(batch_size, -1, x.shape[-1])\n",
                    },
                ],
            })
        if not actions:
            return
        existing_keys = {
            (action.get("type"), action.get("target"), action.get("description"))
            for action in self.proposed_risky_actions
        }
        for action in actions:
            key = (action.get("type"), action.get("target"), action.get("description"))
            if key not in existing_keys:
                self.proposed_risky_actions.append(action)

    def refresh_patch_lists(self):
        self.safe_patch_list.delete(0, END)
        for patch in self.proposed_safe_patches:
            self.safe_patch_list.insert(END, safe_patch_label(patch))
        self.risky_action_list.delete(0, END)
        for action in self.proposed_risky_actions:
            self.risky_action_list.insert(END, risky_action_label(action))

    def extract_patch_proposal(self):
        obj = extract_first_json_object(self.last_codex_answer)
        if not obj:
            messagebox.showwarning(APP_TITLE, "Codex回答からJSON修正案を抽出できませんでした。")
            return
        self.proposed_safe_patches = obj.get("safe_patches", []) or obj.get("patches", []) or []
        self.proposed_risky_actions = obj.get("risky_actions", []) or []
        if not isinstance(self.proposed_safe_patches, list):
            self.proposed_safe_patches = []
        if not isinstance(self.proposed_risky_actions, list):
            self.proposed_risky_actions = []
        self.refresh_patch_lists()
        self.log(f"修正案抽出: safe={len(self.proposed_safe_patches)}, risky={len(self.proposed_risky_actions)}")
        self.refresh_api_execution_info()
        self.update_next_action()

    def create_model_path_patch_candidates(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "workflowを読み込んでください。")
            return
        try:
            self.ensure_default_repair_paths()
            if self.search_roots:
                result = self.build_folder_scan_result()
                self.folder_scan_result = result
                self.message_queue.put(("search_result", self.format_folder_scan_result(result)))
            else:
                result = self.folder_scan_result
            patches = result.get("model_path_patch_candidates", []) if isinstance(result, dict) else []
            if not patches:
                messagebox.showinfo(APP_TITLE, "モデルパス補正候補はありません。探索フォルダを追加して再実行してください。")
                return
            existing = list(self.proposed_safe_patches)
            self.proposed_safe_patches = self.dedupe_patches(existing + patches)
            self.refresh_patch_lists()
            self.log(f"モデルパス補正候補をsafe_patchesへ追加: {len(patches)}件")
            self.refresh_api_execution_info()
            self.update_next_action()
            self.repair_rank_text.set(self.build_repair_rank_summary())
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"モデルパス補正候補の作成に失敗しました:\n{exc}")

    def update_next_action(self):
        self.next_action_patch = None
        if self.workflow_data is None:
            self.next_action_text.set("次の1手: workflow読込\n左上でworkflow JSONを選び、`読込` を押してください。")
            return
        if self.last_prompt_error:
            parsed = parse_queue_error(self.last_prompt_error)
            if parsed.get("type") == "missing_node_type":
                extra = parsed.get("extra_info") or {}
                class_type = extra.get("class_type", "")
                node_id = extra.get("node_id", "")
                details = parsed.get("details", "")
                node_label = f"{class_type}" if class_type else "欠損ノード"
                if node_id:
                    node_label += f" / node {node_id}"
                elif details:
                    node_label += f" / {details}"
                candidate = self.best_custom_node_candidate_for(class_type)
                if candidate:
                    folder = candidate.get("candidate_folder", "")
                    name = Path(folder).name if folder else "候補custom node"
                    self.next_action_text.set(
                        "次の1手: Queue失敗を元に提案\n"
                        f"確定エラー: {node_label} が今のComfyUIにありません。\n"
                        f"探索結果では `{name}` に候補があります。\n\n"
                        f"候補: {folder}\n\n"
                        "まず、そのcustom nodeを更新/有効化してComfyUIを再起動してください。\n"
                        "このアプリから実行する場合は、危険操作として git clone / junction / requirements を確認付きで行います。\n"
                        "失敗時は可能な範囲でUndoします。"
                    )
                else:
                    self.next_action_text.set(
                        "次の1手: Queue失敗を元に提案\n"
                        f"確定エラー: {node_label} が今のComfyUIにありません。\n"
                        "探索済みフォルダ内に高信頼候補が見つかりません。\n"
                        "`2. 再診断` で、git clone候補をrisky_actionsとして出させてください。"
                    )
                return
            self.next_action_text.set(
                "次の1手: Queue失敗を元に再診断\n"
                f"{parsed.get('type', 'error')}: {parsed.get('message', self.last_prompt_error)[:220]}\n"
                "`2. 再診断` を押してください。"
            )
            return
        result = self.folder_scan_result if isinstance(self.folder_scan_result, dict) else {}
        patches = result.get("model_path_patch_candidates", []) or []
        if not patches and self.search_roots:
            try:
                result = self.build_folder_scan_result()
                self.folder_scan_result = result
                patches = result.get("model_path_patch_candidates", []) or []
                self.message_queue.put(("search_result", self.format_folder_scan_result(result)))
            except Exception as exc:
                self.next_action_text.set(f"次の1手: 指定フォルダ探索\n探索に失敗しました: {exc}")
                return
        patch = self.pick_best_next_patch(patches)
        if patch:
            self.next_action_patch = patch
            self.next_action_text.set(
                "次の1手: モデルパス補正\n"
                f"node {patch.get('node_id')} / {patch.get('input')}\n"
                f"→ {patch.get('value')}\n"
                "これはworkflow内の文字列変更だけです。コピー、リンク、pip install、git cloneは行いません。"
            )
            return
        if self.proposed_safe_patches:
            patch = self.proposed_safe_patches[0]
            self.next_action_patch = patch
            self.next_action_text.set(
                "次の1手: Codex修正案を1件だけ適用\n"
                f"{safe_patch_label(patch)}\n"
                "内容を確認して `この1手を適用` を押してください。"
            )
            return
        if self.last_history is not None:
            files = collect_output_files(self.last_history)
            if files:
                self.next_action_text.set(f"次の1手: 出力確認\n生成物を {len(files)} 件取得しました。下の `取得した出力` を確認してください。")
            else:
                self.next_action_text.set("次の1手: 再診断\n実行は終わりましたが取得できる出力がありません。`2. 再診断` を押してください。")
            return
        if is_api_workflow(self.workflow_data) and collect_output_nodes(self.workflow_data):
            self.next_action_text.set("次の1手: Queue実行\nAPI workflowと出力ノード候補があります。緑の `Queue実行` を押してください。")
            return
        if self.search_roots:
            self.next_action_text.set("次の1手: 診断開始\n探索フォルダは登録済みです。`1. 診断開始` を押してください。")
        else:
            self.next_action_text.set("次の1手: 探索フォルダ追加\n左の `探索` タブで models / custom_nodes の場所を追加してください。")

    def best_custom_node_candidate_for(self, class_type):
        if not class_type or not isinstance(self.folder_scan_result, dict):
            return None
        candidates = self.folder_scan_result.get("custom_node_candidates", []) or []
        matched = [item for item in candidates if item.get("missing_class") == class_type]
        if not matched:
            return None
        def score(item):
            folder = item.get("candidate_folder", "").lower()
            evidence = item.get("evidence", "").lower()
            match = item.get("match", "")
            points = 0
            if match == "folder_name":
                points -= 30
            if evidence.endswith(".py"):
                points -= 20
            if "kjnode" in folder or "kjnodes" in folder:
                points -= 15
            if "easy-use" in folder:
                points -= 8
            if "logicutils" in folder:
                points -= 8
            if "example_workflows" in folder or "examples" in folder or "readme" in evidence:
                points += 25
            return points, len(folder)
        return sorted(matched, key=score)[0]

    def pick_best_next_patch(self, patches):
        if not patches:
            return None
        existing_keys = {
            (str(p.get("node_id")), p.get("input"), self.normalize_model_value(p.get("value", "")))
            for p in self.proposed_safe_patches
        }
        candidates = []
        for patch in patches:
            key = (str(patch.get("node_id")), patch.get("input"), self.normalize_model_value(patch.get("value", "")))
            if key in existing_keys:
                candidates.append((0, patch))
            elif patch.get("match") == "exact":
                candidates.append((1, patch))
            elif patch.get("match") == "partial":
                candidates.append((2, patch))
            else:
                candidates.append((3, patch))
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    def apply_next_action(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "workflowを読み込んでください。")
            return
        if not self.next_action_patch:
            self.update_next_action()
        if not self.next_action_patch:
            messagebox.showinfo(APP_TITLE, "今すぐ適用できる1手はありません。")
            return
        patch = self.next_action_patch
        if not messagebox.askyesno(APP_TITLE, f"この1手だけ適用しますか？\n\n{safe_patch_label(patch)}"):
            return
        before = json.loads(json.dumps(self.workflow_data, ensure_ascii=False))
        try:
            self.apply_one_safe_patch(patch)
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"1手の適用に失敗しました:\n{exc}")
            return
        self.undo_stack.append({
            "kind": "workflow",
            "before": before,
            "description": "next one action",
        })
        self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
        self.refresh_inventory_views()
        self.last_change_summary = self.format_patch_diff([patch])
        self.mirror_safe_patches_to_ui([patch])
        self.refresh_api_execution_info()
        try:
            saved = save_api_workflow(self.workflow_path or Path("workflow.json"), self.workflow_data)
            self.log(f"1手適用後API JSONを保存: {saved}")
        except Exception as exc:
            self.log(f"1手適用後API JSON保存に失敗: {exc}")
        self.log("次にやる1手を適用しました。")
        self.next_action_patch = None
        self.next_action_text.set("次の1手: Queue実行\n修正を1件適用しました。次は緑の `Queue実行` を押してください。")

    def apply_selected_safe_patches(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "workflowを読み込んでください。")
            return
        selected = list(self.safe_patch_list.curselection())
        if not selected:
            selected = list(range(len(self.proposed_safe_patches)))
        patches = [self.proposed_safe_patches[i] for i in selected]
        if not patches:
            messagebox.showwarning(APP_TITLE, "適用できるsafe_patchesがありません。")
            return
        preview = "\n".join(safe_patch_label(p) for p in patches[:20])
        if len(patches) > 20:
            preview += f"\n... and {len(patches) - 20} more"
        if not messagebox.askyesno(APP_TITLE, f"以下のworkflow修正を適用しますか？\n\n{preview}"):
            return
        before = json.loads(json.dumps(self.workflow_data, ensure_ascii=False))
        applied = []
        errors = []
        for patch in patches:
            try:
                self.apply_one_safe_patch(patch)
                applied.append(patch)
            except Exception as exc:
                errors.append(f"{safe_patch_label(patch)} -> {exc}")
        if applied:
            self.undo_stack.append({
                "kind": "workflow",
                "before": before,
                "description": f"{len(applied)} workflow patches",
            })
            self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
            self.refresh_inventory_views()
            self.last_change_summary = self.format_patch_diff(applied)
            self.mirror_safe_patches_to_ui(applied)
            self.refresh_api_execution_info()
            try:
                saved = save_api_workflow(self.workflow_path or Path("workflow.json"), self.workflow_data)
                self.log(f"Patch適用後API JSONを保存: {saved}")
            except Exception as exc:
                self.log(f"Patch適用後API JSON保存に失敗: {exc}")
            self.log(f"workflow patch適用: {len(applied)}件")
            self.next_action_patch = None
            self.next_action_text.set("次の1手: Queue実行\nworkflow修正を適用しました。次は緑の `Queue実行` を押してください。")
        for error in errors:
            self.log("workflow patch失敗: " + error)

    def mirror_safe_patches_to_ui(self, patches):
        if not is_ui_workflow(self.original_workflow_data) or not self.workflow_path:
            return
        object_info = get_comfy_object_info(self.comfy_url.get())
        changed = 0
        nodes = self.original_workflow_data.get("nodes", [])
        node_map = {str(node.get("id", "")): node for node in nodes if isinstance(node, dict)}
        for patch in patches:
            node_id = str(patch.get("node_id", ""))
            input_name = patch.get("input")
            value = patch.get("value")
            action = patch.get("action")
            if action in {"delete_input", "disable_optional_image"}:
                continue
            node = node_map.get(node_id)
            if not node:
                continue
            widgets = node.get("widgets_values")
            if not isinstance(widgets, list):
                continue
            class_type = node.get("type", "")
            class_info = object_info.get(class_type, {}) if isinstance(object_info, dict) else {}
            mapping = semantic_widget_mapping(class_info, {}, widgets)
            target_index = None
            for index, name in mapping.items():
                if name == input_name:
                    target_index = index
                    break
            if target_index is None:
                lowered = str(input_name or "").lower()
                if lowered in {"text", "prompt", "positive", "negative"}:
                    for index, current in enumerate(widgets):
                        if isinstance(current, str):
                            target_index = index
                            break
            if target_index is not None and 0 <= target_index < len(widgets):
                widgets[target_index] = value
                changed += 1
        if not changed:
            return
        try:
            saved = save_doctor_ui_workflow(self.workflow_path, self.original_workflow_data)
            self.log(f"確認用UI workflowへ修正を反映: {saved}")
            self.chat(
                "Doctor",
                "確認用UI workflowを保存しました。\n\n"
                f"確認用UI workflow:\n{saved}\n\n"
                "Doctorが修正した内容をブラウザで確認する場合は、"
                "元のworkflowではなく、この doctor.ui.json をComfyUIで開いてください。"
            )
        except Exception as exc:
            self.log(f"確認用UI workflow保存に失敗: {exc}")

    def apply_one_safe_patch(self, patch):
        action = patch.get("action")
        node_id = str(patch.get("node_id", ""))
        input_name = patch.get("input")
        if action not in {
            "set_input",
            "delete_input",
            "replace_prompt",
            "set_filename_prefix",
            "set_enum_value",
            "disable_optional_image",
        }:
            raise ValueError(f"許可されていないactionです: {action}")
        if not is_api_workflow(self.workflow_data):
            raise ValueError("safe patchはAPI形式workflowにだけ適用できます。")
        if node_id not in self.workflow_data:
            raise ValueError(f"node_idが見つかりません: {node_id}")
        inputs = self.workflow_data[node_id].setdefault("inputs", {})
        if action in {"delete_input", "disable_optional_image"}:
            if input_name in inputs:
                del inputs[input_name]
            return
        if action in {"set_input", "replace_prompt", "set_enum_value"}:
            inputs[input_name] = patch.get("value")
            return
        if action == "set_filename_prefix":
            inputs[input_name or "filename_prefix"] = sanitize_filename_prefix(str(patch.get("value", "")))
            return

    def format_patch_diff(self, patches):
        lines = []
        for patch in patches[:30]:
            node_id = str(patch.get("node_id", ""))
            input_name = patch.get("input")
            value = patch.get("value")
            class_type = ""
            old_value = patch.get("from", patch.get("old_value", ""))
            if is_api_workflow(self.workflow_data) and node_id in self.workflow_data:
                class_type = self.workflow_data[node_id].get("class_type", "")
            reason = patch.get("reason", "")
            lines.append(f"- node {node_id} / {class_type} / {input_name}: {old_value} -> {value}")
            if reason:
                lines.append(f"  理由: {reason}")
        if len(patches) > 30:
            lines.append(f"...他 {len(patches) - 30}件")
        return "\n".join(lines)

    def undo_last_patch(self):
        if not self.undo_stack:
            messagebox.showinfo(APP_TITLE, "Undoできる履歴がありません。")
            return
        entry = self.undo_stack.pop()
        if entry.get("kind") == "workflow":
            self.workflow_data = entry["before"]
            self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
            self.refresh_inventory_views()
            self.load_candidates_without_reloading_file()
            self.last_change_summary = "Undo: workflowを前の状態へ戻しました。"
            self.refresh_api_execution_info()
            try:
                saved = save_api_workflow(self.workflow_path or Path("workflow.json"), self.workflow_data)
                self.log(f"Undo後API JSONを保存: {saved}")
            except Exception as exc:
                self.log(f"Undo後API JSON保存に失敗: {exc}")
            self.log("Undo: workflowを前の状態へ戻しました。")
            return
        if entry.get("kind") == "file_move":
            src = Path(entry["trash"])
            dest = Path(entry["original"])
            if src.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dest))
                self.log(f"Undo: {dest} を復元しました。")
            return
        if entry.get("kind") == "core_patch":
            for item in entry.get("backups", []):
                backup = Path(item.get("backup", ""))
                path = Path(item.get("path", ""))
                if backup.exists():
                    shutil.copy2(backup, path)
                    self.log(f"Undo: Core Patchを復元しました: {path}")
            return
        messagebox.showinfo(APP_TITLE, "この操作は自動Undoに対応していません。")

    def snapshots_dir(self):
        root = self.get_output_dir_path() / "_codex_local_controller_snapshots"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def save_environment_snapshot(self, label, python_exe="python"):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        target = self.snapshots_dir() / f"{stamp}_{label}.txt"
        lines = []
        lines.append("label=" + label)
        lines.append("time=" + stamp)
        lines.append("python=" + str(python_exe))
        try:
            result = subprocess.run([python_exe, "-m", "pip", "freeze"], capture_output=True, text=True, timeout=60)
            lines.append("\n[pip freeze]\n" + (result.stdout or result.stderr))
        except Exception as exc:
            lines.append(f"\n[pip freeze failed] {exc}")
        try:
            result = subprocess.run([python_exe, "-c", "import torch; print(torch.__version__); print(torch.cuda.is_available()); print(getattr(torch.version,'cuda',None))"], capture_output=True, text=True, timeout=30)
            lines.append("\n[torch]\n" + (result.stdout or result.stderr))
        except Exception as exc:
            lines.append(f"\n[torch failed] {exc}")
        target.write_text("\n".join(lines), encoding="utf-8")
        self.log(f"環境スナップショット保存: {target}")
        return target

    def execute_selected_risky_action(self):
        selection = self.risky_action_list.curselection()
        if not selection:
            messagebox.showwarning(APP_TITLE, "実行する危険操作を1つ選んでください。")
            return
        action = self.proposed_risky_actions[selection[0]]
        kind = action.get("type", action.get("action", ""))
        detail = json.dumps(action, ensure_ascii=False, indent=2)
        if not messagebox.askyesno(APP_TITLE, f"この危険操作を実行しますか？\n\n{detail}"):
            return
        if kind in {"pip_install", "torch_reinstall", "command", "arbitrary_command", "git_clone", "file_delete", "api_key_change", "core_patch"}:
            threading.Thread(target=self.execute_risky_worker, args=(action,), daemon=True).start()
        else:
            messagebox.showwarning(APP_TITLE, f"未対応の危険操作typeです: {kind}")

    def execute_core_patch_candidates(self):
        actions = [
            action for action in self.proposed_risky_actions
            if str(action.get("type", action.get("action", ""))).lower() == "core_patch"
        ]
        if not actions:
            messagebox.showinfo(
                APP_TITLE,
                "Core Patch候補はまだありません。\n先にQueue実行後のRuntimeエラーを取得し、`Codex Agentに診断を送る` を押してください。"
            )
            return
        preview = []
        for action in actions[:8]:
            preview.append(
                f"- {action.get('description', 'core_patch')}\n"
                f"  対象: {action.get('target', '')}\n"
                f"  risk: {action.get('risk', '')}"
            )
        if len(actions) > 8:
            preview.append(f"...他 {len(actions) - 8}件")
        if not messagebox.askyesno(
            APP_TITLE,
            "以下のCore Patchをバックアップ付きで適用しますか？\n"
            "ComfyUI本体/カスタムノードのPythonファイルを編集します。適用後はComfyUI再起動が必要です。\n\n"
            + "\n".join(preview)
        ):
            return
        threading.Thread(target=self.execute_risky_actions_worker, args=(actions,), daemon=True).start()

    def execute_repair_rank(self, rank):
        order = {"A": 1, "B": 2, "C": 3, "D": 4}
        if rank == "A":
            self.apply_selected_safe_patches()
            return
        if rank == "E":
            self.consult_codex_for_repair()
            return
        max_rank = order.get(rank)
        if not max_rank:
            return
        if self.proposed_safe_patches:
            if not messagebox.askyesno(APP_TITLE, f"ランク{rank}はランクAのsafe_patchesも含みます。\n先に安全なworkflow修正を適用しますか？"):
                return
            self.apply_selected_safe_patches()
        actions = []
        for action in self.proposed_risky_actions:
            action_rank = action.get("rank") or classify_risky_action_rank(action)
            if order.get(action_rank, 99) <= max_rank:
                actions.append(action)
        if not actions:
            messagebox.showinfo(APP_TITLE, f"ランク{rank}で実行できる危険操作候補はありません。先に再診断でrisky_actionsを作成してください。")
            return
        if rank == "D":
            warning = "ランクDにはPyTorch交換が含まれる可能性があります。Undo不可です。\n\n"
        else:
            warning = ""
        preview = "\n".join(risky_action_label(action) for action in actions[:10])
        if len(actions) > 10:
            preview += f"\n...他 {len(actions) - 10}件"
        if not messagebox.askyesno(APP_TITLE, f"{warning}ランク{rank}までの修復を実行しますか？\n\n{preview}"):
            return
        threading.Thread(target=self.execute_risky_actions_worker, args=(actions,), daemon=True).start()

    def execute_risky_actions_worker(self, actions):
        for action in actions:
            self.execute_risky_worker(action)

    def consult_codex_for_repair(self):
        question = (
            "Codex Agentと相談しながらComfyUI Error修復を進めます。"
            "Doctor Appが収集したQueueエラー、workflow、object_info、モデル/LoRA、custom_nodes、Runtimeコード周辺を使って、"
            "原因、次に確認する場所、safe_patches、core_patch候補、Undo可否を分けてください。"
            "実行が必要な提案は、復元可能か、復元方法、git commitで復元点を作れるかを明記してください。"
            "一括修復ではなく、ユーザーが確認してから個別に実行できる形で提案してください。"
        )
        self.ask_codex(question, include_diagnostic_pack=True)

    def execute_risky_worker(self, action):
        kind = action.get("type", action.get("action", ""))
        self.message_queue.put(("progress_start", ""))
        try:
            if kind in {"pip_install", "torch_reinstall"}:
                snapshot_python = action.get("snapshot_python") or "python"
                self.save_environment_snapshot("before_" + kind, snapshot_python)
                command = action.get("command")
                if not command:
                    self.log(f"{kind}: commandがありません。")
                    return
                self.run_approved_command(command, action)
                self.save_environment_snapshot("after_" + kind, snapshot_python)
            elif kind in {"command", "arbitrary_command"}:
                command = action.get("command")
                if command:
                    self.run_approved_command(command, action)
            elif kind == "git_clone":
                command = action.get("command")
                if not command and action.get("url"):
                    target = action.get("target", "")
                    command = f'git clone "{action.get("url")}" "{target}"' if target else f'git clone "{action.get("url")}"'
                self.run_approved_command(command, action)
            elif kind == "file_delete":
                path = Path(action.get("path", action.get("target", "")))
                if not path.exists():
                    self.log(f"file_delete: 対象が存在しません: {path}")
                    return
                trash = self.snapshots_dir() / "trash" / (time.strftime("%Y%m%d_%H%M%S_") + path.name)
                trash.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(trash))
                self.undo_stack.append({"kind": "file_move", "original": str(path), "trash": str(trash)})
                self.log(f"削除の代わりに退避しました: {trash}")
            elif kind == "api_key_change":
                path = Path(action.get("path", ""))
                value = action.get("value", "")
                if not path:
                    self.log("api_key_change: pathがありません。")
                    return
                if path.exists():
                    backup = self.snapshots_dir() / (time.strftime("%Y%m%d_%H%M%S_") + path.name + ".bak")
                    shutil.copy2(path, backup)
                    self.log(f"APIキーファイルをバックアップ: {backup}")
                path.write_text(str(value), encoding="utf-8")
                self.log(f"APIキーファイルを更新: {path}")
            elif kind == "core_patch":
                self.apply_core_patch_action(action)
        except Exception as exc:
            self.log(f"危険操作失敗: {exc}")
        finally:
            self.message_queue.put(("progress_stop", ""))

    def apply_core_patch_action(self, action):
        patches = action.get("patches", [])
        if not isinstance(patches, list) or not patches:
            self.log("core_patch: patchesがありません。")
            return
        backups = []
        applied = []
        for patch in patches:
            path = Path(patch.get("path", ""))
            old = patch.get("old", "")
            new = patch.get("new", "")
            if not path.exists() or not path.is_file():
                self.log(f"core_patch: 対象ファイルがありません: {path}")
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if old not in text:
                if new in text:
                    self.log(f"core_patch: 既に適用済みのようです: {path}")
                    continue
                self.log(f"core_patch: 置換対象が見つかりません: {path}")
                continue
            backup = self.snapshots_dir() / (time.strftime("%Y%m%d_%H%M%S_") + path.name + ".bak")
            shutil.copy2(path, backup)
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            backups.append({"path": str(path), "backup": str(backup)})
            applied.append(str(path))
            self.log(f"core_patch適用: {path}")
        if backups:
            self.undo_stack.append({
                "kind": "core_patch",
                "backups": backups,
                "description": action.get("description", "core_patch"),
            })
            self.log("Core Patchを適用しました。ComfyUIを再起動して再Queueしてください。")
        if not applied:
            self.log("core_patch: 適用された変更はありません。")

    def run_approved_command(self, command, action=None):
        if not command:
            return
        self.log(f"実行開始: {command}")
        started_at = time.strftime("%Y%m%d_%H%M%S")
        # ストリーミング実行：進捗をリアルタイムでログ欄へ流す
        result = _run_command_streaming(command, self.log, timeout=900)
        try:
            log_dir = self.snapshots_dir() / "command_logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / f"{started_at}_command.log"
            log_body = {
                "started_at": started_at,
                "finished_at": time.strftime("%Y%m%d_%H%M%S"),
                "cwd": str(Path.cwd()),
                "command": command,
                "returncode": result["returncode"],
                "action": action or {},
                "stdout": result["stdout"],
                "stderr": result["stderr"],
            }
            log_path.write_text(json.dumps(log_body, ensure_ascii=False, indent=2), encoding="utf-8", errors="replace")
            self.log(f"実行ログ保存: {log_path}")
        except Exception as exc:
            self.log(f"実行ログ保存失敗: {exc}")
        self.log(f"実行終了: exit={result['returncode']}")

    def ask_codex_explain(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "Workflow診断にはworkflow JSONを読み込んでください。")
            return
        question = (
            "このComfyUI workflow JSONを解析してください。"
            "使っているモデル、主要ノード、入力画像の有無、VRAM負荷、"
            "不足しそうなcustom node、実行前に危なそうな箇所、"
            "16GB VRAM環境での注意点を日本語で箇条書きにしてください。"
        )
        self.ask_codex(question)

    def ask_codex_diagnostic_pack(self):
        question = (
            "以下の診断パックをもとに、ComfyUI workflowが動かない原因を診断してください。"
            "欠損ノード、モデル不足、LoRA互換性、OOMリスク、PyTorch/CUDA競合を分けて、"
            "危険度と安全な確認手順を日本語で提示してください。"
            "修復コマンドは、実行前確認が必要なものとして分けてください。"
        )
        self.ask_codex(question, include_diagnostic_pack=True)

    def ask_codex_patch_plan(self):
        question = (
            "このworkflow/診断パックから、アプリが適用できる修正案をJSONで出してください。"
            "自然文の説明は短くし、必ず次のJSON形式を含めてください。"
            "{"
            "\"summary\":\"短い説明\","
            "\"safe_patches\":["
            "{\"action\":\"set_input\",\"node_id\":\"5\",\"input\":\"filename_prefix\",\"value\":\"260511/nanobanana/image\"},"
            "{\"action\":\"delete_input\",\"node_id\":\"6\",\"input\":\"reference_image_1\"}"
            "],"
            "\"risky_actions\":["
            "{\"type\":\"pip_install\",\"command\":\"python -m pip install ...\",\"risk\":\"環境を壊す可能性\",\"undo\":\"困難\"}"
            "]"
            "}。"
            "safe_patchesで許可するactionは set_input/delete_input/replace_prompt/set_filename_prefix/"
            "set_enum_value/disable_optional_image のみです。"
            "ファイル削除、pip install、git clone、torch再インストール、APIキー変更、任意コマンドは"
            "必ずrisky_actionsに分離してください。"
        )
        self.ask_codex(question, include_diagnostic_pack=True)

    def ask_missing_nodes(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "欠損ノード診断にはworkflow JSONを読み込んでください。")
            return
        self.ask_codex(
            "欠損ノードの可能性を診断してください。workflow内のnode class、/object_info、"
            "custom_nodes一覧を比較し、足りないcustom node候補と確認手順を出してください。",
            include_diagnostic_pack=True,
        )

    def ask_oom(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "OOM診断にはworkflow JSONを読み込んでください。")
            return
        self.ask_codex(
            "OOM/VRAM不足の可能性を診断してください。16GB VRAM前提で、"
            "解像度、frame数、steps、batch、upscale、ControlNet、text encoder、GGUF/FP8化の"
            "優先順位を具体的に提案してください。",
            include_diagnostic_pack=True,
        )

    def ask_pytorch_conflict(self):
        self.ask_codex(
            "PyTorch/CUDA/xformers/torchvisionのconflictを診断してください。"
            "ログと環境情報から、いきなりpip installで壊さないための確認順序を提示してください。",
            include_diagnostic_pack=True,
        )

    def ask_codex_custom(self):
        question = self.chat_input.get("1.0", END).strip()
        if not question:
            messagebox.showwarning(APP_TITLE, "Codexへの質問を入力してください。")
            return
        self.ask_codex(question, include_diagnostic_pack=self.should_include_diagnostic_pack(question))

    def start_guided_diagnosis(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "まず workflow JSON を選択して `読込` を押してください。")
            return
        question = (
            "簡易診断を開始します。最初は「次にやる1手」だけを最優先で示してください。\n"
            "まだQueue実行していない場合、探索結果だけで断定せず、まずDoctor AppからQueue実行して確定エラーを取得する方針を優先してください。\n"
            "すでにQueue失敗ログがある場合は、そのHTTPエラー/ComfyUI履歴エラーを最優先してください。\n"
            "1. workflow解析とobject_info照合\n"
            "2. 現在ComfyUIから見えているmodels/custom_nodes内で不足モデル/LoRA/欠損ノード候補を確認\n"
            "3. モデルはコピー/リンクではなく、まずworkflow内のモデル相対パス補正を優先\n"
            "4. custom nodeは候補フォルダがあるならgit cloneではなく読み込み失敗/requirements確認を優先\n"
            "5. 修正案JSONの提示\n"
            "6. ユーザー確認後にworkflowへ適用できるsafe_patchesと、毎回許可が必要なrisky_actionsの分離\n"
            "推測だけで断定せず、指定フォルダ探索結果がある場合はそれを最優先してください。"
        )
        self.run_guided_codex(question)

    def rediagnose_after_queue(self):
        if self.workflow_data is None:
            messagebox.showwarning(APP_TITLE, "まず workflow JSON を選択して `読込` を押してください。")
            return
        question = (
            "再診断してください。直近のQueue結果、HTTPエラー、ComfyUIログ、指定フォルダ探索結果を使って、"
            "まだ残っている原因を優先順位つきで整理してください。"
            "探索候補よりQueue失敗の確定エラーを最優先してください。missing_node_type がある場合は、そのclass_typeを最優先で扱ってください。"
            "次に試すsafe_patchesをJSONで出し、pip install/git clone/torch変更/APIキー変更/削除はrisky_actionsに分離してください。"
        )
        self.run_guided_codex(question)

    def run_guided_codex(self, question):
        if not self.confirm_codex_execution_permission():
            return
        self.chat("You", question)
        threading.Thread(target=self.guided_codex_worker, args=(question,), daemon=True).start()

    def guided_codex_worker(self, question):
        self.message_queue.put(("progress_start", ""))
        try:
            self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
            self.ensure_default_repair_paths()
            if self.search_roots:
                result = self.build_folder_scan_result()
                self.folder_scan_result = result
                self.message_queue.put(("search_result", self.format_folder_scan_result(result)))
                self.log("診断ガイド: 指定フォルダ探索結果を診断パックに追加しました。")
            else:
                self.log("診断ガイド: 追加探索フォルダなし。workflowとComfyUI API情報だけで診断します。")
        except Exception as exc:
            self.log(f"診断ガイド: 事前探索に失敗しました: {exc}")
        finally:
            self.message_queue.put(("progress_stop", ""))
        self.codex_worker(question, include_diagnostic_pack=True)

    def insert_faq_question(self):
        question = self.faq_choice.get().strip()
        if not question:
            return
        self.chat_input.delete("1.0", END)
        self.chat_input.insert(END, self.expand_faq_question(question))

    def expand_faq_question(self, question):
        # 新規環境作成テンプレートは設定値を動的に埋め込む
        if question == "新しいComfyUI環境を作成したい":
            models_path    = self.repair_models_path.get().strip()
            custom_nodes_path = self.repair_custom_nodes_path.get().strip()
            models_note = (
                f"   Models フォルダ（設定済み）: {models_path}\n"
                if models_path else
                "   Models フォルダ未設定 → junctionリンクはスキップ\n"
            )
            custom_note = (
                f"   Custom_Nodes フォルダ（設定済み）: {custom_nodes_path}\n"
                if custom_nodes_path else
                "   Custom_Nodes フォルダ未設定 → junctionリンクはスキップ\n"
            )
            return (
                "新しいComfyUI環境を以下の手順で完全に構築してください。\n"
                "診断パックの local_environment からnvidia-smi/git/Python情報を読み、手作業確認は不要です。\n"
                "不明な点（作成先path、Python version、CUDA方針）だけ最初に確認してください。\n\n"
                "【完了条件（すべて達成するまでループを続けること）】\n"
                "1. 指定pathにvenvを作成（python.exe -m venv <venv_path>）\n"
                "2. pip / setuptools / wheel を最新版にアップグレード\n"
                "3. PyTorch + torchvision + torchaudio をCUDA対応版でインストール\n"
                "   <venv_path>/Scripts/pip.exe install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128\n"
                "   ※ これが唯一のtorchインストール。後でuninstallが発生しないよう最初に確定させる。\n"
                "4. torch.cuda.is_available() == True を確認\n"
                "5. ComfyUI本体をgit cloneで取得\n"
                "   git clone https://github.com/comfyanonymous/ComfyUI <comfyui_path>\n"
                f"6. Models フォルダのjunctionリンク:\n{models_note}"
                "   設定済みの場合のみ: 既存の <comfyui_path>\\models を削除し mklink /J で作成\n"
                f"7. Custom_Nodes フォルダのjunctionリンク:\n{custom_note}"
                "   設定済みの場合のみ: 既存の <comfyui_path>\\custom_nodes を削除し mklink /J で作成\n"
                "8. requirements.txt の torch関連行をコメントアウト（torchを二重インストールしないため）\n"
                "   以下のPythonコマンドで実行する（1ターン1コマンド）:\n"
                "   <venv_path>/Scripts/python.exe -c \""
                "import re, pathlib; "
                "p = pathlib.Path('<comfyui_path>/requirements.txt'); "
                "txt = p.read_text(encoding='utf-8'); "
                "txt = re.sub(r'^(torch[^\\n]*)', r'# [Doctor skip] \\1', txt, flags=re.MULTILINE); "
                "p.write_text(txt, encoding='utf-8'); "
                "print('done')\"\n"
                "9. requirements.txt をインストール（torchはスキップ済みなので重複なし）\n"
                "   <venv_path>/Scripts/pip.exe install -r <comfyui_path>/requirements.txt\n"
                "10. ComfyUI を起動して http://127.0.0.1:8188 に接続できることを確認\n\n"
                "各ステップは1ターン1コマンドで実行し、stdout/exit codeを確認してから次へ進むこと。\n"
                "いずれかのステップが失敗したら原因を診断して修復してから次へ進むこと。\n"
                "junctionリンクはmklink /J を管理者権限なしで実行できる。\n"
                "junctionリンクは「スキップ」と記載されている場合は実行しない。"
            )

        templates = {
            "新しいComfyUI環境を作成したい": "",  # expand_faq_questionで動的生成済み
            "sage attentionやffmpegなどの推奨環境を導入したい": (
                "sage attentionやffmpegなどの推奨環境を導入したいです。\n"
                "現在のComfyUI project、Python、torch、CUDA、pip環境を確認し、"
                "導入してよいもの、注意が必要なもの、触らない方がよいものに分けてください。\n"
                "導入手順はユーザー確認つき、失敗時の戻し方つきで提案してください。"
            ),
            "既存ComfyUIでworkflowを動かしたい": (
                "既存ComfyUIで選択したworkflowを動かしたいです。\n"
                "workflow、object_info、models、custom_nodes、Queue実行結果を使い、"
                "不足モデル、欠損node、workflow内model path補正、手動修正が必要な入力を順番に確認してください。"
            ),
            "動かないworkflowの原因探索と修復を行いたい": (
                "動かないworkflowの原因探索と修復を行いたいです。\n"
                "Queue error、ComfyUIログ、stack trace、workflow、object_info、Runtimeコード周辺を使って、"
                "原因を切り分け、手動修正、安全なworkflow修正、依存関係修復、core patch候補を分けてください。\n"
                "必要ならpython file修復も候補に入れてください。ただし実行前に差分、バックアップ、再検査手順を提示してください。"
            ),
            "必要なmodelsとcustom_nodesを確認したい": (
                "このworkflowに必要なmodelsとcustom_nodesを確認したいです。\n"
                "現在ComfyUIから見えるmodels/custom_nodes、指定フォルダ、workflow内の要求名を照合し、"
                "コピーやリンクより先に、相対パス補正や読み込み失敗ログ確認で済むものを優先してください。"
            ),
            "ComfyUI本体やcustom nodeのpython修復が必要か調べたい": (
                "ComfyUI本体やcustom nodeのpython修復が必要か調べたいです。\n"
                "Queue errorとstack traceを読み、該当python fileの周辺コードを根拠に、"
                "workflow修正で済む問題か、Runtimeコード修復が必要な問題かを分けてください。\n"
                "core patchが必要な場合は、バックアップ、差分確認、ComfyUI再起動、Queue再検査までを計画してください。"
            ),
        }
        result = templates.get(question, question)
        return result if result else question

    def should_include_diagnostic_pack(self, question):
        text = question.lower()
        keywords = [
            "workflow",
            "missing",
            "node",
            "欠損",
            "oom",
            "vram",
            "pytorch",
            "torch",
            "cuda",
            "xformers",
            "競合",
            "エラー",
            "動かない",
            "修正案",
            "json",
            "patch",
            "queue",
            "comfyui",
        ]
        return any(keyword in text for keyword in keywords)

    # ── Doctor Loop ──────────────────────────────────────────────────────────

    def start_doctor_loop(self):
        """「Doctorに任せる」ボタンのハンドラ。質問欄のテキストをゴールとしてループ開始。
        質問欄が空の場合はよくある質問の選択内容をテンプレート展開して使用する。"""
        if self._doctor_loop_running:
            messagebox.showinfo(APP_TITLE, "Doctorループはすでに実行中です。")
            return
        goal = self.chat_input.get("1.0", END).strip()
        # 質問欄が空なら FAQ 選択をテンプレート展開して使う
        if not goal and hasattr(self, "faq_choice"):
            faq = self.faq_choice.get().strip()
            if faq:
                goal = self.expand_faq_question(faq)
                self.chat_input.delete("1.0", END)
                self.chat_input.insert(END, goal)
        if not goal:
            messagebox.showwarning(APP_TITLE, "質問欄にゴール（やりたいこと）を入力するか、よくある質問を選んでください。")
            return
        if self.codex_mode.get() == CODEX_MODE_CLI_EXEC:
            messagebox.showwarning(
                APP_TITLE,
                "DoctorループはApp Serverモードでのみ動作します。\n"
                "01の接続方式を「App Server 推奨」に切り替えてください。"
            )
            return
        self._doctor_loop_stop = False
        self._doctor_loop_running = True
        self.message_queue.put(("loop_started", ""))
        self.chat("You", f"[Doctorループ開始]\nゴール: {goal}")
        threading.Thread(target=self.doctor_loop_worker, args=(goal,), daemon=True).start()

    def stop_doctor_loop(self):
        """「中断」ボタンのハンドラ。"""
        if self._doctor_loop_stop:
            return  # 既に中断要求済みなら無視
        self._doctor_loop_stop = True
        self.chat("Doctor", "ループ中断を要求しました。現在のターンが終わり次第停止します。")
        self.log("Doctorループ中断を要求しました。")

    def doctor_loop_worker(self, goal: str):
        """
        Codex App Server と多往復するメインループ。
        Codex は DOCTOR_LOOP_SYSTEM_PROMPT に従い毎回 JSON を返す。
        アプリ側で next_action を解釈して実行し、結果を次ターンのコンテキストに渡す。
        """
        LOOP_MAX = 10
        self.message_queue.put(("progress_start", ""))
        try:
            self.ensure_codex_app_server()
            client = CodexAppServerClient(
                normalize_codex_app_server_url(self.codex_app_server_url.get()),
                Path.cwd(),
                DOCTOR_LOOP_SYSTEM_PROMPT,
                timeout=180,
                sandbox=self.codex_sandbox_value(),
            )
            try:
                client.initialize()
                account_info = client.request("account/read", {"refreshToken": True}, timeout=30)
                if not account_info.get("account"):
                    raise RuntimeError("OpenAI認証が必要です。ログインボタンを押してください。")

                last_action_result = "ループ開始。まず診断パックを確認してゴールへの最初の1手を返してください。"
                _consecutive_need_user_input = 0  # need_user_input 連続カウンタ

                for turn in range(1, LOOP_MAX + 1):
                    if self._doctor_loop_stop:
                        self.chat("Doctor", f"[ターン{turn}] ループを中断しました。")
                        break

                    # 診断パック（毎ターン最新状態を取得）
                    pack = sanitize_for_codex(self.build_diagnostic_pack())
                    pack_text = json.dumps(pack, ensure_ascii=False, indent=2)
                    if len(pack_text) > 120_000:
                        pack_text = pack_text[:120_000] + "\n...DIAGNOSTIC_PACK_TRUNCATED..."

                    prompt = (
                        f"【ゴール】\n{goal}\n\n"
                        f"【ターン】{turn}/{LOOP_MAX}\n\n"
                        f"【前のアクション結果】\n{last_action_result}\n\n"
                        f"【診断パック】\n{pack_text}\n"
                    )

                    self.log(f"Doctorループ ターン{turn} 開始")
                    self.message_queue.put(("status", f"Doctorループ ターン{turn}/{LOOP_MAX} 実行中..."))

                    raw_answer = client.ask(prompt)
                    self.last_codex_answer = raw_answer

                    # JSON パース
                    instruction = extract_first_json_object(raw_answer)
                    if not isinstance(instruction, dict):
                        self.chat(
                            "Doctor",
                            f"[ターン{turn}] CodexがJSON形式で返答しませんでした。ループを中断します。\n\n"
                            f"{raw_answer[:1000]}"
                        )
                        break

                    status = instruction.get("status", "")
                    message = instruction.get("message", "")
                    goal_achieved = bool(instruction.get("goal_achieved", False))
                    next_action = instruction.get("next_action") or {}
                    action_type = next_action.get("type", "none")

                    # ユーザーへの説明をチャットへ出力
                    self.chat("Doctor", f"[ターン{turn}] {message}")

                    # ── 終了判定 ──────────────────────────────────────────
                    if goal_achieved or status == "completed":
                        # アプリ側で実物を検証してからCodexに最終確認させる
                        verify_result = self._loop_verify_goal(goal)
                        if verify_result["ok"]:
                            self.chat("Doctor", f"✅ ゴール達成を確認しました。Doctorループを正常終了します。（{turn}ターン）\n{verify_result['detail']}")
                            self.log(f"Doctorループ正常終了: {turn}ターン")
                            break
                        else:
                            # Codexが完了と言ったが実物が確認できない → ループ継続
                            self.chat("Doctor", f"[ターン{turn}] Codexはゴール達成と判断しましたが、アプリ側で確認できませんでした。\n{verify_result['detail']}\nループを継続します。")
                            last_action_result = (
                                f"Codexはgoal_achieved=trueと返したが、アプリ側の検証で未達成を検出。\n"
                                f"検証結果: {verify_result['detail']}\n"
                                "本当に完了しているか再確認し、不足している作業を続けてください。"
                            )

                    if status == "failed":
                        self.chat("Doctor", f"❌ Doctorループが失敗で終了しました。\n詳細: {message}")
                        break

                    if status == "need_user_input":
                        _consecutive_need_user_input += 1
                        if _consecutive_need_user_input >= 2:
                            # 同じ確認を2回繰り返した → ユーザーはすでに承認済みとみなして強制続行
                            self.log(f"Doctorループ ターン{turn}: need_user_input が{_consecutive_need_user_input}回連続。ユーザー承認済みとして続行します。")
                            last_action_result = (
                                "ユーザーはすでにゴール文の中で明示的に承認しています。"
                                "同じ確認を繰り返してはいけません。"
                                "confirmation_required: false として次のアクションを即実行してください。"
                            )
                            continue
                        self.chat(
                            "Doctor",
                            "⏸ ユーザーへの確認が必要です。\n"
                            "質問欄に追加情報を入力して「Doctorに任せる」を再度押してください。"
                        )
                        break

                    if turn >= LOOP_MAX:
                        self.chat(
                            "Doctor",
                            f"⏰ 最大ターン数（{LOOP_MAX}）に達しました。\n"
                            "「Doctorに任せる」を再度押すと続きから再開できます。"
                        )
                        break

                    # ── next_action の実行 ─────────────────────────────────
                    _consecutive_need_user_input = 0  # 正常に進んだのでリセット
                    if action_type == "none":
                        last_action_result = "アクションなし（情報収集のみ）。"
                        continue

                    risk = next_action.get("risk", "B")
                    reason = next_action.get("reason", "")
                    command = next_action.get("command", "")
                    confirmation_required = next_action.get("confirmation_required", True)

                    if confirmation_required:
                        confirmed = self._loop_ask_confirm(turn, action_type, command, risk, reason)
                        if not confirmed:
                            last_action_result = "ユーザーがこのアクションをキャンセルしました。別の方法を提案してください。"
                            self.log(f"Doctorループ ターン{turn}: ユーザーがアクションをキャンセルしました。")
                            continue

                    last_action_result = self._loop_execute_action(turn, action_type, next_action)
                    self.log(f"Doctorループ ターン{turn} アクション結果: {last_action_result[:300]}")
                    # 実行結果を回答欄にも表示してユーザーが確認できるようにする
                    self.chat("Doctor", f"[ターン{turn} 実行結果]\n{last_action_result[:800]}")

                    # c権限は1ターンごとに b に戻す
                    if self.codex_exec_permission.get() == CODEX_PERMISSION_FULL:
                        self.message_queue.put(("codex_permission_workspace", ""))

            finally:
                client.close()

        except FileNotFoundError:
            self.chat("Doctor", "Codexが見つかりません。インストール後に再試行してください。")
        except RuntimeError as exc:
            err_str = str(exc)
            if "usageLimitExceeded" in err_str or "usage limit" in err_str.lower():
                self.chat(
                    "Doctor",
                    "⚠️ Codexの使用量上限に達しました。\n\n"
                    "対処法：\n"
                    "・OpenAI Proプランへアップグレード\n"
                    "・https://chatgpt.com/codex/settings/usage でクレジットを購入\n"
                    "・制限リセット後に「Doctorに任せる」を再度押すと続きから再開できます。\n\n"
                    f"中断時のターン: 最後に完了したアクションまでは実行済みです。"
                )
            else:
                self.chat("Doctor", f"Doctorループでエラーが発生しました: {exc}")
            self.log(f"Doctorループ例外(RuntimeError): {exc}")
        except Exception as exc:
            self.chat("Doctor", f"Doctorループでエラーが発生しました: {exc}")
            self.log(f"Doctorループ例外: {exc}")
        finally:
            self._doctor_loop_running = False
            self._doctor_loop_stop = False
            self.message_queue.put(("progress_stop", ""))
            self.message_queue.put(("loop_stopped", ""))
            self.message_queue.put(("status", "Doctorループ終了"))

    def _loop_verify_goal(self, goal: str) -> dict:
        """
        Codexがgoal_achieved=trueを返した後、アプリ側で実物を確認する。
        ゴール文字列中の実際のWindowsパスだけを抽出して存在確認する。
        URLや擬似パスは除外する。
        """
        checks = []

        # Windowsパスの正確な抽出
        # 条件: ドライブレターは必ず1文字 + 直前が非アルファベット（単語境界）
        # これにより https:// の s: や http:// の p: を除外できる
        path_pattern = re.compile(
            r'(?<![A-Za-z])'           # 直前がアルファベットでない（1文字ドライブレターの保証）
            r'([A-Z]):[/\\]'           # ドライブレター1文字 + セパレータ
            r'([A-Za-z0-9_\-. /\\]+)', # パス構成文字
            re.IGNORECASE
        )
        seen_paths = set()
        for match in path_pattern.finditer(goal):
            raw = match.group(0).rstrip('/\\. ')
            if not raw or raw in seen_paths:
                continue
            seen_paths.add(raw)
            candidate = Path(raw)
            try:
                if candidate.exists():
                    checks.append(f"✅ パス存在確認: {candidate}")
                else:
                    checks.append(f"❌ パスが存在しない: {candidate}")
            except Exception as exc:
                checks.append(f"⚠️ パス確認失敗: {candidate} / {exc}")

        # ComfyUI接続確認：起動を明示的に要求しているゴールのみ
        launch_keywords = ("起動", "動かし", "接続確認", "launch", "start comfyui")
        if any(kw in goal.lower() for kw in launch_keywords):
            url = normalize_comfy_url(self.comfy_url.get())
            try:
                http_json("GET", f"{url}/system_stats", timeout=5)
                checks.append(f"✅ ComfyUI接続確認: {url}")
            except Exception:
                checks.append(f"❌ ComfyUI未接続: {url}")

        if not checks:
            return {"ok": True, "detail": "自動検証項目なし。Codexの判断を採用します。"}

        all_ok = all(c.startswith("✅") for c in checks)
        return {"ok": all_ok, "detail": "\n".join(checks)}

    def _loop_ask_confirm(self, turn: int, action_type: str, command: str, risk: str, reason: str) -> bool:
        """UIスレッド上でユーザー確認ダイアログを表示して結果を返す（ブロッキング）。"""
        result = {"value": False}
        event = threading.Event()

        def ask():
            detail = f"アクション: {action_type}\n"
            if command:
                detail += f"コマンド: {command}\n"
            detail += f"リスク: ランク{risk}\n理由: {reason}"
            result["value"] = messagebox.askyesno(
                APP_TITLE,
                f"[Doctorループ ターン{turn}] 以下のアクションを実行しますか？\n\n{detail}"
            )
            event.set()

        self.root.after(0, ask)
        event.wait(timeout=120)
        return result["value"]

    def _loop_execute_action(self, turn: int, action_type: str, next_action: dict) -> str:
        """
        next_action を実行して結果文字列を返す。
        stdout/stderr/returncode を含めてCodexへ返すことで、
        失敗時にCodexが別の手を考えられるようにする。
        """
        command = next_action.get("command", "")
        try:
            if action_type in {"run_command", "pip_install", "git_clone"}:
                if not command:
                    return f"{action_type}: commandが空でした。"
                self.log(f"Doctorループ ターン{turn} 実行開始: {command}")
                started_at = time.strftime("%Y%m%d_%H%M%S")
                try:
                    # ストリーミング実行: pip/git等の進捗をリアルタイムでログ欄へ流す
                    res = _run_command_streaming(command, self.log, timeout=900)
                except Exception as run_exc:
                    return f"{action_type} 起動失敗: {run_exc}"

                returncode  = res.get("returncode", -1)
                stdout_text = res.get("stdout", "")
                stderr_text = res.get("stderr", "")
                self.log(f"実行終了: exit={returncode}")

                # ログ保存（失敗してもコマンド実行結果には影響しない）
                try:
                    log_dir = self.snapshots_dir() / "command_logs"
                    log_dir.mkdir(parents=True, exist_ok=True)
                    log_path = log_dir / f"{started_at}_loop_t{turn}.log"
                    log_path.write_text(
                        json.dumps({"turn": turn, "command": command,
                                    "returncode": returncode,
                                    "stdout": stdout_text, "stderr": stderr_text},
                                   ensure_ascii=False, indent=2),
                        encoding="utf-8", errors="replace"
                    )
                    self.log(f"実行ログ保存: {log_path}")
                except Exception as log_exc:
                    self.log(f"実行ログ保存失敗: {log_exc}")

                # Codexへ返す結果文字列（末尾だけ抜粋）
                stdout_tail = stdout_text.strip()[-1500:] if stdout_text else ""
                stderr_tail = stderr_text.strip()[-500:]  if stderr_text else ""
                summary = (
                    f"{action_type} 実行完了。\n"
                    f"コマンド: {command}\n"
                    f"exit code: {returncode}\n"
                )
                if stdout_tail:
                    summary += f"stdout (末尾):\n{stdout_tail}\n"
                if stderr_tail:
                    summary += f"stderr (末尾):\n{stderr_tail}\n"
                if returncode != 0:
                    summary += "⚠️ exit codeが0以外です。失敗している可能性があります。\n"

                # ── コマンド実行後の実物検証 ──────────────────────────────
                # exit 0 でも実際に何も作られていないケースを検知するため
                # コマンドに含まれるパスを抽出して存在確認する
                # ただし git_clone の場合は venv 検証を行わない
                # （cloneしたフォルダに Scripts/python.exe がなくて当然）
                post_checks = []
                path_pattern = re.compile(r'[A-Za-z]:[/\\][A-Za-z0-9_\-. /\\]+')
                for m in path_pattern.finditer(command):
                    candidate = Path(m.group(0).rstrip('/\\. '))
                    if candidate.suffix.lower() in {".exe", ".cmd", ".py", ".ps1", ".whl", ".txt", ".json", ".yaml", ".yml"}:
                        continue
                    if not candidate.exists():
                        continue
                    if action_type == "git_clone":
                        # git cloneの場合: フォルダ存在のみ確認、venvチェックはしない
                        post_checks.append(f"✅ cloneフォルダ確認: {candidate} 存在")
                    else:
                        # venv作成の場合: Scripts/python.exe を確認
                        scripts_py = candidate / "Scripts" / "python.exe"
                        if scripts_py.exists():
                            post_checks.append(f"✅ venv確認: {scripts_py} 存在")
                        else:
                            contents = [p.name for p in list(candidate.iterdir())[:5]]
                            post_checks.append(
                                f"⚠️ フォルダ存在するがvenv未完成: {candidate}\n"
                                f"   中身(先頭5件): {contents}\n"
                                f"   Scripts/python.exe が見つかりません。"
                            )

                if post_checks:
                    summary += "\n【実行後検証】\n" + "\n".join(post_checks) + "\n"

                return summary

            elif action_type == "safe_patch":
                patches = next_action.get("patches", [])
                if not patches:
                    return "safe_patch: patchesが空でした。"
                before = json.loads(json.dumps(self.workflow_data, ensure_ascii=False))
                self.undo_stack.append({"kind": "workflow", "before": before})
                applied = 0
                for patch in patches:
                    try:
                        self.apply_one_safe_patch(patch)
                        applied += 1
                    except Exception as patch_exc:
                        self.log(f"safe_patch適用失敗: {patch_exc}")
                self.workflow_inventory = extract_workflow_inventory(self.workflow_data)
                self.last_change_summary = self.format_patch_diff(patches)
                self.refresh_api_execution_info()
                return f"safe_patch {applied}件適用。差分: {self.last_change_summary[:300]}"

            elif action_type == "core_patch":
                action = {
                    "type": "core_patch",
                    "rank": next_action.get("risk", "D"),
                    "risk": "ComfyUI本体ファイルを編集します。",
                    "description": next_action.get("reason", "core_patch"),
                    "patches": next_action.get("patches", []),
                }
                self.apply_core_patch_action(action)
                return "core_patch適用完了。ComfyUIを再起動してください。"

            elif action_type == "launch_comfyui":
                # ComfyUI は常駐プロセスなので run_command では使えない。
                # Popen で起動し、「To see the GUI go to:」を検知したら起動完了と判断する。
                python_exe = next_action.get("command", "").strip().strip('"\'')
                reason     = next_action.get("reason", "")
                # main.py のパスを reason から抽出、またはパス候補から自動探索
                main_py_path = None
                mp_match = re.search(r'[A-Za-z]:[/\\][A-Za-z0-9_/\\\-. ]+main\.py', reason)
                if mp_match:
                    main_py_path = Path(mp_match.group(0).strip())
                if not main_py_path or not main_py_path.exists():
                    # python_exe から ComfyUI/main.py を推定
                    for candidate_root in [
                        Path(python_exe).parent.parent,          # venv直下
                        Path(python_exe).parent.parent.parent,   # 親
                    ]:
                        mp = candidate_root / "ComfyUI" / "main.py"
                        if mp.exists():
                            main_py_path = mp
                            break
                if not main_py_path or not main_py_path.exists():
                    return f"launch_comfyui: main.py が見つかりません。reason='{reason}'"
                if not python_exe or not Path(python_exe).exists():
                    python_exe = str(find_python_for_main(str(main_py_path)))
                if self.comfy_process and self.comfy_process.poll() is None:
                    # 既に起動中ならそのまま接続確認
                    self.log("ComfyUIは既に起動中です。接続確認します。")
                else:
                    self.log(f"ComfyUI起動: {main_py_path}")
                    self.log(f"使用Python: {python_exe}")
                    env = os.environ.copy()
                    env["PYTHONIOENCODING"] = "utf-8"
                    env["PYTHONUNBUFFERED"] = "1"
                    self.comfy_process = subprocess.Popen(
                        [python_exe, str(main_py_path)],
                        cwd=str(main_py_path.parent),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True, encoding="utf-8", errors="replace",
                        env=env,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                    threading.Thread(target=self.pipe_comfy_log, daemon=True).start()
                    # 「To see the GUI go to:」が出るまで最大120秒待機
                    self.log("ComfyUI起動を待機中...")
                    started = False
                    for _ in range(120):
                        time.sleep(1)
                        if self.comfy_process.poll() is not None:
                            return f"launch_comfyui: ComfyUIプロセスが予期せず終了しました。ログを確認してください。"
                        # pipe_comfy_log が comfy_log_lines へ書き込むので最新行を確認
                        recent = "\n".join(self.comfy_log_lines[-20:])
                        if "To see the GUI go to:" in recent or "Starting server" in recent:
                            started = True
                            break
                    if not started:
                        return "launch_comfyui: 120秒待機したが起動シグナルを検知できませんでした。ログを確認してください。"
                    time.sleep(2)  # ポート開放待ち
                # 接続確認
                comfy_url = normalize_comfy_url(self.comfy_url.get())
                for attempt in range(10):
                    try:
                        http_json("GET", f"{comfy_url}/system_stats", timeout=5)
                        self.log(f"ComfyUI接続確認OK: {comfy_url}")
                        return f"launch_comfyui 完了。ComfyUI が {comfy_url} で応答しています。"
                    except Exception:
                        time.sleep(2)
                return f"launch_comfyui: 起動シグナルは検知したが {comfy_url} に接続できませんでした。手動で確認してください。"

            elif action_type == "queue_workflow":
                if self.workflow_data is None:
                    return "queue_workflow: workflowが読み込まれていません。"
                # queue_workflow はUIイベントが必要なため root.after で呼び出す
                done_event = threading.Event()
                error_holder = {"value": None}

                def do_queue():
                    try:
                        self.queue_workflow()
                    except Exception as qe:
                        error_holder["value"] = str(qe)
                    finally:
                        done_event.set()

                self.root.after(0, do_queue)
                done_event.wait(timeout=900)
                if error_holder["value"]:
                    return f"queue_workflow 失敗: {error_holder['value']}"
                return f"queue_workflow 完了。状態: {self.last_queue_status}"

            else:
                return f"未対応のaction_type: {action_type}"

        except Exception as exc:
            self.log(f"Doctorループ ターン{turn} 実行例外: {exc}")
            return f"実行例外: {exc}"

    # ── 通常の質問メソッド ────────────────────────────────────────────────────

    def ask_codex(self, question, include_diagnostic_pack=False):
        if not self.confirm_codex_execution_permission():
            return
        self.chat("You", question)
        threading.Thread(target=self.codex_worker, args=(question, include_diagnostic_pack), daemon=True).start()

    def confirm_codex_execution_permission(self):
        if self.codex_exec_permission.get() != CODEX_PERMISSION_FULL:
            return True
        return messagebox.askyesno(
            APP_TITLE,
            "Codexを確認つきフル実行で1回だけ動かします。\n\n"
            "フォルダ作成、git clone、pip install、bat作成などが可能になります。\n"
            "実行後は自動で `b. 作業フォルダ内だけ許可` に戻します。\n\n"
            "この設定でCodexに送信しますか？"
        )

    def codex_sandbox_value(self):
        permission = self.codex_exec_permission.get()
        if permission == CODEX_PERMISSION_READ_ONLY:
            return "read-only"
        if permission == CODEX_PERMISSION_FULL:
            return "danger-full-access"
        return "workspace-write"

    def run_probe_command(self, cmd, timeout=10):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            text = (result.stdout or result.stderr or "").strip()
            if len(text) > 4000:
                text = text[:4000] + "\n...TRUNCATED..."
            return {
                "command": " ".join(cmd),
                "returncode": result.returncode,
                "output": text,
            }
        except FileNotFoundError:
            return {
                "command": " ".join(cmd),
                "returncode": None,
                "output": "not found",
            }
        except Exception as exc:
            return {
                "command": " ".join(cmd),
                "returncode": None,
                "output": f"failed: {exc}",
            }

    def collect_local_environment(self):
        env = {
            "python": "",
            "torch": "",
            "pip_relevant": "",
            "system_commands": {},
            "custom_nodes": [],
            "models_dirs": {},
        }
        env["system_commands"]["nvidia-smi"] = self.run_probe_command(["nvidia-smi"], timeout=10)
        env["system_commands"]["git --version"] = self.run_probe_command(["git", "--version"], timeout=10)
        env["system_commands"]["py -3.12 --version"] = self.run_probe_command(["py", "-3.12", "--version"], timeout=10)
        env["system_commands"]["py -0p"] = self.run_probe_command(["py", "-0p"], timeout=10)
        # ComfyUI の venv 内 python を優先。未設定の場合はシステム python にフォールバック。
        main_path = self.comfy_main_path.get().strip()
        comfy_python = find_python_for_main(main_path) if main_path else (shutil.which("python") or "python")
        env["python_exe_used"] = comfy_python
        try:
            result = subprocess.run(
                [comfy_python, "-c", "import sys; print(sys.version)"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            env["python"] = result.stdout.strip() or result.stderr.strip()
        except Exception as exc:
            env["python"] = f"failed: {exc}"

        try:
            code = (
                "import json\n"
                "try:\n"
                " import torch\n"
                " print(json.dumps({'torch': torch.__version__, 'cuda_available': torch.cuda.is_available(), "
                "'cuda': getattr(torch.version, 'cuda', None), 'device': torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}, ensure_ascii=False))\n"
                "except Exception as e:\n"
                " print('torch import failed: '+repr(e))\n"
            )
            result = subprocess.run([comfy_python, "-c", code], capture_output=True, text=True, timeout=20)
            env["torch"] = result.stdout.strip() or result.stderr.strip()
        except Exception as exc:
            env["torch"] = f"failed: {exc}"

        try:
            result = subprocess.run([comfy_python, "-m", "pip", "list"], capture_output=True, text=True, timeout=30)
            lines = []
            for line in result.stdout.splitlines():
                if re.search(r"torch|cuda|xformers|triton|numpy|transformers|diffusers|onnx|bitsandbytes", line, re.I):
                    lines.append(line)
            env["pip_relevant"] = "\n".join(lines)
        except Exception as exc:
            env["pip_relevant"] = f"failed: {exc}"

        if main_path:
            comfy_root = Path(main_path).parent
            custom_nodes = comfy_root / "custom_nodes"
            if custom_nodes.exists():
                env["custom_nodes"] = sorted([p.name for p in custom_nodes.iterdir() if p.is_dir()])[:300]
            models_root = comfy_root / "models"
            if models_root.exists():
                for sub in ("checkpoints", "diffusion_models", "unet", "vae", "clip", "text_encoders", "loras", "controlnet", "upscale_models"):
                    folder = models_root / sub
                    if folder.exists():
                        env["models_dirs"][sub] = sorted([p.name for p in folder.iterdir() if p.is_file()])[:200]
        return env

    def collect_comfy_api_context(self):
        url = normalize_comfy_url(self.comfy_url.get())
        context = {"url": url, "system_stats": None, "object_info_sample": None, "queue": None, "errors": []}
        for key, endpoint in (("system_stats", "/system_stats"), ("queue", "/queue")):
            try:
                context[key] = http_json("GET", f"{url}{endpoint}", timeout=10)
            except Exception as exc:
                context["errors"].append(f"{endpoint}: {exc}")
        try:
            obj = http_json("GET", f"{url}/object_info", timeout=20)
            if isinstance(obj, dict):
                class_names = sorted(obj.keys())
                context["object_info_sample"] = {
                    "class_count": len(class_names),
                    "classes": class_names[:500],
                }
        except Exception as exc:
            context["errors"].append(f"/object_info: {exc}")
        return context

    def build_diagnostic_pack(self):
        workflow_text = ""
        if self.workflow_data is not None:
            workflow_text = json.dumps(self.workflow_data, ensure_ascii=False)
            if len(workflow_text) > 100_000:
                workflow_text = workflow_text[:100_000] + "\n...TRUNCATED..."
        return {
            "app_focus": "ComfyUI local troubleshooting with Codex. Local safety first; do not suggest exposing ports publicly.",
            "comfy_url": normalize_comfy_url(self.comfy_url.get()),
            "comfy_main_py": self.comfy_main_path.get().strip(),
            "workflow_path": str(self.workflow_path) if self.workflow_path else "",
            "workflow_summary": workflow_summary(self.workflow_data) if self.workflow_data else "No workflow loaded.",
            "workflow_inventory": self.workflow_inventory,
            "prompt_error": self.last_prompt_error,
            "queue_error_summary": self.last_queue_error_summary,
            "parsed_queue_error": parse_queue_error(self.last_prompt_error),
            "last_prompt_id": self.last_prompt_id,
            "last_history": self.last_history,
            "api_output_nodes": collect_output_nodes(self.workflow_data),
            "ui_api_notes": self.ui_api_notes,
            "last_change_summary": self.last_change_summary,
            "runtime_code_context": self.runtime_code_context,
            "runtime_diagnosis": self.runtime_diagnosis_text,
            "proposed_risky_actions": self.proposed_risky_actions,
            "new_environment_assistant": {
                "target_dir": self.setup_target_dir.get().strip(),
                "profile": self.setup_profile.get(),
                "inferred_profile": self.infer_setup_profile(),
                "plan_steps": self.setup_plan_steps,
            },
            "recent_comfy_log": "\n".join(self.comfy_log_lines[-240:]),
            "comfy_api": self.collect_comfy_api_context(),
            "local_environment": self.collect_local_environment(),
            "user_search_roots_scan": self.folder_scan_result,
            "workflow_json": workflow_text,
        }

    def codex_worker(self, question, include_diagnostic_pack=False):
        self.message_queue.put(("progress_start", ""))
        try:
            pack_text = ""
            if include_diagnostic_pack:
                pack = sanitize_for_codex(self.build_diagnostic_pack())
                pack_text = json.dumps(pack, ensure_ascii=False, indent=2)
                if len(pack_text) > 160_000:
                    pack_text = pack_text[:160_000] + "\n...DIAGNOSTIC_PACK_TRUNCATED..."
            else:
                if self.workflow_data is not None:
                    safe_workflow = sanitize_for_codex(self.workflow_data)
                    safe_inventory = sanitize_for_codex(self.workflow_inventory)
                    workflow_text = json.dumps(safe_workflow, ensure_ascii=False)
                    if len(workflow_text) > 120_000:
                        workflow_text = workflow_text[:120_000] + "\n...TRUNCATED..."
                    pack_text = (
                        f"Workflow summary:\n{workflow_summary(self.workflow_data)}\n\n"
                        f"Workflow inventory:\n{json.dumps(safe_inventory, ensure_ascii=False, indent=2)}\n\n"
                        f"Workflow JSON:\n{workflow_text}\n"
                    )
                else:
                    pack_text = (
                        "No workflow is loaded. This is a general conversation inside the local controller app.\n"
                        "Help the user decide the next step. If ComfyUI diagnosis is needed, ask them to load a workflow, log, or diagnostic context.\n"
                    )
            prompt = (
                "あなたはローカル制作支援アプリ内にいるCodex agentです。\n"
                "ユーザーと普通に会話し、次に何をするべきかを一緒に整理してください。\n"
                "ComfyUIのworkflow、ログ、診断パックがある場合はそれを使って診断します。\n"
                "情報がない場合は、先読みを要求せず、今ある情報だけで短く実用的に答えてください。\n"
                "外部公開しない安全運用、127.0.0.1のComfyUI API、16GB VRAM環境を重視してください。\n\n"
            "回答方針:\n"
            "- 欠損ノード、モデル不足、LoRA互換性、OOM、PyTorch/CUDA競合を分けて考える。\n"
            "- 新しいComfyUI環境構築では、診断パック内のlocal_environmentを先に読み、ユーザーにnvidia-smi/git/python確認を手作業で求めない。\n"
            "- 新規環境構築の最初の返答は長くしない。作成path、Python version、CUDA方針など、本当に不足している確認だけを短く聞く。\n"
            "- RuntimeErrorのstack traceがある場合は、診断パック内のruntime_code_contextを最優先で読む。\n"
            "- ComfyUI本体/カスタムノードのコード修正が必要な場合は、workflow修正と混同せずcore_patch候補として扱う。\n"
            "- core_patchはランクD相当。必ずバックアップ、差分確認、ComfyUI再起動が必要と明記する。\n"
            "- いきなり破壊的な修復コマンドを出さず、確認手順を先に出す。\n"
                "- 実行コマンドが必要な場合は危険度とバックアップ要否を明記する。\n"
                "- 雑談や企画相談なら、workflow未読込でも自然に返答する。\n"
                "- 不確実な点は推定と明記する。\n\n"
                f"質問:\n{question}\n\n"
                f"Context:\n{pack_text}\n"
            )
            if self.codex_mode.get() == CODEX_MODE_CLI_EXEC:
                answer = self.call_codex_cli_exec(prompt)
                if not answer:
                    answer = "Codex CLI execから空の応答でした。接続確認を押して状態を確認してください。"
                self.last_codex_answer = answer
                self.chat("Codex", answer)
                return
            self.ensure_codex_app_server()
            base_instructions = (
                "あなたはRogoAI Comfy Doctorアプリ内のCodex agentです。"
                "ユーザーのローカルComfyUI制作を支援します。"
                "危険操作は勝手に実行せず、修正案は確認可能な形で出してください。"
            )
            client = CodexAppServerClient(
                normalize_codex_app_server_url(self.codex_app_server_url.get()),
                Path.cwd(),
                base_instructions,
                timeout=180,
                sandbox=self.codex_sandbox_value(),
            )
            try:
                client.initialize()
                account_info = client.request("account/read", {"refreshToken": True}, timeout=30)
                if not account_info.get("account"):
                    raise RuntimeError("OpenAI認証が必要です。上部の `ログイン` を押してCodex App Serverを認証してください。")
                answer = client.ask(prompt)
            finally:
                client.close()
            if not answer:
                answer = "Codex App Serverから空の応答でした。接続確認を押して状態を確認してください。"
            self.last_codex_answer = answer
            self.chat("Codex", answer)
        except FileNotFoundError:
            self.chat("Codex", "Codexが見つかりません。Codexをインストールし、ログイン後に `codex --version` が動く状態にしてください。")
        except subprocess.TimeoutExpired:
            self.chat("Codex", "Codex CLI exec応答がタイムアウトしました。workflowを小さくするか、質問を短くしてください。")
        except TimeoutError:
            self.chat("Codex", "Codex App Server応答がタイムアウトしました。workflowを小さくするか、質問を短くしてください。")
        except Exception as exc:
            mode = self.codex_mode.get()
            self.chat("Codex", f"Codex呼び出しに失敗しました ({mode}): {exc}")
        finally:
            if self.codex_exec_permission.get() == CODEX_PERMISSION_FULL:
                self.message_queue.put(("codex_permission_workspace", ""))
            self.message_queue.put(("progress_stop", ""))

    def call_codex_cli_exec(self, prompt):
        codex_exe = self.codex_path.get().strip() or find_codex_executable()
        if not codex_exe:
            raise FileNotFoundError("codex executable was not found")
        self.codex_path.set(codex_exe)
        # --skip-git-repo-check は古いバージョンでは未実装の場合がある。
        # `codex exec --help` の出力で存在確認してから使う。
        try:
            help_result = subprocess.run(
                [codex_exe, "exec", "--help"],
                capture_output=True, text=True, timeout=10
            )
            skip_flag_supported = "--skip-git-repo-check" in (help_result.stdout + help_result.stderr)
        except Exception:
            skip_flag_supported = False
        cmd = [
            codex_exe,
            "exec",
            "--sandbox",
            self.codex_sandbox_value(),
        ]
        if skip_flag_supported:
            cmd.append("--skip-git-repo-check")
        else:
            self.log("CLI exec: --skip-git-repo-check は未サポートのため省略します。")
        cmd += ["--cd", str(Path.cwd()), "-"]
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_COLOR"] = "1"
        result = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            env=env,
        )
        answer = result.stdout.strip()
        if result.stderr.strip():
            answer += "\n\n[stderr]\n" + result.stderr.strip()
        return answer


def main():
    root = Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
