"""Read the connected Windows WLAN profile in memory. Never log its key."""
from dataclasses import dataclass
import ctypes as C
from ctypes import wintypes as W
import sys
import xml.etree.ElementTree as ET


@dataclass
class WifiProfile:
    ssid: str
    password: str
    ipv4: str = ''


def interface_ipv4(guid_bytes):
    """Resolve the actual WLAN interface, bypassing VPN default routes."""
    import uuid
    import subprocess
    import ipaddress
    guid = '{' + str(uuid.UUID(bytes_le=guid_bytes)) + '}'
    script = ("$ErrorActionPreference='Stop'; $a=Get-NetAdapter -IncludeHidden | "
              "Where-Object { $_.InterfaceGuid -eq '" + guid + "' }; "
              "Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $a.ifIndex | "
              "Where-Object { $_.AddressState -eq 'Preferred' } | "
              "Select-Object -ExpandProperty IPAddress")
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, timeout=15,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    for line in result.stdout.splitlines():
        try:
            address = ipaddress.IPv4Address(line.strip())
        except ValueError:
            continue
        if not address.is_link_local and not address.is_loopback:
            return str(address)
    raise RuntimeError('Cannot find the Wi-Fi IPv4 address. Enter Laptop IPv4 in Settings.')


class GUID(C.Structure):
    _fields_ = [('Data1', W.DWORD), ('Data2', W.WORD), ('Data3', W.WORD), ('Data4', C.c_ubyte * 8)]


class Interface(C.Structure):
    _fields_ = [('guid', GUID), ('description', W.WCHAR * 256), ('state', C.c_int)]


class Connection(C.Structure):
    # Only the initial fields are needed; WlanQueryInterface allocates the full structure.
    _fields_ = [('state', C.c_int), ('mode', C.c_int), ('profile', W.WCHAR * 256)]


def current_wifi():
    if sys.platform != 'win32':
        raise RuntimeError('Automatic Wi-Fi profile access is supported on Windows.')
    wlan = C.WinDLL('wlanapi.dll')
    wlan.WlanOpenHandle.argtypes = [W.DWORD, W.LPVOID, C.POINTER(W.DWORD), C.POINTER(W.HANDLE)]
    wlan.WlanEnumInterfaces.argtypes = [W.HANDLE, W.LPVOID, C.POINTER(C.c_void_p)]
    wlan.WlanQueryInterface.argtypes = [W.HANDLE, C.POINTER(GUID), C.c_int, W.LPVOID,
                                      C.POINTER(W.DWORD), C.POINTER(C.c_void_p), C.POINTER(C.c_int)]
    wlan.WlanGetProfile.argtypes = [W.HANDLE, C.POINTER(GUID), W.LPCWSTR, W.LPVOID,
                                   C.POINTER(C.c_void_p), C.POINTER(W.DWORD), C.POINTER(W.DWORD)]
    wlan.WlanFreeMemory.argtypes = [C.c_void_p]
    wlan.WlanCloseHandle.argtypes = [W.HANDLE, W.LPVOID]
    handle, version = W.HANDLE(), W.DWORD()
    interfaces, connection, xml = C.c_void_p(), C.c_void_p(), C.c_void_p()
    if wlan.WlanOpenHandle(2, None, C.byref(version), C.byref(handle)):
        raise RuntimeError('Cannot open the Windows Wi-Fi service.')
    try:
        if wlan.WlanEnumInterfaces(handle, None, C.byref(interfaces)):
            raise RuntimeError('Cannot list Wi-Fi interfaces.')
        count = C.cast(interfaces, C.POINTER(W.DWORD))[0]
        # Two DWORDs precede the flexible array of WLAN_INTERFACE_INFO.
        items = C.cast(interfaces.value + 2 * C.sizeof(W.DWORD), C.POINTER(Interface))
        connected = next((items[i] for i in range(count) if items[i].state == 1), None)
        if connected is None:
            raise RuntimeError('Connect the laptop to Wi-Fi, or enter ESP Wi-Fi details in Settings.')
        size, opcode = W.DWORD(), C.c_int()
        result = wlan.WlanQueryInterface(handle, C.byref(connected.guid), 7, None,
                                        C.byref(size), C.byref(connection), C.byref(opcode))
        if result:
            raise RuntimeError(f'Cannot read the connected Wi-Fi profile (Windows error {result}).')
        profile_name = C.cast(connection, C.POINTER(Connection)).contents.profile
        flags, access = W.DWORD(4), W.DWORD()  # WLAN_PROFILE_GET_PLAINTEXT_KEY
        result = wlan.WlanGetProfile(handle, C.byref(connected.guid), profile_name, None,
                                    C.byref(xml), C.byref(flags), C.byref(access))
        if result:
            raise RuntimeError('Windows did not allow access to the Wi-Fi key. Enter it in Settings.')
        root = ET.fromstring(C.wstring_at(xml))
        ns = {'w': 'http://www.microsoft.com/networking/WLAN/profile/v1'}
        ssid = root.findtext('w:SSIDConfig/w:SSID/w:name', namespaces=ns) or profile_name
        key = root.findtext('w:MSM/w:security/w:sharedKey/w:keyMaterial', namespaces=ns) or ''
        protected = root.findtext('w:MSM/w:security/w:sharedKey/w:protected', namespaces=ns)
        auth = root.findtext('w:MSM/w:security/w:authEncryption/w:authentication', namespaces=ns)
        if protected == 'true' or (not key and auth not in ('open', None)):
            raise RuntimeError('This Wi-Fi profile needs manual credentials in Settings.')
        return WifiProfile(ssid, key, interface_ipv4(bytes(connected.guid)))
    finally:
        for pointer in (xml, connection, interfaces):
            if pointer:
                wlan.WlanFreeMemory(pointer)
        wlan.WlanCloseHandle(handle, None)
