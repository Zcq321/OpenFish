"""Import only flat Markdown members. No archive extraction."""

import io
from pathlib import PurePosixPath
import stat
import zipfile
from .store import PERSONA, reject


def unpack(raw):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            if not 1 <= len(infos) <= len(PERSONA):
                reject(422, "Select only personality Markdown files")
            result = {}
            for info in infos:
                name = info.filename
                mode = (info.external_attr >> 16) & 0xFFFF
                if (
                    name not in PERSONA
                    or name in result
                    or PurePosixPath(name).name != name
                    or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                    or info.file_size > 16384
                ):
                    reject(422, "Invalid personality member")
                result[name] = z.read(info).decode("utf-8")
            return result
    except (
        ValueError,
        RuntimeError,
        NotImplementedError,
        zipfile.BadZipFile,
        UnicodeError,
    ):
        reject(422, "Invalid personality archive")


def pack(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()
