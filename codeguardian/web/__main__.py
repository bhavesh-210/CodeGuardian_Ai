"""Start the CodeGuardian web app:  python -m codeguardian.web [--port 8501] [--no-browser]"""
import argparse
import os
import threading
import webbrowser

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser(description="CodeGuardian web app")
    ap.add_argument("--port", type=int, default=8501)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--host", default="127.0.0.1",
                    help="127.0.0.1 (default) keeps it on this computer. Use 0.0.0.0 only inside a container "
                         "with CG_HOSTED=1 and CG_ACCESS_CODE set, e.g. a Hugging Face Space.")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    print(f"CodeGuardian is running at {url}  (press Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    # 127.0.0.1 only: the app runs code on this machine, so it must not be reachable from the network
    if args.host != "127.0.0.1" and not os.environ.get("CG_ACCESS_CODE"):
        raise SystemExit("Refusing to listen on the network without CG_ACCESS_CODE: anyone could run code here.")
    uvicorn.run("codeguardian.web.server:app", host=args.host, port=args.port, log_level="warning",
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
