# Radio audio validation

Automated checks in `tests/test_phase9_radio.py` do not call ElevenLabs.

They check:

- Clean text has no audio tags.
- The MFD synthesis spells M. F. D. while the card text says MFD.
- The five-lights line is not selected automatically.
- The long-race start line is only offered when the race is at least 40 laps.
- Formation is announced once, and the later green sample does not talk about the lights.
- A first green sample without formation uses the racing lines.
- Qualifying is silent.
- The final lap is announced once, not after a finished car, and again after a flashback rewinds the lap.
- A medium visual target adds the medium clip and the MFD clip.
- A C3 code without a visual name uses the generic MFD clip.
- A stay-out call adds no pit clip.
- An empty file set adds nothing, so `PIT_002` remains the whole box call.

The five preview MP3s exist, are larger than a kilobyte, and ffmpeg can read a duration from each. That confirms they are not empty and not truncated at the container level. It does not score pronunciation or emotion.

To hear a line without starting the game, open the preview paths in `MP3_PREVIEWS.md`.
