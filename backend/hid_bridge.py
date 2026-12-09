"""HID-Inventar und HID-/Eingabe-Emulation fuer den Infliction Lab Mode.

Zwei getrennte Ebenen:

* ``list_devices()`` enumeriert echte HID-Schnittstellen ueber SetupAPI und
  liest VID/PID, Produktname, Usage-Page/Usage und Reportlaengen.  Das ist
  reine Introspektion.
* ``HidEmulator`` erzeugt Eingaben.  ``backend='device'`` schreibt echte
  HID-Output-/Feature-Reports an ein ausgewaehltes Geraet (z.B. einen
  angeschlossenen Arduino mit HID-Firmware).  ``backend='sendinput'`` nutzt
  die Windows-Eingabepipeline und ist der Fallback ohne externe Hardware.

Die Emulation ist absichtlich nicht in den read-only REA-Pfad eingebaut und
wird nur mit einer Lab-Session und ``allow_input`` freigeschaltet.
"""
from __future__ import annotations

import ctypes
import struct
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

MAX_REPORT_BYTES = 1024
MAX_TEXT = 512
MAX_STEPS = 240


class HidError(RuntimeError):
    """Kontrollierte Ablehnung einer HID-Aktion."""


if ctypes.sizeof(ctypes.c_void_p) == 8:
    ULONG_PTR = ctypes.c_uint64
else:  # pragma: no cover - 32-bit fallback
    ULONG_PTR = ctypes.c_uint32


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


GUID_DEVINTERFACE_HID = GUID(
    0x4D1E55B2, 0xF16F, 0x11CF,
    (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30),
)

DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
GENERIC_WRITE = 0x40000000
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ULONG_PTR),
    ]


class SP_DEVICE_INTERFACE_DETAIL_DATA_W(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("DevicePath", wintypes.WCHAR * 1),
    ]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.ULONG),
        ("VendorID", wintypes.USHORT),
        ("ProductID", wintypes.USHORT),
        ("VersionNumber", wintypes.USHORT),
    ]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT),
        ("UsagePage", wintypes.USHORT),
        ("InputReportByteLength", wintypes.USHORT),
        ("OutputReportByteLength", wintypes.USHORT),
        ("FeatureReportByteLength", wintypes.USHORT),
        ("Reserved", wintypes.USHORT * 17),
        ("NumberLinkCollectionNodes", wintypes.USHORT),
        ("NumberInputButtonCaps", wintypes.USHORT),
        ("NumberInputValueCaps", wintypes.USHORT),
        ("NumberInputDataIndices", wintypes.USHORT),
        ("NumberOutputButtonCaps", wintypes.USHORT),
        ("NumberOutputValueCaps", wintypes.USHORT),
        ("NumberOutputDataIndices", wintypes.USHORT),
        ("NumberFeatureButtonCaps", wintypes.USHORT),
        ("NumberFeatureValueCaps", wintypes.USHORT),
        ("NumberFeatureDataIndices", wintypes.USHORT),
    ]


def _load_dlls():
    if not hasattr(ctypes, "WinDLL"):
        raise HidError("HID ist nur unter Windows verfuegbar.")
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    hid = ctypes.WinDLL("hid", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    return setupapi, hid, kernel32, user32


def _configure() -> tuple[Any, Any, Any, Any]:
    setupapi, hid, kernel32, user32 = _load_dlls()
    setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD,
    ]
    setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID),
        wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
    ]
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
        ctypes.POINTER(SP_DEVICE_INTERFACE_DETAIL_DATA_W), wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
    hid.HidD_GetAttributes.argtypes = [wintypes.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
    hid.HidD_GetProductString.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.ULONG]
    hid.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return setupapi, hid, kernel32, user32


@dataclass
class HidDevice:
    path: str
    vendor_id: int = 0
    product_id: int = 0
    version: int = 0
    product: str = ""
    usage_page: int = 0
    usage: int = 0
    input_report_length: int = 0
    output_report_length: int = 0
    feature_report_length: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "vid": f"0x{self.vendor_id:04X}",
            "pid": f"0x{self.product_id:04X}",
            "version": f"0x{self.version:04X}",
            "product": self.product,
            "usage_page": f"0x{self.usage_page:04X}",
            "usage": f"0x{self.usage:04X}",
            "usage_name": _usage_name(self.usage_page, self.usage),
            "input_report_length": self.input_report_length,
            "output_report_length": self.output_report_length,
            "feature_report_length": self.feature_report_length,
        }


_USAGE_NAMES = {
    (0x01, 0x02): "mouse",
    (0x01, 0x06): "keyboard",
    (0x01, 0x07): "keypad",
    (0x01, 0x04): "joystick",
    (0x01, 0x05): "gamepad",
    (0x0C, 0x01): "consumer-control",
}


def _usage_name(page: int, usage: int) -> str:
    return _USAGE_NAMES.get((page, usage), "unknown")


def list_devices() -> list[dict[str, Any]]:
    setupapi, hid, kernel32, _user32 = _configure()
    devices: list[HidDevice] = []
    info = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(GUID_DEVINTERFACE_HID), None, None,
        DIGCF_PRESENT | DIGCF_DEVICEINTERFACE,
    )
    if info == INVALID_HANDLE_VALUE:
        raise HidError(f"SetupDiGetClassDevs fehlgeschlagen (Err {ctypes.get_last_error()})")
    try:
        index = 0
        while True:
            interface = SP_DEVICE_INTERFACE_DATA()
            interface.cbSize = ctypes.sizeof(interface)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                info, None, ctypes.byref(GUID_DEVINTERFACE_HID), index,
                ctypes.byref(interface),
            ):
                break
            index += 1
            needed = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                info, ctypes.byref(interface), None, 0, ctypes.byref(needed), None,
            )
            if needed.value <= 0:
                continue
            raw = ctypes.create_string_buffer(needed.value)
            detail = ctypes.cast(raw, ctypes.POINTER(SP_DEVICE_INTERFACE_DETAIL_DATA_W))
            detail.contents.cbSize = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                info, ctypes.byref(interface), detail, needed.value,
                ctypes.byref(needed), None,
            ):
                continue
            path = ctypes.wstring_at(ctypes.addressof(raw) + ctypes.sizeof(wintypes.DWORD))
            devices.append(_identify(kernel32, hid, path))
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(info)
    return [device.as_dict() for device in devices]


def _open_path(kernel32: Any, path: str, access: int = GENERIC_READ | GENERIC_WRITE) -> Any:
    handle = kernel32.CreateFileW(
        path, access, FILE_SHARE_READ | FILE_SHARE_WRITE, None,
        OPEN_EXISTING, 0, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise HidError(f"HID-Geraet konnte nicht geoeffnet werden (Err {ctypes.get_last_error()}).")
    return handle


def _identify(kernel32: Any, hid: Any, path: str) -> HidDevice:
    device = HidDevice(path=path)
    try:
        handle = _open_path(kernel32, path, GENERIC_READ | GENERIC_WRITE)
    except HidError:
        try:
            handle = _open_path(kernel32, path, 0)
        except HidError:
            return device
    try:
        attributes = HIDD_ATTRIBUTES()
        attributes.Size = ctypes.sizeof(attributes)
        if hid.HidD_GetAttributes(handle, ctypes.byref(attributes)):
            device.vendor_id = int(attributes.VendorID)
            device.product_id = int(attributes.ProductID)
            device.version = int(attributes.VersionNumber)
        buffer = ctypes.create_unicode_buffer(256)
        if hid.HidD_GetProductString(handle, buffer, ctypes.sizeof(buffer)):
            device.product = buffer.value
        preparsed = ctypes.c_void_p()
        if hid.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
            try:
                caps = HIDP_CAPS()
                if hid.HidP_GetCaps(preparsed, ctypes.byref(caps)) == 0x00110000:
                    device.usage = int(caps.Usage)
                    device.usage_page = int(caps.UsagePage)
                    device.input_report_length = int(caps.InputReportByteLength)
                    device.output_report_length = int(caps.OutputReportByteLength)
                    device.feature_report_length = int(caps.FeatureReportByteLength)
            finally:
                hid.HidD_FreePreparsedData(preparsed)
    finally:
        kernel32.CloseHandle(handle)
    return device


# ---------------------------------------------------------------------------
# HID-Report-Erzeugung
# ---------------------------------------------------------------------------

MOUSE_USAGE = {
    "left": 0x01, "right": 0x02, "middle": 0x04,
    "back": 0x08, "forward": 0x10,
}

KEY_USAGE = {
    "a": 0x04, "b": 0x05, "c": 0x06, "d": 0x07, "e": 0x08, "f": 0x09,
    "g": 0x0A, "h": 0x0B, "i": 0x0C, "j": 0x0D, "k": 0x0E, "l": 0x0F,
    "m": 0x10, "n": 0x11, "o": 0x12, "p": 0x13, "q": 0x14, "r": 0x15,
    "s": 0x16, "t": 0x17, "u": 0x18, "v": 0x19, "w": 0x1A, "x": 0x1B,
    "y": 0x1C, "z": 0x1D,
    "1": 0x1E, "2": 0x1F, "3": 0x20, "4": 0x21, "5": 0x22, "6": 0x23,
    "7": 0x24, "8": 0x25, "9": 0x26, "0": 0x27,
    "enter": 0x28, "return": 0x28, "esc": 0x29, "escape": 0x29,
    "backspace": 0x2A, "tab": 0x2B, "space": 0x2C, " ": 0x2C,
    "-": 0x2D, "=": 0x2E, "[": 0x2F, "]": 0x30, "\\": 0x31,
    ";": 0x33, "'": 0x34, "`": 0x35, ",": 0x36, ".": 0x37, "/": 0x38,
    "capslock": 0x39, "f1": 0x3A, "f2": 0x3B, "f3": 0x3C, "f4": 0x3D,
    "f5": 0x3E, "f6": 0x3F, "f7": 0x40, "f8": 0x41, "f9": 0x42,
    "f10": 0x43, "f11": 0x44, "f12": 0x45,
    "home": 0x4A, "pageup": 0x4B, "delete": 0x4C, "end": 0x4D,
    "pagedown": 0x4E, "right": 0x4F, "left": 0x50, "down": 0x51, "up": 0x52,
    "ctrl": 0xE0, "control": 0xE0, "shift": 0xE1, "alt": 0xE2, "win": 0xE3,
    "rctrl": 0xE4, "rshift": 0xE5, "ralt": 0xE6, "rwin": 0xE7,
}

MODIFIER_BIT = {
    0xE0: 0x01, 0xE1: 0x02, 0xE2: 0x04, 0xE3: 0x08,
    0xE4: 0x10, 0xE5: 0x20, 0xE6: 0x40, 0xE7: 0x80,
}


def mouse_report(buttons: int, dx: int, dy: int, wheel: int = 0,
                 report_id: int | None = None) -> bytes:
    payload = bytes([
        buttons & 0xFF,
        max(-127, min(127, int(dx))) & 0xFF,
        max(-127, min(127, int(dy))) & 0xFF,
        max(-127, min(127, int(wheel))) & 0xFF,
    ])
    return (bytes([report_id & 0xFF]) + payload) if report_id is not None else payload


def keyboard_report(modifiers: int, usages: list[int],
                    report_id: int | None = None) -> bytes:
    keys = (list(usages) + [0, 0, 0, 0, 0, 0])[:6]
    payload = bytes([modifiers & 0xFF, 0]) + bytes(key & 0xFF for key in keys)
    return (bytes([report_id & 0xFF]) + payload) if report_id is not None else payload


# ---------------------------------------------------------------------------
# Windows SendInput-Fallback
# ---------------------------------------------------------------------------

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", INPUTUNION)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000

MOUSE_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

VK_NAMES = {
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "tab": 0x09, "space": 0x20, " ": 0x20,
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12,
    "win": 0x5B, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22,
}


class HidEmulator:
    def __init__(self) -> None:
        self._kernel32 = None
        self._user32 = None

    def _dlls(self):
        if self._kernel32 is None:
            _setup, _hid, self._kernel32, self._user32 = _configure()
        return self._kernel32, self._user32

    # ------------------------------------------------------------- reports
    def send_report(self, device_path: str, data: bytes, *, feature: bool = False) -> dict[str, Any]:
        payload = bytes(data)
        if not payload:
            raise HidError("HID-Report ist leer.")
        if len(payload) > MAX_REPORT_BYTES:
            raise HidError(f"HID-Report darf maximal {MAX_REPORT_BYTES} Bytes haben.")
        kernel32, _user32 = self._dlls()
        handle = _open_path(kernel32, device_path, GENERIC_READ | GENERIC_WRITE)
        try:
            if feature:
                hid = ctypes.WinDLL("hid", use_last_error=True)
                hid.HidD_SetFeature.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.ULONG]
                if not hid.HidD_SetFeature(handle, payload, len(payload)):
                    raise HidError(f"HidD_SetFeature fehlgeschlagen (Err {ctypes.get_last_error()}).")
                return {"sent": len(payload), "mode": "feature", "path": device_path}
            written = wintypes.DWORD(0)
            if not kernel32.WriteFile(handle, payload, len(payload), ctypes.byref(written), None):
                raise HidError(f"WriteFile fehlgeschlagen (Err {ctypes.get_last_error()}).")
            return {"sent": int(written.value), "mode": "output", "path": device_path}
        finally:
            kernel32.CloseHandle(handle)

    # ---------------------------------------------------------- sendinput
    def _send_input(self, rows: list[INPUT]) -> int:
        _kernel32, user32 = self._dlls()
        if not rows:
            return 0
        array = (INPUT * len(rows))(*rows)
        sent = user32.SendInput(len(rows), array, ctypes.sizeof(INPUT))
        if sent != len(rows):
            raise HidError(f"SendInput sendete {sent}/{len(rows)} Ereignisse (Err {ctypes.get_last_error()}).")
        return int(sent)

    @staticmethod
    def _mouse_input(dx: int, dy: int, data: int, flags: int) -> INPUT:
        return INPUT(type=INPUT_MOUSE, union=INPUTUNION(mi=MOUSEINPUT(
            dx=int(dx), dy=int(dy), mouseData=int(data) & 0xFFFFFFFF,
            dwFlags=int(flags), time=0, dwExtraInfo=0,
        )))

    @staticmethod
    def _key_input(vk: int, keyup: bool = False, unicode: bool = False) -> INPUT:
        flags = KEYEVENTF_KEYUP if keyup else 0
        if unicode:
            flags |= KEYEVENTF_UNICODE
        return INPUT(type=INPUT_KEYBOARD, union=INPUTUNION(ki=KEYBDINPUT(
            wVk=0 if unicode else int(vk), wScan=int(vk) if unicode else 0,
            dwFlags=flags, time=0, dwExtraInfo=0,
        )))

    def mouse_move(self, dx: int, dy: int, *, steps: int = 1,
                   duration_ms: int = 0) -> dict[str, Any]:
        dx, dy = int(dx), int(dy)
        steps = max(1, min(int(steps), MAX_STEPS))
        duration_ms = max(0, min(int(duration_ms), 5000))
        sent = 0
        for index in range(steps):
            step_x = dx // steps + (1 if index < dx % steps else 0)
            step_y = dy // steps + (1 if index < dy % steps else 0)
            sent += self._send_input([self._mouse_input(step_x, step_y, 0, MOUSEEVENTF_MOVE)])
            if duration_ms and steps > 1:
                time.sleep(duration_ms / 1000.0 / steps)
        return {"sent": sent, "dx": dx, "dy": dy, "steps": steps, "backend": "sendinput"}

    def mouse_button(self, button: str = "left", *, down: bool | None = None,
                     clicks: int = 1) -> dict[str, Any]:
        button = (button or "left").casefold()
        if button not in MOUSE_FLAGS:
            raise HidError("button muss left, right oder middle sein.")
        down_flag, up_flag = MOUSE_FLAGS[button]
        if down is None:
            rows = []
            for _ in range(max(1, min(int(clicks), 20))):
                rows.append(self._mouse_input(0, 0, 0, down_flag))
                rows.append(self._mouse_input(0, 0, 0, up_flag))
        else:
            rows = [self._mouse_input(0, 0, 0, down_flag if down else up_flag)]
        return {"sent": self._send_input(rows), "button": button, "down": down}

    def wheel(self, amount: int, *, horizontal: bool = False) -> dict[str, Any]:
        flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
        data = int(amount) * 120
        return {"sent": self._send_input([self._mouse_input(0, 0, data, flag)]),
                "amount": int(amount), "horizontal": bool(horizontal)}

    def key(self, name: str, *, down: bool | None = None) -> dict[str, Any]:
        name = (name or "").casefold()
        vk = VK_NAMES.get(name)
        if vk is None and len(name) == 1:
            vk = ord(name.upper())
        if vk is None and name.startswith("f") and name[1:].isdigit():
            number = int(name[1:])
            if 1 <= number <= 24:
                vk = 0x6F + number
        if vk is None:
            raise HidError(f"Unbekannte Taste: {name}")
        if down is None:
            sent = self._send_input([self._key_input(vk, False), self._key_input(vk, True)])
        else:
            sent = self._send_input([self._key_input(vk, not down)])
        return {"sent": sent, "key": name, "vk": vk, "down": down}

    def type_text(self, text: str) -> dict[str, Any]:
        text = str(text)[:MAX_TEXT]
        rows = []
        for char in text:
            rows.append(self._key_input(ord(char), False, unicode=True))
            rows.append(self._key_input(ord(char), True, unicode=True))
        return {"sent": self._send_input(rows), "characters": len(text), "backend": "sendinput"}

    # --------------------------------------------------------- report path
    def device_mouse(self, path: str, *, dx: int = 0, dy: int = 0,
                     buttons: int = 0, wheel: int = 0,
                     report_id: int | None = None) -> dict[str, Any]:
        dx, dy = int(dx), int(dy)
        sent = 0
        remaining_x, remaining_y = dx, dy
        while remaining_x or remaining_y:
            step_x = max(-127, min(127, remaining_x))
            step_y = max(-127, min(127, remaining_y))
            remaining_x -= step_x
            remaining_y -= step_y
            report = mouse_report(buttons, step_x, step_y, wheel, report_id)
            self.send_report(path, report)
            sent += len(report)
            wheel = 0
            time.sleep(0.002)
        return {"sent": sent, "dx": dx, "dy": dy, "backend": "hid-device"}

    def device_key(self, path: str, name: str, *, down: bool | None = None,
                   modifiers: int = 0, report_id: int | None = None) -> dict[str, Any]:
        name = (name or "").casefold()
        usage = KEY_USAGE.get(name)
        if usage is None and len(name) == 1:
            usage = KEY_USAGE.get(name)
        if usage is None:
            raise HidError(f"Unbekannte HID-Taste: {name}")
        modifier = modifiers | MODIFIER_BIT.get(usage, 0)
        if down is None:
            first = keyboard_report(modifier, [usage], report_id)
            second = keyboard_report(0, [], report_id)
            self.send_report(path, first)
            time.sleep(0.01)
            self.send_report(path, second)
            return {"sent": len(first) + len(second), "key": name, "usage": usage}
        report = keyboard_report(modifier, [] if not down else [usage], report_id)
        self.send_report(path, report)
        return {"sent": len(report), "key": name, "usage": usage, "down": down}

    # ------------------------------------------------------------ dispatch
    def emulate(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(params or {})
        action = (action or "").strip().casefold()
        backend = str(params.get("backend") or "sendinput").casefold()
        path = str(params.get("device") or params.get("path") or "")
        report_id = params.get("report_id")
        report_id = int(report_id) if report_id is not None else None
        if backend not in {"sendinput", "device"}:
            raise HidError("backend muss sendinput oder device sein.")
        if backend == "device" and not path:
            raise HidError("backend='device' benoetigt einen HID-Geraetepfad.")
        if action == "mouse_move":
            if backend == "device":
                return self.device_mouse(
                    path, dx=int(params.get("dx", 0)), dy=int(params.get("dy", 0)),
                    buttons=int(params.get("buttons", 0)), report_id=report_id,
                )
            return self.mouse_move(
                int(params.get("dx", 0)), int(params.get("dy", 0)),
                steps=int(params.get("steps", 1)), duration_ms=int(params.get("duration_ms", 0)),
            )
        if action in {"mouse_click", "mouse_down", "mouse_up"}:
            if action == "mouse_click":
                return self.mouse_button(str(params.get("button", "left")),
                                         clicks=int(params.get("clicks", 1)))
            return self.mouse_button(str(params.get("button", "left")),
                                     down=action == "mouse_down")
        if action == "wheel":
            if backend == "device":
                return self.device_mouse(path, wheel=int(params.get("amount", 0)), report_id=report_id)
            return self.wheel(int(params.get("amount", 0)),
                              horizontal=bool(params.get("horizontal", False)))
        if action in {"key", "key_down", "key_up"}:
            down = None if action == "key" else action == "key_down"
            if backend == "device":
                return self.device_key(
                    path, str(params.get("key", "")), down=down,
                    modifiers=int(params.get("modifiers", 0)), report_id=report_id,
                )
            return self.key(str(params.get("key", "")), down=down)
        if action == "type_text":
            if backend == "device":
                text = str(params.get("text", ""))[:MAX_TEXT]
                sent = 0
                for char in text:
                    result = self.device_key(path, char, report_id=report_id)
                    sent += int(result.get("sent", 0))
                return {"sent": sent, "characters": len(text), "backend": "hid-device"}
            return self.type_text(str(params.get("text", "")))
        if action == "hid_report":
            data = params.get("data") or ""
            try:
                payload = bytes.fromhex(str(data).replace(" ", "").replace("0x", ""))
            except ValueError as exc:
                raise HidError("data muss ein Hex-String sein.") from exc
            return self.send_report(path, payload,
                                    feature=bool(params.get("feature", False)))
        raise HidError(
            "Unbekannte HID-Aktion. Erlaubt: mouse_move, mouse_click, mouse_down, "
            "mouse_up, wheel, key, key_down, key_up, type_text, hid_report."
        )
