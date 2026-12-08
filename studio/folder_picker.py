"""Windows Explorer folder dialog for the local desktop service."""

import ctypes
import os
from ctypes import wintypes
from uuid import UUID


HRESULT = ctypes.c_long
CLSID_FILE_OPEN_DIALOG = UUID("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7")
IID_FILE_OPEN_DIALOG = UUID("d57c7288-d4ad-4768-be02-9d969532d960")
IID_SHELL_ITEM = UUID("43826d1e-e718-42ee-bc55-a1e261c37bfe")
FOLDERID_COMPUTER = UUID("0ac0837c-bbf8-452a-850d-79d08e667ca7")
FOS_OPTIONS = 0x8 | 0x20 | 0x40 | 0x800  # no CWD change, folders, filesystem only, existing path
SIGDN_FILESYSPATH = 0x80058000
CANCELLED = 0x800704C7


def _check(result):
    if result < 0:
        raise OSError(f"Windows folder dialog HRESULT 0x{result & 0xffffffff:08x}")


def _call(interface, slot, result_type, signature, *args):
    vtable = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    method = ctypes.WINFUNCTYPE(result_type, ctypes.c_void_p, *signature)(vtable[slot])
    return method(interface, *args)


def _show_all_drives(dialog):
    shell = ctypes.WinDLL("shell32")
    make_item = shell.SHGetKnownFolderItem
    make_item.restype = HRESULT
    make_item.argtypes = (
        ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    )
    iid = ctypes.create_string_buffer(IID_SHELL_ITEM.bytes_le)
    item = ctypes.c_void_p()
    computer_id = ctypes.create_string_buffer(FOLDERID_COMPUTER.bytes_le)
    _check(make_item(computer_id, 0, None, iid, ctypes.byref(item)))
    try:
        _check(_call(dialog, 12, HRESULT, (ctypes.c_void_p,), item))
    finally:
        _call(item, 2, wintypes.ULONG, ())


def pick_folder():
    if os.name != "nt":
        raise NotImplementedError
    ole = ctypes.OleDLL("ole32")
    # OleDLL automatically raises for HRESULT failures. Raw HRESULTs are needed
    # for IFileDialog::Show so cancellation can be distinguished from failure.
    ole.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    ole.CoCreateInstance.argtypes = (
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
    )
    ole.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    ole.CoTaskMemFree.restype = None
    ole.CoUninitialize.argtypes = ()
    ole.CoUninitialize.restype = None
    ole.CoInitializeEx(None, 2)  # STA; the FastAPI sync worker pumps the modal dialog.
    dialog = ctypes.c_void_p()
    item = ctypes.c_void_p()
    name = ctypes.c_void_p()
    try:
        clsid = ctypes.create_string_buffer(CLSID_FILE_OPEN_DIALOG.bytes_le)
        iid = ctypes.create_string_buffer(IID_FILE_OPEN_DIALOG.bytes_le)
        ole.CoCreateInstance(clsid, None, 1, iid, ctypes.byref(dialog))  # CLSCTX_INPROC_SERVER
        # IFileDialog vtable slots from the Windows SDK.
        _check(_call(dialog, 9, HRESULT, (wintypes.DWORD,), FOS_OPTIONS))
        _check(_call(dialog, 17, HRESULT, (wintypes.LPCWSTR,), "选择 SafeDesk 素材库位置"))
        _check(_call(dialog, 18, HRESULT, (wintypes.LPCWSTR,), "选择此文件夹"))
        _show_all_drives(dialog)
        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.argtypes = ()
        user32.GetForegroundWindow.restype = wintypes.HWND
        result = _call(dialog, 3, HRESULT, (wintypes.HWND,), user32.GetForegroundWindow())
        if (result & 0xffffffff) == CANCELLED:
            return None
        _check(result)
        _check(_call(dialog, 20, HRESULT, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(item)))
        # IShellItem::GetDisplayName returns a CoTaskMem-allocated path.
        _check(_call(item, 5, HRESULT, (wintypes.UINT, ctypes.POINTER(ctypes.c_void_p)),
                     SIGDN_FILESYSPATH, ctypes.byref(name)))
        return ctypes.wstring_at(name.value)
    finally:
        if name:
            ole.CoTaskMemFree(name)
        if item:
            _call(item, 2, wintypes.ULONG, ())
        if dialog:
            _call(dialog, 2, wintypes.ULONG, ())
        ole.CoUninitialize()
