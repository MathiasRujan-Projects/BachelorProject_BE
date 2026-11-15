"""Concatenate mono WAV blobs from sequential TTS chunks."""
from __future__ import annotations

import io
import wave
from typing import Optional, Sequence


def concat_wav_bytes(parts: Sequence[bytes]) -> Optional[bytes]:
    blobs = [blob for blob in parts if blob]
    if not blobs:
        return None
    if len(blobs) == 1:
        return blobs[0]
    params = None
    frames: list[bytes] = []
    for blob in blobs:
        with wave.open(io.BytesIO(blob), "rb") as handle:
            if params is None:
                params = handle.getparams()
            else:
                current = handle.getparams()
                if (
                    current.nchannels != params.nchannels
                    or current.framerate != params.framerate
                    or current.sampwidth != params.sampwidth
                ):
                    return None
            frames.append(handle.readframes(handle.getnframes()))
    if params is None:
        return None
    out = io.BytesIO()
    with wave.open(out, "wb") as merged:
        merged.setparams(params)
        for frame in frames:
            merged.writeframes(frame)
    return out.getvalue()