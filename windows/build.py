"""Assemble the x64 portable tree from pinned official archives. Build-time networking only."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import urlopen
import zipfile

ROOT=Path(__file__).resolve().parents[1]
BUILD=ROOT/".build"
CACHE=BUILD/"artifacts"
STAGE=BUILD/"OpenFish-v0.7-Windows-x64"

def download(entry):
    target=CACHE/entry["filename"]
    if not target.exists():
        if urlsplit(entry["url"]).hostname not in {"www.python.org","files.pythonhosted.org"}:
            raise ValueError("Unknown artifact host")
        temp=target.with_suffix(target.suffix+".partial")
        with urlopen(entry["url"],timeout=90) as r, temp.open("wb") as f:
            shutil.copyfileobj(r,f)
        with temp.open("rb") as f:
            actual=hashlib.file_digest(f,"sha256").hexdigest()
        if actual!=entry["sha256"]:
            temp.unlink()
            raise ValueError("Upstream hash mismatch: "+target.name)
        temp.replace(target)
    with target.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=entry["sha256"]: raise ValueError("Cached hash mismatch: "+target.name)
    return target

def unpack(file,dest,wheel):
    with zipfile.ZipFile(file) as z:
        for member in z.infolist():
            path=PurePosixPath(member.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in member.filename or ":" in member.filename:
                raise ValueError("Invalid archive path")
            if member.is_dir(): continue
            if wheel and path.parts[0].endswith(".data"):
                if path.parts[1] not in ("purelib","platlib"):
                    raise ValueError("Unsupported wheel layout "+member.filename)
                path=PurePosixPath(*path.parts[2:])
            out=dest/path
            out.parent.mkdir(parents=True,exist_ok=True)
            with z.open(member) as src, out.open("xb") as dst: shutil.copyfileobj(src,dst)

def assemble():
    lock=json.loads((ROOT/"windows/artifacts.lock.json").read_text())
    CACHE.mkdir(parents=True,exist_ok=True)
    entries=[lock["runtime"],*lock["wheels"]]
    with ThreadPoolExecutor(5) as pool: files=list(pool.map(download,entries))
    if STAGE.exists(): raise SystemExit("Stage already exists; choose a fresh .build directory.")
    runtime=STAGE/"runtime"
    runtime.mkdir(parents=True)
    unpack(files[0],runtime,False)
    (runtime/"python313._pth").write_text("python313.zip\n.\nLib/site-packages\n..\n",encoding="ascii")
    for file in files[1:]: unpack(file,runtime/"Lib/site-packages",True)
    tracked=subprocess.check_output(["git","ls-files","-z"],cwd=ROOT).decode().split("\0")
    for name in filter(None,tracked):
        source=ROOT/name
        if not source.is_file(): continue
        dest=STAGE/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(source,dest)
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "windows\\build-client.cmd"], cwd=STAGE, check=True)
    for cmd in STAGE.glob("*.cmd"):
        cmd.write_bytes(cmd.read_text().replace("\n","\r\n").encode("ascii"))
    subprocess.run(["git","bundle","create",str(STAGE/"windows/source.bundle"),"--all"],cwd=ROOT,check=True)
    print(STAGE)

def archive():
    if (STAGE/"state").exists(): raise ValueError("Refusing to package runtime data")
    out=BUILD/"OpenFish-v0.7-Windows-x64.zip"
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for path in sorted(STAGE.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts: z.write(path,path.relative_to(STAGE.parent))
    with out.open("rb") as f: print(out.name,out.stat().st_size,hashlib.file_digest(f,"sha256").hexdigest())

if __name__=="__main__":
    if sys.argv[1:]==["--zip"]: archive()
    else: assemble()

