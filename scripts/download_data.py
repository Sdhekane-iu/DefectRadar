"""Download the raw NHTSA ODI flat files used by DefectRadar.

Source: https://www.nhtsa.gov/nhtsa-datasets-and-apis (public domain, updated daily).
Files are saved (still zipped, ~65 MB) to data/raw/; load_data.py reads the zips directly.

Usage:  python scripts/download_data.py
"""
import sys
import urllib.request
import zipfile

from db import DATA_DIR

BASE = "https://static.nhtsa.gov/odi/ffdd"
FILES = {
    # complaints received by NHTSA from 2025-01-01 to today (5-year chunk file)
    "COMPLAINTS_RECEIVED_2025-2026.zip": f"{BASE}/cmpl/COMPLAINTS_RECEIVED_2025-2026.zip",
    # recall campaigns filed since 2010
    "FLAT_RCL_POST_2010.zip": f"{BASE}/rcl/FLAT_RCL_POST_2010.zip",
    # all defect investigations (filtered to 2010+ during load)
    "FLAT_INV.zip": f"{BASE}/inv/FLAT_INV.zip",
}
DICTIONARIES = {
    "CMPL.txt": f"{BASE}/cmpl/CMPL.txt",
    "RCL.txt": f"{BASE}/rcl/RCL.txt",
    "INV.txt": f"{BASE}/inv/INV.txt",
}


def fetch(url: str, dest) -> None:
    print(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "DefectRadar-coursework/1.0"})
    with urllib.request.urlopen(req) as resp, open(dest, "wb") as out:
        while chunk := resp.read(1 << 20):
            out.write(chunk)


def main() -> int:
    raw = DATA_DIR / "raw"
    dicts = DATA_DIR / "dictionaries"
    raw.mkdir(parents=True, exist_ok=True)
    dicts.mkdir(parents=True, exist_ok=True)

    for name, url in DICTIONARIES.items():
        fetch(url, dicts / name)

    for name, url in FILES.items():
        zpath = raw / name
        fetch(url, zpath)
        with zipfile.ZipFile(zpath) as z:   # integrity check; the loader reads the zip directly
            bad = z.testzip()
            if bad:
                raise SystemExit(f"corrupt member {bad} in {name}")
            print(f"  ok: {', '.join(z.namelist())}")
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
