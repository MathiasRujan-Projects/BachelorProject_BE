"""Windows device discovery for microphones and game controllers.

Reading buttons uses WinMM joystick polling or XInput. Neither path opens a
force-feedback effect. A button index is never assumed: the wheel stays unbound
until configuration names one.
"""
from __future__ import annotations

import sys
import time
from typing import Any, Optional

JOYERR_UNPLUGGED = 167
JOY_RETURNBUTTONS = 0x00000080
XINPUT_BUTTONS = (
    (0x0001, "DPAD_UP"),
    (0x0002, "DPAD_DOWN"),
    (0x0004, "DPAD_LEFT"),
    (0x0008, "DPAD_RIGHT"),
    (0x0010, "START"),
    (0x0020, "BACK"),
    (0x0040, "LEFT_THUMB"),
    (0x0080, "RIGHT_THUMB"),
    (0x0100, "LEFT_SHOULDER"),
    (0x0200, "RIGHT_SHOULDER"),
    (0x1000, "A"),
    (0x2000, "B"),
    (0x4000, "X"),
    (0x8000, "Y"),
)


def _empty() -> dict[str, Any]:
    return {"microphones": [], "joysticks": [], "xinput": [], "error": []}


def list_microphones() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return []
    winmm = ctypes.windll.winmm

    class WAVEINCAPSW(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("vDriverVersion", wintypes.UINT),
            ("szPname", wintypes.WCHAR * 32),
            ("dwFormats", wintypes.DWORD),
            ("wChannels", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
        ]

    count = int(winmm.waveInGetNumDevs())
    found = []
    for index in range(count):
        caps = WAVEINCAPSW()
        code = int(winmm.waveInGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps)))
        if code != 0:
            continue
        found.append({"index": index, "name": str(caps.szPname), "channels": int(caps.wChannels)})
    return found


def list_joysticks() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return []
    winmm = ctypes.windll.winmm

    class JOYCAPSW(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("szPname", wintypes.WCHAR * 32),
            ("wXmin", wintypes.UINT),
            ("wXmax", wintypes.UINT),
            ("wYmin", wintypes.UINT),
            ("wYmax", wintypes.UINT),
            ("wZmin", wintypes.UINT),
            ("wZmax", wintypes.UINT),
            ("wNumButtons", wintypes.UINT),
            ("wPeriodMin", wintypes.UINT),
            ("wPeriodMax", wintypes.UINT),
            ("wRmin", wintypes.UINT),
            ("wRmax", wintypes.UINT),
            ("wUmin", wintypes.UINT),
            ("wUmax", wintypes.UINT),
            ("wVmin", wintypes.UINT),
            ("wVmax", wintypes.UINT),
            ("wCaps", wintypes.UINT),
            ("wMaxAxes", wintypes.UINT),
            ("wNumAxes", wintypes.UINT),
            ("wMaxButtons", wintypes.UINT),
            ("szRegKey", wintypes.WCHAR * 32),
            ("szOEMVxD", wintypes.WCHAR * 260),
        ]

    class JOYINFOEX(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("dwXpos", wintypes.DWORD),
            ("dwYpos", wintypes.DWORD),
            ("dwZpos", wintypes.DWORD),
            ("dwRpos", wintypes.DWORD),
            ("dwUpos", wintypes.DWORD),
            ("dwVpos", wintypes.DWORD),
            ("dwButtons", wintypes.DWORD),
            ("dwButtonNumber", wintypes.DWORD),
            ("dwPOV", wintypes.DWORD),
            ("dwReserved1", wintypes.DWORD),
            ("dwReserved2", wintypes.DWORD),
        ]

    found = []
    for index in range(16):
        caps = JOYCAPSW()
        code = int(winmm.joyGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps)))
        if code != 0:
            continue
        info = JOYINFOEX()
        info.dwSize = ctypes.sizeof(JOYINFOEX)
        info.dwFlags = JOY_RETURNBUTTONS
        state = int(winmm.joyGetPosEx(index, ctypes.byref(info)))
        if state == JOYERR_UNPLUGGED:
            continue
        buttons = [] if state != 0 else _pressed(int(info.dwButtons), int(caps.wNumButtons) or 32)
        found.append(
            {
                "api": "winmm",
                "index": index,
                "name": str(caps.szPname),
                "buttons": int(caps.wNumButtons),
                "down": buttons,
                "read_error": None if state == 0 else state,
            }
        )
    return found


def list_xinput() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return []
    try:
        xinput = ctypes.windll.xinput1_4
    except OSError:
        try:
            xinput = ctypes.windll.xinput1_3
        except OSError:
            return []

    class XINPUT_GAMEPAD(ctypes.Structure):
        _fields_ = [
            ("wButtons", wintypes.WORD),
            ("bLeftTrigger", ctypes.c_ubyte),
            ("bRightTrigger", ctypes.c_ubyte),
            ("sThumbLX", ctypes.c_short),
            ("sThumbLY", ctypes.c_short),
            ("sThumbRX", ctypes.c_short),
            ("sThumbRY", ctypes.c_short),
        ]

    class XINPUT_STATE(ctypes.Structure):
        _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]

    found = []
    for index in range(4):
        state = XINPUT_STATE()
        code = int(xinput.XInputGetState(index, ctypes.byref(state)))
        if code != 0:
            continue
        mask = int(state.Gamepad.wButtons)
        found.append(
            {
                "api": "xinput",
                "index": index,
                "name": f"XInput controller {index}",
                "buttons": 14,
                "down": [name for bit, name in XINPUT_BUTTONS if mask & bit],
                "mask": mask,
            }
        )
    return found


def _pressed(mask: int, count: int) -> list[int]:
    return [number for number in range(1, min(count, 32) + 1) if mask & (1 << (number - 1))]


def discover() -> dict[str, Any]:
    report = _empty()
    for label, fn in (("microphones", list_microphones), ("joysticks", list_joysticks), ("xinput", list_xinput)):
        try:
            report[label] = fn()
        except Exception as exc:  # noqa: BLE001 - discovery must not take the radio down
            report["error"].append(f"{label}: {type(exc).__name__}")
            report[label] = []
    return report


def listen_for_button(api: str, index: int, seconds: float = 15.0) -> Optional[int]:
    """Return the first button that transitions to down. None on timeout."""
    deadline = time.monotonic() + max(0.2, seconds)
    previous = 0
    while time.monotonic() < deadline:
        mask = read_button_mask(api, index)
        if mask is None:
            return None
        newly = int(mask) & ~previous
        previous = int(mask)
        if newly:
            bit = newly & -newly
            return (bit.bit_length())
        time.sleep(0.02)
    return None


def read_button_mask(api: str, index: int) -> Optional[int]:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    if api == "xinput":
        try:
            xinput = ctypes.windll.xinput1_4
        except OSError:
            return None

        class XINPUT_GAMEPAD(ctypes.Structure):
            _fields_ = [
                ("wButtons", wintypes.WORD),
                ("bLeftTrigger", ctypes.c_ubyte),
                ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short),
                ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short),
                ("sThumbRY", ctypes.c_short),
            ]

        class XINPUT_STATE(ctypes.Structure):
            _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]

        state = XINPUT_STATE()
        if int(xinput.XInputGetState(int(index), ctypes.byref(state))) != 0:
            return None
        return int(state.Gamepad.wButtons)
    winmm = ctypes.windll.winmm

    class JOYINFOEX(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("dwXpos", wintypes.DWORD),
            ("dwYpos", wintypes.DWORD),
            ("dwZpos", wintypes.DWORD),
            ("dwRpos", wintypes.DWORD),
            ("dwUpos", wintypes.DWORD),
            ("dwVpos", wintypes.DWORD),
            ("dwButtons", wintypes.DWORD),
            ("dwButtonNumber", wintypes.DWORD),
            ("dwPOV", wintypes.DWORD),
            ("dwReserved1", wintypes.DWORD),
            ("dwReserved2", wintypes.DWORD),
        ]

    info = JOYINFOEX()
    info.dwSize = ctypes.sizeof(JOYINFOEX)
    info.dwFlags = JOY_RETURNBUTTONS
    code = int(winmm.joyGetPosEx(int(index), ctypes.byref(info)))
    if code == JOYERR_UNPLUGGED:
        return None
    if code != 0:
        return None
    return int(info.dwButtons)


class WindowsPoller:
    """Live keyboard and one configured controller. Safe to construct in tests via fakes."""

    def __init__(self, api: str = "winmm", index: Optional[int] = None) -> None:
        self.api = api
        self.index = index

    def key_down(self, vk: int) -> bool:
        if sys.platform != "win32":
            return False
        import ctypes

        return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk)) & 0x8000)

    def wheel_buttons(self) -> Optional[int]:
        if self.index is None:
            return 0
        return read_button_mask(self.api, self.index)
