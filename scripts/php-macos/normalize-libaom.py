#!/usr/bin/env python3
"""Verify Gitiles source contents and add the root directory SPC's extractor expects."""

import copy
import gzip
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.request


def normalize(source, target):
    with tarfile.open(source) as original, target.open("wb") as output:
        with gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for member in sorted(original.getmembers(), key=lambda item: item.name):
                    normalized = copy.copy(member)
                    normalized.name = "libaom/" + member.name
                    normalized.mtime = normalized.uid = normalized.gid = 0
                    normalized.uname = normalized.gname = ""
                    normalized.pax_headers = {}
                    if member.isfile():
                        with original.extractfile(member) as content:
                            archive.addfile(normalized, content)
                    else:
                        archive.addfile(normalized)


def download(url, target, attempts=6):
    """Gitiles intermittently answers 429/5xx for archive requests; back off and retry."""
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as response, target.open("wb") as output:
                shutil.copyfileobj(response, output)
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            transient = not isinstance(error, urllib.error.HTTPError) or error.code == 429 or error.code >= 500
            if not transient or attempt == attempts:
                raise
            delay = 15 * attempt
            print(f"libaom download failed ({error}); retrying in {delay}s", file=sys.stderr)
            time.sleep(delay)


def main():
    profile = json.loads(Path(sys.argv[1]).read_text())["source_overrides"]["libaom"]
    output = Path(sys.argv[2])
    output.mkdir(parents=True, exist_ok=True)
    raw = output / "libaom-upstream.tar.gz"
    download(profile["url"], raw)
    spec = importlib.util.spec_from_file_location(
        "overrides", Path(__file__).with_name("verify-overrides.py")
    )
    overrides = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(overrides)
    if overrides.tree_digest(raw) != profile["checksum"]:
        raise ValueError("Official libaom source contents do not match the pinned release")
    normalize(raw, output / profile["filename"])
    if overrides.tree_digest(output / profile["filename"], profile["tree_prefix"]) != profile["checksum"]:
        raise ValueError("Normalized libaom source contents changed")


if __name__ == "__main__":
    main()
