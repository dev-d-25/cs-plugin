#!/usr/bin/env python3
"""Deterministic DriveSeed resolver: file ID -> verified direct file URL.

Fast paths only. No browser, no timers, no clicking, no slow upload queue.

Tried in order:

  1. /wfile/<id>?type=1   -> workers.dev URLs          (Range works)
  2. /wfile/<id>?type=2   -> workers.dev URLs          (Range works)
  3. /file/<id>           -> "Instant Download V2" ->
                             instant.video-gen.xyz 302 ->
                             video-seed.dev/?url=<googleusercontent>
                             (no Range, no resume)

The workers.dev HOSTNAME rotates every request; the 32-hex path hash is
stable. The googleusercontent URL expires. Nothing is cached: every URL is
fetched and verified before it is printed.

Usage:
  python3 driveseed-resolve.py <list-url>            # every file in a list
  python3 driveseed-resolve.py <file-id>             # one file
  python3 driveseed-resolve.py <input> --download    # verified -> surge fetch
  python3 driveseed-resolve.py <input> --urls        # print URLs only (for -b)

Output TSV: label \t file-id \t status \t size \t kind \t url
"""
import re
import subprocess
import sys
import urllib.parse
import urllib.request

BASE = "https://driveseed.org"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HDRS = {"User-Agent": UA, "Referer": BASE + "/"}
PROBE = "/tmp/opencode/dsprobe.bin"


def get(url, timeout=40):
    try:
        req = urllib.request.Request(url, headers=HDRS)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace"), r.geturl()
    except Exception:
        return "", url


def curl_headers(url):
    try:
        r = subprocess.run(
            ["curl", "-s", "--max-time", "30", "-A", UA, "-D", "-",
             "-o", "/dev/null", url],
            capture_output=True, timeout=40)
        return r.stdout.decode("utf-8", "replace")
    except Exception:
        return ""


def ids_from_list(url):
    html, _ = get(url)
    return [(m.group(2).strip(), m.group(1)) for m in
            re.finditer(r'href="/file/([A-Za-z0-9]+)"[^>]*>([^<]+)', html)]


def worker_links(file_id):
    out = []
    for t in (1, 2):
        html, _ = get(f"{BASE}/wfile/{file_id}?type={t}")
        for u in re.findall(r'href="(https://[^"]*workers\.dev/[^"]+)"', html):
            u = u.replace("&amp;", "&")
            if u not in out:
                out.append(u)
    return out


def instant_link(file_id):
    """Instant Download V2 -> 302 -> video-seed.dev ?url=<direct file>."""
    html, _ = get(f"{BASE}/file/{file_id}")
    m = re.search(
        r'<a\s[^>]*href="([^"]+)"[^>]*>\s*(?:<[^>]*>\s*)*Instant Download V2',
        html, re.I)
    if not m:
        m = re.search(
            r'<a\s[^>]*href="([^"]+)"[^>]*>\s*(?:<[^>]*>\s*)*Instant Download',
            html, re.I)
    if not m:
        return None
    hop = m.group(1).replace("&amp;", "&")
    if hop.startswith("/"):
        hop = BASE + hop
    hdr = curl_headers(hop)
    loc = re.search(r"^location:\s*(\S+)", hdr, re.I | re.M)
    if not loc:
        return None
    dest = loc.group(1).strip()
    q = urllib.parse.parse_qs(urllib.parse.urlparse(dest).query)
    return q.get("url", [None])[0]


def probe(url):
    """GET first 4KB. Accept 206 (Range) or 200 with a real container start."""
    try:
        r = subprocess.run(
            ["curl", "-sL", "--max-time", "55", "-r", "0-4095",
             "-A", UA, "-e", BASE + "/", "-D", "-", "-o", PROBE, url],
            capture_output=True, timeout=65)
        hdr = r.stdout.decode("utf-8", "replace")
        cr = re.search(r"content-range:\s*bytes\s+0-\d+/(\d+)", hdr, re.I)
        cl = re.search(r"content-length:\s*(\d+)", hdr, re.I)
        cd = re.search(r"content-disposition:\s*attachment[^\\r]*", hdr, re.I)
        size = int(cr.group(1)) if cr else (int(cl.group(1)) if cl else None)
        data = open(PROBE, "rb").read()[:16]
        if data[:4] == b"\x1a\x45\xdf\xa3":
            kind = "matroska"
        elif data[:2] == b"PK":
            kind = "zip"
        elif data[4:8] == b"ftyp":
            kind = "mp4"
        else:
            return False, size, "not-media"
        # googleusercontent ignores Range and returns 200; workers return 206.
        if not cd and not cr:
            return False, size, "no-attachment"
        return True, size, kind
    except Exception:
        return False, None, "error"


def solve(label, file_id, download=False, urls_only=False):
    candidates = worker_links(file_id)
    inst = instant_link(file_id)
    if inst:
        candidates.append(inst)
    for url in candidates:
        ok, size, kind = probe(url)
        if not ok:
            continue
        if urls_only:
            print(url)
        else:
            tag = "NO-RANGE" if "googleusercontent" in url else "RANGE"
            print(f"{label}\t{file_id}\tOK:{tag}\t{size}\t{kind}\t{url}", flush=True)
        if download:
            subprocess.run(["surge", "fetch", url], check=False)
        return True
    if not urls_only:
        print(f"{label}\t{file_id}\tNO-FAST-LINK\t-\t-\t-", flush=True)
    return False


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    download = "--download" in sys.argv
    urls_only = "--urls" in sys.argv
    if not args:
        print(__doc__)
        sys.exit(1)
    src = args[0]

    if src.startswith("http"):
        items = ids_from_list(src) if "/list/" in src or "/file/" not in src \
            else [(src.split("/file/")[1].split("?")[0].split("/")[0],) * 2]
    else:
        items = [(src, src)]

    if not items:
        print("no file ids found", file=sys.stderr)
        sys.exit(2)

    good = 0
    for item in items:
        label, fid = (item[0], item[0]) if len(item) == 1 else item
        if solve(label, fid, download, urls_only):
            good += 1
    print(f"\n{good}/{len(items)} resolved to verified fast links", file=sys.stderr)


if __name__ == "__main__":
    main()
