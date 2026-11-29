"""Preview the site locally: rebuild the data, then serve site/ and open it in the browser.

    python3 scripts/preview.py            # build, then serve on http://localhost:8765
    python3 scripts/preview.py --no-build # serve the existing site/data/latest.json
    python3 scripts/preview.py --port 9000

Stop with Ctrl+C.
"""
import argparse
import functools
import subprocess
import sys
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--no-build", action="store_true", help="skip build.py and serve the existing data")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args()

    if not args.no_build:
        print("Building site/data/latest.json ...")
        if subprocess.run([sys.executable, str(ROOT / "scripts" / "build.py")], cwd=ROOT).returncode != 0:
            sys.exit("build.py failed, so not serving. Use --no-build to serve the old data.")

    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(ROOT / "site"))
    url = f"http://localhost:{args.port}"
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(f"Serving {url}  (Ctrl+C to stop)")
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")


if __name__ == "__main__":
    main()
