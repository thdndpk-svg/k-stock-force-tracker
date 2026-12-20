"""Verify this run's dashboard data without logging quotes or credentials."""
import hashlib
import json
from pathlib import Path
import sys
import time
import urllib.request

PAGE = "https://thdndpk-svg.github.io/k-stock-force-tracker/data.json"


def validate(payload):
    items = payload.get("items", [])
    if payload.get("marketCsv") != "kis_market.csv" or not items or not payload.get("generatedAt"):
        raise ValueError("Missing mobile data or unexpected data source")
    if not any(x.get("code") and float(x.get("close") or 0)>0 for x in items):
        raise ValueError("No priced stocks in new mobile data")
    print("KIS mobile data", payload["generatedAt"], len(items), "stocks", flush=True)


def main():
    raw = Path("docs/data.json").read_bytes()
    validate(json.loads(raw))
    if "--published" not in sys.argv:
        return
    version = hashlib.sha256(raw).hexdigest()[:16]
    for attempt in range(8):
        try:
            url = f"{PAGE}?verify={version}-{attempt}"
            with urllib.request.urlopen(url,timeout=12) as r:
                if r.read(len(raw)+1)==raw:
                    print("Verified published mobile snapshot",version)
                    return
        except OSError as err:
            print("Verification retry",type(err).__name__)
        if attempt < 7:
            time.sleep(8)
    raise SystemExit("Could not verify published data.json against this build")


if __name__ == "__main__":
    main()
