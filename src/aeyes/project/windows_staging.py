"""Win32 staging primitives for local drives. Imported only on Windows."""
from __future__ import annotations

import ctypes as ct
import msvcrt
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes as wt
from pathlib import Path
from typing import BinaryIO

_kernel = ct.WinDLL("kernel32", use_last_error=True)
_security = ct.WinDLL("advapi32", use_last_error=True)
_create_file = _kernel.CreateFileW
_create_file.argtypes = [
    wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE,
]
_create_file.restype = wt.HANDLE
_close = _kernel.CloseHandle
_close.argtypes = [wt.HANDLE]
_free = _kernel.LocalFree
_free.argtypes = [wt.HANDLE]
_free.restype = wt.HANDLE
_create_directory = _kernel.CreateDirectoryW
_create_directory.argtypes = [wt.LPCWSTR, wt.LPVOID]
_convert = _security.ConvertStringSecurityDescriptorToSecurityDescriptorW
_convert.argtypes = [wt.LPCWSTR, wt.DWORD, ct.POINTER(wt.LPVOID), wt.LPVOID]
_attributes = _kernel.GetFileInformationByHandleEx
_attributes.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
_volume = _kernel.GetVolumeInformationW
_volume.argtypes = [
    wt.LPCWSTR, wt.LPWSTR, wt.DWORD, wt.LPVOID, wt.LPVOID, wt.LPVOID, wt.LPWSTR, wt.DWORD,
]

_OPEN_REPARSE_POINT = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_SHARE_READ = 1
_OPEN_EXISTING = 3
_CREATE_NEW = 1


class _SecurityAttributes(ct.Structure):
    _fields_ = [("length", wt.DWORD), ("descriptor", wt.LPVOID), ("inherit", wt.BOOL)]


def _mkdir(path: Path) -> None:
    # Protected DACL, owner rights only, inherited by child directories and files.
    descriptor = wt.LPVOID()
    if not _convert("D:P(A;OICI;FA;;;OW)", 1, ct.byref(descriptor), None):
        raise ct.WinError(ct.get_last_error())
    try:
        attrs = _SecurityAttributes(ct.sizeof(_SecurityAttributes), descriptor, False)
        if not _create_directory(str(path), ct.byref(attrs)):
            error = ct.get_last_error()
            if error != 183 or path.name != ".staging":
                raise ct.WinError(error)
    finally:
        _free(descriptor)


def _open(path: Path, access: int, disposition: int, *, directory: bool) -> int:
    flags = _OPEN_REPARSE_POINT | (_BACKUP_SEMANTICS if directory else 0)
    handle = _create_file(str(path), access, _SHARE_READ, None, disposition, flags, None)
    if handle == wt.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        # FileAttributeTagInfo on the opened object, without following a junction.
        info = (wt.DWORD * 2)()
        if not _attributes(handle, 9, ct.byref(info), ct.sizeof(info)):
            raise ct.WinError(ct.get_last_error())
        if (
            info[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or bool(info[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != directory
        ):
            raise ValueError("unsafe staging object or reparse point")
        return handle
    except BaseException:
        _close(handle)
        raise


@contextmanager
def pin_directory(path: Path, *, create: bool) -> Iterator[None]:
    if not path.name:
        flags = wt.DWORD()
        if not _volume(str(path), None, 0, None, None, ct.byref(flags), None, 0):
            raise ct.WinError(ct.get_last_error())
        if not flags.value & 8:  # FILE_PERSISTENT_ACLS
            raise ValueError("staging requires persistent access control")
    if create:
        _mkdir(path)
    # FILE_READ_ATTRIBUTES, with neither delete nor write sharing.
    handle = _open(path, 0x80, _OPEN_EXISTING, directory=True)
    try:
        yield
    finally:
        _close(handle)


def open_payload(path: Path, *, create: bool) -> BinaryIO:
    handle = _open(
        path, 0x40000000 if create else 0x80000000,  # GENERIC_WRITE / GENERIC_READ
        _CREATE_NEW if create else _OPEN_EXISTING, directory=False,
    )
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY))
    except BaseException:
        _close(handle)
        raise
    return os.fdopen(fd, "wb" if create else "rb")
