"""One read-only fixture check. The host supplies a pinned directory, never a command."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

CHECK = "utf8-json-object-v1"
LIMIT = 1024 * 1024
INVALID = 10
UNVERIFIED = 11

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD


def _open_windows(path, share, flags=0):
    """Open the named object itself, never a link target. Omitted sharing is denied to others until closed."""
    handle = kernel.CreateFileW(path, 0x80000000, share, None, 3,  # GENERIC_READ, OPEN_EXISTING
                                flags | 0x00200000, None)  # FILE_FLAG_OPEN_REPARSE_POINT
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    try:
        if os.fstat(fd).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("unsupported input")
        buffer = ctypes.create_unicode_buffer(32768)
        size = kernel.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
        if not 0 < size < len(buffer):
            raise OSError("this volume cannot pin the input")
        return fd, buffer.value
    except BaseException:
        os.close(fd)
        raise


def _windows_path(directory):
    """Only a directory on a drive. Other forms can name a device, a pipe or one directory in two ways."""
    path = os.fspath(directory)
    if not path or "\0" in path:
        raise ValueError("unsupported input")  # Empty means the current directory, and ctypes would cut at a null.
    path = os.path.abspath(path)
    if not re.fullmatch(r"[A-Za-z]:\\[^:]*", path):
        raise ValueError("unsupported input")
    return path


def _open_windows_directory(directory):
    path = "\\\\?\\" + _windows_path(directory)  # Lifts the 260 character limit.
    # FILE_SHARE_READ | FILE_SHARE_WRITE: others may use the directory, not rename or delete it.
    fd, final = _open_windows(path, 3, 0x02000000)  # FILE_FLAG_BACKUP_SEMANTICS
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise ValueError("unsupported input")
        return fd, final
    except BaseException:
        os.close(fd)
        raise


def _open_windows_input(final):
    # There is no dir_fd. The opened file must still be this exact entry of the pinned directory.
    expected = os.path.join(final, "manifest.json")
    fd, actual = _open_windows(expected, 1)  # FILE_SHARE_READ: no writer, rename or delete while reading.
    if actual != expected:
        os.close(fd)
        raise ValueError("unstable input")
    return fd


def snapshot(directory):
    # The host owns the parent directories. Neither the final directory nor the
    # input file may redirect the check to another project.
    windows = os.name == "nt"
    if windows:
        root, final = _open_windows_directory(directory)
    elif hasattr(os, "O_DIRECTORY"):
        root = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    else:
        raise OSError("this platform cannot pin the input")
    try:
        fd = (_open_windows_input(final) if windows else
              os.open("manifest.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root))
        try:
            with os.fdopen(fd, "rb", closefd=False) as source:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
                    raise ValueError("unsupported input")
                data = source.read(LIMIT + 1)
                if len(data) != info.st_size:
                    raise ValueError("unstable input")
                return CHECK + ":" + hashlib.sha256(data).hexdigest(), data
        finally:
            os.close(fd)
    finally:
        os.close(root)


def target(directory):
    try:
        return snapshot(directory)[0]
    except (OSError, ValueError):
        return None


def check(directory, expected):
    try:
        actual, data = snapshot(directory)
    except (OSError, ValueError):
        return UNVERIFIED
    if actual != expected:
        return UNVERIFIED

    def reject_constant(value):
        raise json.JSONDecodeError("non-JSON constant", value, 0)

    try:
        result = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return INVALID
    except (RecursionError, ValueError):
        # Parser limits are insufficient evidence of invalid JSON.
        return UNVERIFIED
    return 0 if isinstance(result, dict) else INVALID


if __name__ == "__main__":
    sys.exit(check(Path(sys.argv[1]), sys.argv[2]))
