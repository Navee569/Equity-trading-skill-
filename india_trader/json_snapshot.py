"""Bounded read-only snapshots of atomically replaced JSON; never a write lock."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import time


@contextmanager
def snapshot_handle(path):
    path=Path(path)
    if any(p.is_symlink() for p in (path,*path.parents)):
        raise ValueError('snapshot path is a symlink')
    if os.name=='nt':
        # Share DELETE as well as READ/WRITE. Some Windows filesystems still
        # require a brief writer retry until the short read handle closes.
        import ctypes
        from ctypes import wintypes
        import msvcrt
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        create=kernel.CreateFileW
        create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,
                         wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        create.restype=wintypes.HANDLE
        close=kernel.CloseHandle;close.argtypes=[wintypes.HANDLE];close.restype=wintypes.BOOL
        handle=create(str(path.absolute()),0x80000000,7,None,3,0x00200000,None)
        if handle==ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:descriptor=msvcrt.open_osfhandle(int(handle),os.O_RDONLY|os.O_BINARY)
        except BaseException:
            close(handle)
            raise
    else:
        descriptor=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
    with os.fdopen(descriptor,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise ValueError('snapshot is not a regular file')
        yield stream


def load_json_snapshot(path,*,maximum=5_000_000):
    """One bounded handle, with brief sharing/replace retries; no cached fallback."""
    for attempt in range(3):
        try:
            with snapshot_handle(path) as stream:
                if os.fstat(stream.fileno()).st_size>maximum:
                    raise ValueError('snapshot is too large')
                raw=stream.read(maximum+1)
                if len(raw)>maximum:raise ValueError('snapshot is too large')
            document=json.loads(raw.decode('utf-8'))
            if not isinstance(document,dict):raise ValueError('snapshot must be an object')
            return document
        except (OSError,json.JSONDecodeError,UnicodeError):
            if attempt==2:raise
            time.sleep((0.01,0.03)[attempt])


def replace_snapshot(source,target):
    """Preserve the old committed ledger during bounded Windows sharing retries."""
    for attempt in range(5):
        try:
            os.replace(source,target)
            return
        except OSError as exc:
            if attempt==4 or getattr(exc,'winerror',None) not in (5,32,33):
                raise
            time.sleep((0.01,0.03,0.06,0.10)[attempt])
