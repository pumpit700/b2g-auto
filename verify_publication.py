"""Check the actual public dashboard and its marker, without secrets or API calls."""
import argparse
import json
import os
import re
import time
from pathlib import Path
from urllib.request import Request, urlopen

SITES = {
    "github": "https://pumpit700.github.io/b2g-auto/",
    "cloudflare": "https://bidradar365.pages.dev/",
}
KEYS = ("attempt", "last", "koica")

def timestamps(data):
    if not isinstance(data, dict) or any(not isinstance(data.get(k), str) for k in KEYS):
        raise ValueError("invalid publication marker")
    return {k: data[k] for k in KEYS}

def html_marker(html):
    match = re.search(r"\bconst REFRESH_DATA\s*=\s*(\{[^\r\n]*\});", html)
    if not match:
        raise ValueError("dashboard marker missing")
    return timestamps(json.loads(match.group(1)))

def read_public(url, limit):
    separator = "&" if "?" in url else "?"
    req = Request(url + separator + "verify=" + str(time.time_ns()),
                  headers={"Cache-Control": "no-cache, no-store", "Pragma": "no-cache",
                           "User-Agent": "B2G-Publication-Verification/1.0"})
    with urlopen(req, timeout=15) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("response exceeds limit")
    return body.decode("utf-8")

def check_site(base, expected, read=read_public):
    try:
        marker = timestamps(json.loads(read(base + "share/refresh.json", 65536)))
        if marker != expected:
            return False, "public marker is stale"
        if html_marker(read(base, 40 * 1024 * 1024)) != expected:
            return False, "public HTML is stale"
        return True, "public HTML and marker match saved data"
    except Exception as exc:
        return False, "verification failed (" + type(exc).__name__ + ")"

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--attempts", type=int, default=6)
    p.add_argument("--allow-stale", action="store_true")
    args = p.parse_args()
    expected = timestamps(json.loads(Path("share/refresh.json").read_text(encoding="utf-8")))
    if html_marker(Path("index.html").read_text(encoding="utf-8")) != expected:
        raise SystemExit("Local dashboard and marker are inconsistent; not safe to publish")
    status = dict.fromkeys(SITES, False)
    for attempt in range(max(1, min(8, args.attempts))):
        for name, base in SITES.items():
            if status[name]:
                continue
            status[name], message = check_site(base, expected)
            print(name + ": " + message, flush=True)
        if all(status.values()):
            break
        if attempt + 1 < max(1, min(8, args.attempts)):
            time.sleep(15)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            for name, ok in status.items():
                print(name + "=" + str(ok).lower(), file=out)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            print("### Public dashboard verification", file=out)
            print("Expected collection: " + expected["last"], file=out)
            for name, ok in status.items():
                print("- " + name + ": " + ("verified" if ok else "not verified"), file=out)
    if not all(status.values()) and not args.allow_stale:
        raise SystemExit("Public dashboard not verified")

if __name__ == "__main__":
    main()
