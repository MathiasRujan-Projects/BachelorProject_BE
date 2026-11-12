# Offline validation

The automated suite is `tests/test_voice_talkback.py`. It does not open a microphone, does not call ElevenLabs, and does not write to PostgreSQL.

```powershell
cd C:\Users\mathi\Desktop\BachelorProject\Backend
python -m unittest tests.test_voice_talkback -v
```

Covered without F1 26:

- Keyboard press, hold, and release
- Wheel button binding, the wrong button, an unbound wheel, and a disconnect with keyboard fallback
- Missing microphone
- Silence, empty transcript, low-confidence transcript
- Intent phrases, including tyre life versus laps remaining
- Gap ahead, gap behind, leader, estimated gap, stale gap, different lap, named and unnamed cars
- Tyres, tyre life, fuel, pit window, mandatory box entry lap, no-stop, stale strategy
- Shadow undercut does not replace Phase 5
- Undercut uncertainty and traffic
- Rejoin fallback is not called verified
- Damage does not box
- Critical radio interrupts talkback, does not overlap, and does not replay
- Session change drops the answer
- Queue length stays at two
- Worker and synthesis failures recover
- Shutdown joins the threads
- The completed-lap module does not reference talkback, and talkback does not import the decision engine

A typed question against the current brief and telemetry, with playback suppressed:

```powershell
python -m telemetry.voice_talkback --ask "How are my tyres?"
```

That command still loads the radio library and will call ElevenLabs only when the answer has no recorded clip and the voice is configured. Use the unit tests when you want a run that cannot spend credits.

## Manual check before the race

1. Start the backend and the live race engineer as usual.
2. Set the Windows default microphone to a headset. Confirm `--discover` does not show that you are about to use Stereomix.
3. Run `python -m telemetry.voice_talkback --discover`.
4. If the T248R is listed, hold the spare button and run `--listen-button 15` with its index. Put the printed button into `TALKBACK_WHEEL_BUTTON`.
5. Start `scripts/start_voice_talkback.ps1`.
6. With the game in the foreground, hold Right Ctrl and ask "what position am I?". Release the key. The engineer should answer once.
7. Hold the key for a second without speaking. You should hear "Say again." rather than a made-up gap.
8. Ask "should I box?" and confirm the lap number matches the race-engineer brief, not a shadow undercut.
9. Trigger a known box or damage call and confirm talkback goes quiet while that call plays on the existing radio page.

## Regression

The safe suite from `models/phase8/opponent_foundation_v1/run_safe_regression.py` was run on this branch:

- Ran 938 tests in 560 s
- 0 failed
- 5 skipped
- 6 excluded, the same database and frozen-ns1 names as Phase 8

The previous baseline was 902 tests. The additional 36 are `tests/test_voice_talkback.py`.
