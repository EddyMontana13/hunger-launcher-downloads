"""Existing queue interrupt primitive, independent of multiplayer appearance."""
import ctypes
from ctypes import wintypes

def interrupt(reader,pid):
    k=reader.k
    k.GetProcessId.argtypes=[wintypes.HANDLE];k.GetProcessId.restype=wintypes.DWORD
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];k.OpenProcess.restype=wintypes.HANDLE
    k.DebugBreakProcess.argtypes=[wintypes.HANDLE]
    k.CheckRemoteDebuggerPresent.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.BOOL)]
    h=k.OpenProcess(0x43a,False,pid)
    if not h:raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not reader.alive() or k.GetProcessId(reader.h)!=pid or k.GetProcessId(h)!=pid:
            raise RuntimeError('Diagnostic process is no longer live')
        attached=wintypes.BOOL()
        if not k.CheckRemoteDebuggerPresent(h,ctypes.byref(attached)) or not attached.value:
            raise RuntimeError('Missing diagnostic debugger')
        if not k.DebugBreakProcess(h):raise ctypes.WinError(ctypes.get_last_error())
    finally:k.CloseHandle(h)
