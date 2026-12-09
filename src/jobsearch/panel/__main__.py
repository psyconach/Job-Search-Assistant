"""Open the panel in the browser: ``python -m jobsearch.panel`` (Ctrl+C stops it)."""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

HOST = "127.0.0.1"  # only this computer can open the panel
APP = Path(__file__).with_name("app.py")


def streamlit_command(port: int) -> list[str]:
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(APP),
        "--server.address",
        HOST,
        "--server.port",
        str(port),
        "--server.headless",
        "true",  # no first-run email prompt; the browser is opened below
        "--browser.gatherUsageStats",
        "false",  # no usage statistics sent to Streamlit
        "--client.toolbarMode",
        "minimal",  # no "Deploy" button
    ]


def _wait_until_up(process: subprocess.Popen[bytes], port: int, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and process.poll() is None:
        with socket.socket() as sock:
            sock.settimeout(0.5)
            if sock.connect_ex((HOST, port)) == 0:
                return True
        time.sleep(0.3)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m jobsearch.panel",
        description="Open the local panel of stored postings ranked by match.",
    )
    parser.add_argument("--port", type=int, default=8501)
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)
    url = f"http://{HOST}:{args.port}"
    # Fixed command: this Python running Streamlit on our own app file; no outside input.
    process = subprocess.Popen(streamlit_command(args.port))  # noqa: S603
    print(f"Panel at {url} (Ctrl+C to stop)")
    try:
        if not args.no_browser and _wait_until_up(process, args.port):
            webbrowser.open(url)
        return process.wait()
    except KeyboardInterrupt:
        process.terminate()
        process.wait()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
