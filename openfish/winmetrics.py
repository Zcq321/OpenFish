"""Windows process working set, in KiB. Missing counters stay absent."""
import ctypes as C
from ctypes import wintypes as W

class Counters(C.Structure):
    _fields_=[("cb",W.DWORD),("page_faults",W.DWORD)] + [
        (n,C.c_size_t) for n in ("peak_working_set","working_set","peak_paged","paged","peak_nonpaged","nonpaged","pagefile","peak_pagefile")
    ]

def memory():
    kernel=C.WinDLL("kernel32",use_last_error=True)
    kernel.GetCurrentProcess.restype=W.HANDLE
    psapi=C.WinDLL("psapi",use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes=[W.HANDLE,C.POINTER(Counters),W.DWORD]
    data=Counters()
    data.cb=C.sizeof(data)
    if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(),C.byref(data),data.cb):
        return {"rss_kib":data.working_set//1024}
    return {}

