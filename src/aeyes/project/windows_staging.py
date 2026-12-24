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


def _mkdir(path: Path, *, shared: bool) -> None:
    # Protected DACL, owner rights only, inherited by child directories and files.
    descriptor = wt.LPVOID()
    if not _convert("D:P(A;OICI;FA;;;OW)", 1, ct.byref(descriptor), None):
        raise ct.WinError(ct.get_last_error())
    try:
        attrs = _SecurityAttributes(ct.sizeof(_SecurityAttributes), descriptor, False)
        if not _create_directory(str(path), ct.byref(attrs)):
            error = ct.get_last_error()
            if error != 183 or not shared:
                raise ct.WinError(error)
    finally:
        _free(descriptor)


def _open(path: Path, access: int, disposition: int, *, directory: bool, share: int = _SHARE_READ) -> int:
    flags = _OPEN_REPARSE_POINT | (_BACKUP_SEMANTICS if directory else 0)
    handle = _create_file(str(path), access, share, None, disposition, flags, None)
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
def pin_directory(path: Path, *, create: bool, shared: bool, managed: bool = False) -> Iterator[None]:
    if not path.name:
        flags = wt.DWORD()
        if not _volume(str(path), None, 0, None, None, ct.byref(flags), None, 0):
            raise ct.WinError(ct.get_last_error())
        if not flags.value & 8:  # FILE_PERSISTENT_ACLS
            raise ValueError("staging requires persistent access control")
    if create:
        _mkdir(path, shared=shared)
    # FILE_READ_ATTRIBUTES, with neither delete nor write sharing.
    handle = _open(path, 0x20080 if managed else 0x80, _OPEN_EXISTING, directory=True)
    try:
        if managed:
            _require_private_directory(handle)
        yield
    finally:
        _close(handle)


def open_payload(path: Path, *, create: bool) -> BinaryIO:
    handle = _open(
        path, 0x40000000 if create else 0x80000000,  # GENERIC_WRITE / GENERIC_READ
        _CREATE_NEW if create else _OPEN_EXISTING, directory=False,
    )
    return _stream(handle, os.O_WRONLY if create else os.O_RDONLY, "wb" if create else "rb")


def _stream(handle: int, flags: int, mode: str) -> BinaryIO:
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | flags)
    except BaseException:
        _close(handle)
        raise
    return os.fdopen(fd, mode)


def require_local_ntfs(attempt: Path) -> None:
    drive_type = _kernel.GetDriveTypeW
    drive_type.argtypes = [wt.LPCWSTR]
    filesystem = ct.create_unicode_buffer(64)
    if not _volume(attempt.anchor, None, 0, None, None, None, filesystem, len(filesystem)):
        raise ct.WinError(ct.get_last_error())
    if drive_type(attempt.anchor) != 3 or filesystem.value != "NTFS":
        raise OSError("operation requires a local fixed NTFS drive")


def publication_candidate(attempt: Path) -> BinaryIO:
    """Hold a new private file against writes and deletion through the final reopen."""
    require_local_ntfs(attempt)
    # GENERIC_READ | GENERIC_WRITE | DELETE (required for FileRenameInfo).
    handle = _open(attempt / "publish.tmp", 0xC0010000, _CREATE_NEW, directory=False)
    return _stream(handle, os.O_RDWR, "w+b")


def rename_exclusive(candidate: BinaryIO, destination: Path) -> None:
    """Rename the open file by handle. ReplaceIfExists is FALSE even under contention."""
    class RenameInfo(ct.Structure):
        _fields_ = [
            ("flags", wt.DWORD), ("root", wt.HANDLE),
            ("length", wt.DWORD), ("name", wt.WCHAR * 1),
        ]

    name = str(destination).encode("utf-16-le")
    buffer = ct.create_string_buffer(ct.sizeof(RenameInfo) + len(name))
    info = RenameInfo.from_buffer(buffer)  # Zero flags and NULL root for an absolute name.
    info.length = len(name)
    ct.memmove(ct.addressof(buffer) + RenameInfo.name.offset, name, len(name))
    set_info = _kernel.SetFileInformationByHandle
    set_info.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
    if not set_info(msvcrt.get_osfhandle(candidate.fileno()), 3, buffer, ct.sizeof(buffer)):
        raise ct.WinError(ct.get_last_error())


def reopen_published(path: Path) -> BinaryIO:
    # Share the publishing handle's existing write/delete access. That handle
    # continues to deny any new writer or deletion until the checkpoint commits.
    handle = _open(path, 0x80000000, _OPEN_EXISTING, directory=False, share=7)
    return _stream(handle, os.O_RDONLY, "rb")


def open_cleanup_payload(attempt: Path, name: str = "payload.tmp") -> BinaryIO:
    """Request DELETE without setting a disposition. Deny write and delete sharing."""
    require_local_ntfs(attempt)
    handle = _open(
        attempt / name, 0x80010000, _OPEN_EXISTING, directory=False, share=0,
    )
    return _stream(handle, os.O_RDONLY, "rb")


def check_payload_streams(payload: BinaryIO) -> None:
    # FileStreamInfo. A single unnamed data stream, no additional content to destroy.
    handle = msvcrt.get_osfhandle(payload.fileno())
    buffer = ct.create_string_buffer(65536)
    if not _attributes(handle, 7, buffer, ct.sizeof(buffer)):
        raise ct.WinError(ct.get_last_error())
    name = "::$DATA".encode("utf-16-le")
    if (
        int.from_bytes(buffer[:4], "little") != 0
        or int.from_bytes(buffer[4:8], "little") != len(name)
        or buffer[24:24 + len(name)] != name
    ):
        raise ValueError("unrecognized staging data stream")


def delete_payload(payload: BinaryIO) -> None:
    """Unlink this open NTFS file only. No name-based fallback or delete on open."""
    check_payload_streams(payload)
    set_info = _kernel.SetFileInformationByHandle
    set_info.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
    flags = wt.DWORD(1 | 2)  # FileDispositionInfoEx, DELETE | POSIX_SEMANTICS
    if not set_info(msvcrt.get_osfhandle(payload.fileno()), 21, ct.byref(flags), ct.sizeof(flags)):
        raise ct.WinError(ct.get_last_error())


def _require_private_directory(handle: int) -> None:
    """Accept only a protected owner-rights DACL on the pinned managed directory."""
    get_security = _security.GetSecurityInfo
    get_security.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD] + [wt.LPVOID] * 5
    get_security.restype = wt.DWORD
    owner = wt.LPVOID()
    descriptor = wt.LPVOID()
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    error = get_security(handle, 1, 5, ct.byref(owner), None, None, None, ct.byref(descriptor))
    if error:
        raise ct.WinError(error)
    try:
        token_info = _security.GetTokenInformation
        token_info.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD, wt.LPVOID]
        buffer = ct.create_string_buffer(256)
        used = wt.DWORD()
        # Windows 11 current process token pseudo-handle, TokenOwner.
        if not token_info(-4, 4, buffer, ct.sizeof(buffer), ct.byref(used)):
            raise ct.WinError(ct.get_last_error())
        equal = _security.EqualSid
        equal.argtypes = [wt.LPVOID, wt.LPVOID]
        if not owner or not equal(owner, wt.LPVOID.from_buffer(buffer)):
            raise PermissionError("managed directory owner differs from the process token")
        stringify = _security.ConvertSecurityDescriptorToStringSecurityDescriptorW
        stringify.argtypes = [wt.LPVOID, wt.DWORD, wt.DWORD, wt.LPVOID, wt.LPVOID]
        text = wt.LPWSTR()
        if not stringify(descriptor, 1, 4, ct.byref(text), None):
            raise ct.WinError(ct.get_last_error())
        try:
            # Windows versions may render the OWNER RIGHTS SID numerically.
            if text.value.replace("S-1-3-4", "OW") not in (
                "D:P(A;OICI;FA;;;OW)", "D:PAI(A;OICI;FA;;;OW)",
            ):
                raise PermissionError("managed directory lacks the protected owner-only DACL")
        finally:
            _free(text)
    finally:
        _free(descriptor)
