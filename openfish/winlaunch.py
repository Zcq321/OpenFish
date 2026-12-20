"""Inspect target privileges and run the isolated acceptance fixture as a basic user."""
import ctypes as c
from ctypes import wintypes as w
import os
import subprocess
import sys

A = c.WinDLL('advapi32', use_last_error=True)
K = c.WinDLL('kernel32', use_last_error=True)
H, D, P = w.HANDLE, w.DWORD, c.c_void_p


def api(lib, name, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = w.BOOL
    return fn


def check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


class Startup(c.Structure):
    _fields_ = [('cb', D), ('reserved', P), ('desktop', P), ('title', P),
                ('geometry', D * 7), ('flags', D), ('show', w.WORD), ('size', w.WORD),
                ('reserved2', P), ('stdin', H), ('stdout', H), ('stderr', H)]


class Process(c.Structure):
    _fields_ = [('process', H), ('thread', H), ('pid', D), ('tid', D)]


class Label(c.Structure):
    _fields_ = [('sid', P), ('attributes', D)]


def medium_integrity(token):
    # A SAFER normal-user token may still inherit high integrity with UAC off.
    sid = c.create_string_buffer(68)
    size = D(len(sid))
    check(api(A, 'CreateWellKnownSid', D,P,P,P)(67,None,sid,c.byref(size)))
    label = Label(c.addressof(sid), 0x20)
    check(api(A, 'SetTokenInformation', H,D,P,D)(token,25,c.byref(label),c.sizeof(label)+size.value))


def restricted_run(argv):
    """Use SAFER_LEVELID_NORMALUSER; wait and return the real child's exit code."""
    return _run(sys.executable, argv, os.getcwd(), wait_for_exit=True)


def start_app(path, args):
    import subprocess
    exe = str(path)
    if not c.windll.shell32.IsUserAnAdmin():
        return subprocess.Popen([exe,*args], executable=exe, cwd=str(path.parent),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, shell=False).pid
    return _run(exe, args, str(path.parent), wait_for_exit=False)


def _run(exe, argv, cwd, *, wait_for_exit):
    level, token, info = H(), H(), Process()
    start = Startup()
    start.cb = c.sizeof(start)
    close = api(K, 'CloseHandle', H)
    try:
        check(api(A, 'SaferCreateLevel', D,D,D,P,P)(2,0x20000,1,c.byref(level),None))
        check(api(A, 'SaferComputeTokenFromLevel', H,H,P,D,P)(level,None,c.byref(token),0,None))
        medium_integrity(token)
        args = c.create_unicode_buffer(subprocess.list2cmdline([exe, *argv]))
        launch = api(A, 'CreateProcessAsUserW', H,w.LPCWSTR,w.LPWSTR,P,P,w.BOOL,D,P,w.LPCWSTR,P,P)
        check(launch(token,exe,args,None,None,False,0,None,cwd,c.byref(start),c.byref(info)))
        if not wait_for_exit:
            return info.pid
        wait = api(K, 'WaitForSingleObject', H,D)
        wait.restype = D
        code = D()
        check(wait(info.process, 0xffffffff) == 0)
        check(api(K, 'GetExitCodeProcess', H,P)(info.process,c.byref(code)))
        return code.value
    finally:
        for handle in (info.thread, info.process, token.value):
            if handle:
                close(handle)
        if level.value:
            api(A, 'SaferCloseLevel', H)(level)


def ordinary_token(token):
    """Reject UIAccess and high integrity, including when UAC is disabled."""
    query = api(A, 'GetTokenInformation', H,D,P,D,P)
    def data(kind):
        size = D()
        query(token, kind, None, 0, c.byref(size))
        if not 0 < size.value <= 65536:
            raise ValueError('Cannot inspect token')
        buf = c.create_string_buffer(size.value)
        check(query(token, kind, buf, len(buf), c.byref(size)))
        return buf

    def flag(kind):
        return int.from_bytes(data(kind).raw, 'little')

    def matches(sid, kind):
        return api(A,'IsWellKnownSid',P,D)(sid,kind)

    integrity = data(25)  # TokenIntegrityLevel
    if flag(26) or not matches(Label.from_buffer(integrity).sid, 67):
        return False
    if not flag(20):
        return True
    # With UAC disabled even SAFER reports TokenElevation=true. Require a
    # filtered default token whose Administrators group is explicitly deny-only.
    if flag(18) != 1 or flag(21) != 1:
        return False
    groups = data(2)
    count = D.from_buffer(groups).value
    entries = (Label * count).from_buffer(groups, c.alignment(Label))
    return any(matches(g.sid, 26) and g.attributes & 0x10 and not g.attributes & 4
               for g in entries)

