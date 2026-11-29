"""API keys for AI providers.

A key is kept only in the operating system's own credential store, under "ApiMan AI" and the provider's id:
the macOS Keychain (through `security`), Windows Credential Manager (the Cred* API), or the Secret Service on Linux
(through `secret-tool`). Git's credential helper, which keeps GitHub and GitLab sign-ins (hosting.py), was not used
here: it stores one sign-in per web host, needs git installed and a helper configured, and would mix AI keys into
git's own credentials; these keys aren't git's.

A key never goes into a file of ApiMan's or the data folder, never onto a command line (other programs can read
those), never back to the page, and never into a log or an error: get() is called for the one request that needs it.
A key can also come from the environment (ANTHROPIC_API_KEY, OPENAI_API_KEY…): the stored one wins.
"""
import os
import re
import shutil
import subprocess
import sys

from .settings import KINDS

SERVICE = "ApiMan AI"
KEY_RE = re.compile(r"[\x21-\x7e]{8,4096}")  # printable, no spaces: every provider's keys are
TIMEOUT = 15


class Unavailable(Exception):
    """This computer has no credential store ApiMan can use; the message says what to do instead."""


def _run(argv, stdin=None):
    try:
        return subprocess.run(argv, input=stdin, capture_output=True, timeout=TIMEOUT)
    except FileNotFoundError:
        raise Unavailable(f"{argv[0]} isn't on this computer.") from None
    except subprocess.TimeoutExpired:
        raise Unavailable("The credential store didn't answer (it may be waiting to be unlocked).") from None


class MacKeychain:
    """The login keychain, through /usr/bin/security. The key is written through security's own command prompt
    (`security -i`, commands on stdin) as hex, so it is never on a command line and needs no quoting."""
    name = "the macOS Keychain"

    def set(self, account, key):
        cmd = f'add-generic-password -U -a "{account}" -s "{SERVICE}" -l "{SERVICE} ({account})" -X {key.encode().hex()}\n'
        r = _run(["/usr/bin/security", "-i"], cmd.encode())
        if r.returncode != 0 or self.get(account) != key:
            raise Unavailable("The Keychain didn't keep the key (is the login keychain locked?).")

    def get(self, account):
        r = _run(["/usr/bin/security", "find-generic-password", "-a", account, "-s", SERVICE, "-w"])
        if r.returncode != 0:
            return None
        return r.stdout.decode("utf-8", "replace").rstrip("\n") or None

    def delete(self, account):
        _run(["/usr/bin/security", "delete-generic-password", "-a", account, "-s", SERVICE])


class WindowsCredentials:
    """Windows Credential Manager (a generic credential per provider), through advapi32: nothing on a command line."""
    name = "Windows Credential Manager"

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                        ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]
        self.ctypes, self.CREDENTIAL = ctypes, CREDENTIAL
        self.api = ctypes.WinDLL("advapi32", use_last_error=True)
        self.api.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
        self.api.CredWriteW.restype = wintypes.BOOL
        self.api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
        self.api.CredReadW.restype = wintypes.BOOL
        self.api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self.api.CredDeleteW.restype = wintypes.BOOL
        self.api.CredFree.argtypes = [ctypes.c_void_p]

    def _target(self, account):
        return f"{SERVICE}/{account}"

    def set(self, account, key):
        ctypes = self.ctypes
        blob = key.encode("utf-8")
        buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = self.CREDENTIAL(Type=1, TargetName=self._target(account), CredentialBlobSize=len(blob), CredentialBlob=buf, Persist=2, UserName=account)  # generic, this machine
        if not self.api.CredWriteW(ctypes.byref(cred), 0):
            raise Unavailable(f"Windows Credential Manager didn't keep the key (error {ctypes.get_last_error()}).")

    def get(self, account):
        ctypes = self.ctypes
        p = ctypes.POINTER(self.CREDENTIAL)()
        if not self.api.CredReadW(self._target(account), 1, 0, ctypes.byref(p)):
            return None
        try:
            c = p.contents
            return bytes(c.CredentialBlob[:c.CredentialBlobSize]).decode("utf-8", "replace") or None
        finally:
            self.api.CredFree(p)

    def delete(self, account):
        self.api.CredDeleteW(self._target(account), 1, 0)


class SecretService:
    """GNOME Keyring / KWallet through `secret-tool` (libsecret), which reads the secret from its input."""
    name = "the system keyring"

    def __init__(self):
        if not shutil.which("secret-tool"):
            raise Unavailable("No system keyring tool here (install libsecret's secret-tool), so ApiMan can't keep a key on this computer. "
                              "Set the provider's environment variable instead (for example ANTHROPIC_API_KEY) before starting ApiMan.")

    def set(self, account, key):
        r = _run(["secret-tool", "store", "--label", f"{SERVICE} ({account})", "service", SERVICE, "account", account], key.encode())
        if r.returncode != 0 or self.get(account) != key:
            raise Unavailable("The system keyring didn't keep the key (no keyring is running, or it is locked). "
                              "Set the provider's environment variable instead before starting ApiMan.")

    def get(self, account):
        r = _run(["secret-tool", "lookup", "service", SERVICE, "account", account])
        return (r.stdout.decode("utf-8", "replace").rstrip("\n") or None) if r.returncode == 0 else None

    def delete(self, account):
        _run(["secret-tool", "clear", "service", SERVICE, "account", account])


STORE = None  # the store in use; tests put an in-memory one here


def store():
    global STORE
    if STORE is None:
        STORE = MacKeychain() if sys.platform == "darwin" else WindowsCredentials() if sys.platform == "win32" else SecretService()
    return STORE


def check(key):
    key = key.strip() if isinstance(key, str) else ""
    if not KEY_RE.fullmatch(key):
        raise ValueError("That doesn't look like an API key: paste the key as the provider shows it, with no spaces.")
    return key


def set_key(provider_id, key):
    store().set(provider_id, check(key))


def delete_key(provider_id):
    try:
        store().delete(provider_id)
    except Unavailable:
        pass


def _stored(provider_id):
    try:
        return store().get(provider_id)
    except Unavailable:
        return None


def get(provider):
    """(key or None, where it came from: "keychain", "environment" or None) for a configured provider."""
    key = _stored(provider["id"])
    if key:
        return key, "keychain"
    for name in KINDS[provider["kind"]]["env"]:
        if os.environ.get(name, "").strip():
            return os.environ[name].strip(), "environment"
    return None, None


def state(provider):
    """What the page may know about a provider's key: whether there is one and where it is kept. Never the key."""
    key, source = get(provider)
    return {"hasKey": bool(key), "keySource": source}
