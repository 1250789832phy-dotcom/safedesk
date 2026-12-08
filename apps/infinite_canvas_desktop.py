"""Launch the DI-GI workbench and its internal SafeDesk core."""

import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


CANVAS_PORT = 19371


def _ready(url, process, label, timeout=60):
    deadline = time.monotonic() + timeout
    last_error = "not responding yet"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{label} exited with code {process.returncode}.")
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if 200 <= response.status < 500:
                    return
        except (OSError, urllib.error.URLError) as error:
            last_error = str(error)
        time.sleep(0.25)
    raise TimeoutError(f"{label} did not become ready: {last_error}")


def _stop(process):
    if process is None or process.poll() is not None:
        return
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        process.wait(timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run(*, no_browser=False, port=CANVAS_PORT, data_dir=None):
    repo = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    cli = repo / "tools" / "infinite-canvas" / "node_modules" / "@basketikun" / "infinite-canvas" / "dist" / "index.js"
    if not node or not cli.is_file():
        raise RuntimeError("未找到 Node.js 或 Infinite Canvas 运行包。请先安装 Node.js 22+ 并在 tools/infinite-canvas 执行 npm ci。")

    patcher = repo / "tools" / "infinite-canvas" / "compose-workbench.mjs"
    patch_result = subprocess.run([node, str(patcher)], cwd=repo, check=False)
    if patch_result.returncode:
        raise RuntimeError("无法初始化 DI-GI 画布，请重新安装画布依赖。")

    data_dir = data_dir or (repo / "data" / "di-gi-canvas")
    data_dir = data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    ipc_dir = repo / "data" / ".di-gi-ipc"
    ipc_dir.mkdir(mode=0o700, exist_ok=True)
    origin = f"http://127.0.0.1:{port}"
    canvas = None
    try:
        canvas = subprocess.Popen(
            [node, str(cli), "serve", "--data-dir", str(data_dir), "--port", str(port)],
            cwd=repo, env={**os.environ, "DIGI_PYTHON": sys.executable, "DIGI_REPO": str(repo),
                           "DIGI_IPC_DIR": str(ipc_dir),
                           "DIGI_MCP_CONFIG_DIR": str(data_dir / ".di-gi-config")},
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        _ready(f"{origin}/di-gi/ready", canvas, "DI-GI 工作台")
        canvas_url = f"{origin}/"
        print(f"DI-GI 工作台: {canvas_url}", flush=True)
        if not no_browser:
            webbrowser.open(canvas_url)
        if canvas.wait():
            raise RuntimeError("DI-GI 工作台服务已退出。")
    finally:
        _stop(canvas)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=CANVAS_PORT)
    parser.add_argument("--data-dir", type=Path)
    arguments = parser.parse_args()
    try:
        run(no_browser=arguments.no_browser, port=arguments.port, data_dir=arguments.data_dir)
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print(f"DI-GI 启动失败：{error}", file=sys.stderr, flush=True)
        raise SystemExit(1)
