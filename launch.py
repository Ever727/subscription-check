"""Open the local app using the current Python; no packages or keys are installed."""

import argparse
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import urlopen
import webbrowser


def main():
    parser = argparse.ArgumentParser(description="启动订阅有数并打开浏览器")
    parser.add_argument("--demo", action="store_true", help="运行不调用模型的模拟演示")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        raise SystemExit("请先安装 Python 3.9 或更高版本：https://www.python.org/downloads/")
    root = Path(__file__).resolve().parent
    port = args.port or (8770 if args.demo else 8765)
    if not 1024 <= port <= 65535:
        raise SystemExit("端口应在 1024–65535 之间。")
    try:
        with socket.socket() as check:
            check.bind(("127.0.0.1", port))
    except OSError:
        raise SystemExit(f"端口 {port} 已在使用。如果已经启动，请打开 http://127.0.0.1:{port}/；或关闭旧窗口后再启动。")
    command = [sys.executable, "-B", str(root / "app.py"), "--port", str(port)]
    if args.demo:
        command += ["--demo", "--data-dir", str(root / "private-data" / "demo")]
    child = subprocess.Popen(command, cwd=root)
    url = f"http://127.0.0.1:{port}/"
    try:
        for _ in range(50):
            if child.poll() is not None:
                raise SystemExit("启动未完成，请查看上方提示。")
            try:
                with urlopen(url + "api/config", timeout=.3) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(.1)
        else:
            raise SystemExit("服务尚未就绪，请关闭后重试。")
        if args.demo:
            print("当前是模拟演示：不联网、不调用模型，不能用于判断条款或模型准确率。", flush=True)
        print("浏览器地址：" + url + "\n请保持此窗口打开。关闭时按 Ctrl+C。", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        child.wait()
    except KeyboardInterrupt:
        pass
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    main()
