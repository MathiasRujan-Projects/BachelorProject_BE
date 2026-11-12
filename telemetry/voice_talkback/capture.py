"""Microphone capture. The device is open only while push-to-talk is held."""
from __future__ import annotations

import logging
import struct
import sys
import time
from typing import Any, Callable, Optional

logger = logging.getLogger("telemetry.voice_talkback.capture")


class MicUnavailable(RuntimeError):
    pass


def pcm_rms(pcm: bytes) -> float:
    count = len(pcm) // 2
    if count <= 0:
        return 0.0
    samples = struct.unpack("<" + "h" * count, pcm[: count * 2])
    total = sum(sample * sample for sample in samples)
    return (total / count) ** 0.5


def pcm_peak(pcm: bytes) -> int:
    count = len(pcm) // 2
    if count <= 0:
        return 0
    samples = struct.unpack("<" + "h" * count, pcm[: count * 2])
    return max(abs(sample) for sample in samples)


class WindowsMicrophone:
    def __init__(self, device: Optional[str] = None, sample_rate: int = 16000) -> None:
        self.device = device
        self.sample_rate = int(sample_rate)

    def record_until(self, still_down: Callable[[], bool], max_s: float) -> bytes:
        if sys.platform != "win32":
            raise MicUnavailable("microphone capture is implemented for Windows")
        import ctypes
        from ctypes import wintypes

        winmm = ctypes.windll.winmm
        device_id = self._device_id(winmm)
        rate = self.sample_rate

        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [
                ("wFormatTag", wintypes.WORD),
                ("nChannels", wintypes.WORD),
                ("nSamplesPerSec", wintypes.DWORD),
                ("nAvgBytesPerSec", wintypes.DWORD),
                ("nBlockAlign", wintypes.WORD),
                ("wBitsPerSample", wintypes.WORD),
                ("cbSize", wintypes.WORD),
            ]

        class WAVEHDR(ctypes.Structure):
            _fields_ = [
                ("lpData", ctypes.c_void_p),
                ("dwBufferLength", wintypes.DWORD),
                ("dwBytesRecorded", wintypes.DWORD),
                ("dwUser", ctypes.c_size_t),
                ("dwFlags", wintypes.DWORD),
                ("dwLoops", wintypes.DWORD),
                ("lpNext", ctypes.c_void_p),
                ("reserved", ctypes.c_void_p),
            ]

        fmt = WAVEFORMATEX()
        fmt.wFormatTag = 1
        fmt.nChannels = 1
        fmt.nSamplesPerSec = rate
        fmt.wBitsPerSample = 16
        fmt.nBlockAlign = 2
        fmt.nAvgBytesPerSec = rate * 2
        fmt.cbSize = 0
        handle = ctypes.c_void_p()
        code = int(winmm.waveInOpen(ctypes.byref(handle), device_id, ctypes.byref(fmt), 0, 0, 0))
        if code != 0 or not handle:
            raise MicUnavailable(f"microphone open failed ({code})")
        chunk = rate * 2 // 10
        buffers = []
        headers = []
        try:
            for _ in range(6):
                buf = ctypes.create_string_buffer(chunk)
                header = WAVEHDR()
                header.lpData = ctypes.addressof(buf)
                header.dwBufferLength = chunk
                if int(winmm.waveInPrepareHeader(handle, ctypes.byref(header), ctypes.sizeof(header))) != 0:
                    raise MicUnavailable("microphone prepare failed")
                if int(winmm.waveInAddBuffer(handle, ctypes.byref(header), ctypes.sizeof(header))) != 0:
                    raise MicUnavailable("microphone buffer failed")
                buffers.append(buf)
                headers.append(header)
            if int(winmm.waveInStart(handle)) != 0:
                raise MicUnavailable("microphone start failed")
            pieces: list[bytes] = []
            started = time.monotonic()
            while still_down() and (time.monotonic() - started) < max_s:
                for header, buf in zip(headers, buffers):
                    if header.dwFlags & 0x00000001:
                        recorded = int(header.dwBytesRecorded)
                        if recorded:
                            pieces.append(bytes(buf[:recorded]))
                        header.dwFlags = 0x00000002
                        header.dwBytesRecorded = 0
                        header.dwBufferLength = chunk
                        winmm.waveInAddBuffer(handle, ctypes.byref(header), ctypes.sizeof(header))
                time.sleep(0.02)
            winmm.waveInStop(handle)
            winmm.waveInReset(handle)
            for header, buf in zip(headers, buffers):
                if header.dwFlags & 0x00000001 and header.dwBytesRecorded:
                    pieces.append(bytes(buf[: int(header.dwBytesRecorded)]))
                winmm.waveInUnprepareHeader(handle, ctypes.byref(header), ctypes.sizeof(header))
            return b"".join(pieces)
        finally:
            winmm.waveInClose(handle)

    def _device_id(self, winmm: Any) -> int:
        if not self.device:
            return 0xFFFFFFFF
        wanted = self.device.strip().lower()
        if wanted.isdigit():
            return int(wanted)
        for item in list_devices_from(winmm):
            if wanted in item["name"].lower():
                return int(item["index"])
        raise MicUnavailable(f"microphone {self.device!r} was not found")


def list_devices_from(winmm: Any) -> list[dict[str, Any]]:
    import ctypes
    from ctypes import wintypes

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

    found = []
    for index in range(int(winmm.waveInGetNumDevs())):
        caps = WAVEINCAPSW()
        if int(winmm.waveInGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps))) == 0:
            found.append({"index": index, "name": str(caps.szPname)})
    return found
