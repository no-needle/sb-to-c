"""Manage only the migration assistant's Windows generic credentials."""
import ctypes as c
from ctypes import wintypes as w
import hashlib


class Credential(c.Structure):
    _fields_ = [
        ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
        ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
        ("CredentialBlobSize", w.DWORD), ("CredentialBlob", c.c_void_p),
        ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
        ("Attributes", c.c_void_p), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR),
    ]


def target(user):
    return "SBMigrate/ShadowBot/" + hashlib.sha256(user.encode()).hexdigest()


def save(user, password):
    api = c.WinDLL("Advapi32", use_last_error=True)
    write = api.CredWriteW
    write.argtypes = [c.POINTER(Credential), w.DWORD]
    write.restype = w.BOOL
    blob = c.create_unicode_buffer(password)
    try:
        cred = Credential(Type=1, TargetName=target(user), UserName=user,
                          CredentialBlobSize=c.sizeof(blob) - c.sizeof(c.c_wchar),
                          CredentialBlob=c.addressof(blob), Persist=2)
        if not write(c.byref(cred), 0):
            raise OSError("Windows 凭据管理器保存失败，错误码 %d" % c.get_last_error())
    finally:
        c.memset(c.addressof(blob), 0, c.sizeof(blob))


def remove(user):
    api = c.WinDLL("Advapi32", use_last_error=True)
    delete = api.CredDeleteW
    delete.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD]
    delete.restype = w.BOOL
    if not delete(target(user), 1, 0) and c.get_last_error() != 1168:
        raise OSError("Windows 凭据管理器删除失败，错误码 %d" % c.get_last_error())


def _read_blob(user):
    api = c.WinDLL("Advapi32", use_last_error=True)
    read = api.CredReadW
    read.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(c.POINTER(Credential))]
    read.restype = w.BOOL
    pointer = c.POINTER(Credential)()
    if not read(target(user), 1, 0, c.byref(pointer)):
        error = c.get_last_error()
        if error == 1168:
            return None
        raise OSError("Windows 凭据管理器读取失败，错误码 %d" % error)
    try:
        credential = pointer.contents
        if not credential.CredentialBlobSize or not credential.CredentialBlob:
            return b""
        return c.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
    finally:
        free = api.CredFree
        free.argtypes = [c.c_void_p]
        free.restype = None
        free(c.cast(pointer, c.c_void_p))


def has(user):
    """Return whether a non-empty password is stored for this target account."""
    blob = _read_blob(user)
    return bool(blob)


def load(user):
    """Return this account's stored password, or None. Never logs its value."""
    blob = _read_blob(user)
    if not blob:
        return None
    try:
        return blob.decode("utf-16le")
    except UnicodeDecodeError:
        raise OSError("Windows 凭据管理器中的密码格式无效") from None
