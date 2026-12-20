"""Bounded local NTFS Markdown reads. Hold every parent open without write/delete sharing."""
from contextlib import ExitStack
import ctypes as C
from ctypes import wintypes as W
import msvcrt
import os
from pathlib import Path
import stat

KERNEL=C.WinDLL("kernel32",use_last_error=True)
KERNEL.CreateFileW.argtypes=(W.LPCWSTR,W.DWORD,W.DWORD,W.LPVOID,W.DWORD,W.DWORD,W.HANDLE)
KERNEL.CreateFileW.restype=W.HANDLE
KERNEL.CloseHandle.argtypes=(W.HANDLE,)
KERNEL.GetFileInformationByHandleEx.argtypes=(W.HANDLE,C.c_int,W.LPVOID,W.DWORD)
INVALID=C.c_void_p(-1).value
class Attributes(C.Structure):
    _fields_=[("attributes",W.DWORD),("tag",W.DWORD)]

def handle(path,directory):
    access=0x80 if directory else 0x80000000  # FILE_READ_ATTRIBUTES or GENERIC_READ
    h=KERNEL.CreateFileW(str(path),access,1,None,3,0x02200000,None)
    if h==INVALID: raise C.WinError(C.get_last_error())
    try:
        a=Attributes()
        if not KERNEL.GetFileInformationByHandleEx(h,9,C.byref(a),C.sizeof(a)):
            raise C.WinError(C.get_last_error())
        if a.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or bool(a.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)!=directory:
            raise OSError("Expected an ordinary local directory or file")
        return h
    except BaseException:
        KERNEL.CloseHandle(h)
        raise

def read_markdown(path,names):
    p=Path(path)
    if ".." in p.parts: raise ValueError("Parent components not accepted")
    p=p.absolute()
    if len(p.drive)!=2 or p.drive[1]!=":" or any(":" in s or s.endswith((" ",".")) for s in p.parts[1:]):
        raise ValueError("Use a local drive path")
    result={}
    with ExitStack() as held:
        for item in (*reversed(p.parents),p):
            held.callback(KERNEL.CloseHandle,handle(item,True))
        for name in names:
            try: h=handle(p/name,False)
            except FileNotFoundError: continue
            try: fd=msvcrt.open_osfhandle(h,os.O_RDONLY|os.O_BINARY)
            except BaseException:
                KERNEL.CloseHandle(h)
                raise
            with os.fdopen(fd,"rb") as src:
                raw=src.read(16385)
            if len(raw)>16384: raise ValueError("Markdown file too large")
            result[name]=raw.decode("utf-8")
    return result

