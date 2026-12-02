"""Send a bounded script to the already-running local cdb console."""
import ctypes as c
from ctypes import wintypes as w
import struct
from pathlib import Path

def cdb_path(path):
    """CDB quoted filenames treat backslashes as escapes; forward slashes do not."""
    value=Path(path).resolve().as_posix()
    if any(ord(ch)<32 or ch in '\";' for ch in value):
        raise ValueError('Unsafe character in debugger file path')
    return value

def file_argument(path):
    return '"'+cdb_path(path)+'"'

def script_invocation(path):
    # $< consumes the whole unquoted remainder as filename and executes each
    # line separately. $$>< combines lines and reparses quoted .readmem inputs.
    return '$<'+cdb_path(path)

def normalize_script_invocation(text):
    command=text.rstrip('\r\n')
    for prefix in ('$$><','$><','$<'):
        if command.startswith(prefix):
            path=command[len(prefix):].strip()
            if path.startswith('"') and path.endswith('"'):path=path[1:-1]
            return script_invocation(path)
    return text

def send(debugger_pid,text):
    if '\n' in text.rstrip('\n'):raise ValueError('Send one script invocation, not multiline input')
    text=normalize_script_invocation(text)
    k=c.WinDLL('kernel32',use_last_error=True)
    k.AttachConsole.argtypes=[w.DWORD]
    k.CreateFileW.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,c.c_void_p]
    k.CreateFileW.restype=w.HANDLE
    k.WriteConsoleInputW.argtypes=[w.HANDLE,c.c_void_p,w.DWORD,c.POINTER(w.DWORD)]
    k.CloseHandle.argtypes=[w.HANDLE]
    k.FreeConsole()
    if not k.AttachConsole(debugger_pid):raise c.WinError(c.get_last_error())
    try:
        ids=(w.DWORD*64)();count=k.GetConsoleProcessList(ids,64)
        if not 0<count<=64 or debugger_pid not in ids[:count]:raise ValueError('Debugger console mismatch')
        h=k.CreateFileW('CONIN$',0x40000000,3,None,3,0,None)
        if h==c.c_void_p(-1).value:raise c.WinError(c.get_last_error())
        try:
            text=text.rstrip('\n')+'\r';raw=bytearray(len(text)*20)
            for i,ch in enumerate(text):
                struct.pack_into('<H2xIHHHHI',raw,i*20,1,1,1,13 if ch=='\r' else 0,0,ord(ch),0)
            buf=c.create_string_buffer(bytes(raw));written=w.DWORD()
            if not k.WriteConsoleInputW(h,buf,len(text),c.byref(written)) or written.value!=len(text):
                raise c.WinError(c.get_last_error())
        finally:k.CloseHandle(h)
    finally:k.FreeConsole()
