import json
import os
import sys
import time
import urllib.request


def main():
    base = "http://127.0.0.1:" + os.getenv("HEADROOM_PII_PORT", "8788")
    deadline = time.monotonic() + 32
    try:
        # Native readiness checks Headroom components; PII readiness additionally
        # exercises mandatory Presidio and configured Redis/state dependencies.
        for path, field in (("/readyz", "ready"), ("/pii/ready", "pii_installed")):
            request = urllib.request.Request(base + path)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                sys.exit(1)
            with urllib.request.urlopen(request, timeout=remaining) as response:
                if response.status != 200 or json.load(response).get(field) is not True:
                    sys.exit(1)
    except Exception:
        sys.exit(1)


if __name__ == "__main__":
    main()
