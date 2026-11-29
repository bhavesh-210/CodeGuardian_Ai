"""Start the CodeGuardian web app:  python -m codeguardian.web [--port 8501] [--no-browser]"""
import argparse
import threading
import webbrowser

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser(description="CodeGuardian web app")
    ap.add_argument("--port", type=int, default=8501)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    print(f"CodeGuardian is running at {url}  (press Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    # 127.0.0.1 only: the app runs code on this machine, so it must not be reachable from the network
    uvicorn.run("codeguardian.web.server:app", host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
