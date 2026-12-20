"""Maintainer-only: resolve the already pinned versions for 64-bit CPython 3.13."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from urllib.request import urlopen
from packaging.tags import cpython_tags, compatible_tags
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
TAGS = list(cpython_tags((3, 13), abis=["cp313"], platforms=["win_amd64"]))
TAGS += list(compatible_tags((3, 13), "cp313", ["win_amd64"]))
RANK = {tag: i for i, tag in enumerate(TAGS)}

def wheel(line):
    name, version = line.split("==")
    with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=40) as response:
        release = json.load(response)
    choices = []
    for artifact in release["urls"]:
        if artifact["packagetype"] != "bdist_wheel" or artifact["yanked"]:
            continue
        tags = parse_wheel_filename(artifact["filename"])[3]
        matches = [RANK[tag] for tag in tags if tag in RANK]
        if matches:
            choices.append((min(matches), artifact["filename"], artifact))
    if not choices:
        raise ValueError(f"No compatible wheel for {line}")
    _, filename, a = min(choices)
    return {"name": name,"version":version,"filename":filename,"url":a["url"],
            "sha256":a["digests"]["sha256"],"size":a["size"],"release":release["info"]["package_url"]}

if __name__ == "__main__":
    lines = (ROOT/"requirements.lock").read_text().splitlines() + ["colorama==0.4.6"]
    with ThreadPoolExecutor(5) as pool:
        wheels=list(pool.map(wheel,sorted(lines)))
    runtime={"version":"3.13.17","filename":"python-3.13.17-embed-amd64.zip",
             "url":"https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip",
             "release":"https://www.python.org/downloads/release/python-31317/",
             "sha256":"9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"}
    (ROOT/"windows/artifacts.lock.json").write_text(json.dumps({"runtime":runtime,"wheels":wheels},indent=2)+"\n",encoding="utf-8")
    print(f"Locked {len(wheels)} Windows-compatible wheels")

