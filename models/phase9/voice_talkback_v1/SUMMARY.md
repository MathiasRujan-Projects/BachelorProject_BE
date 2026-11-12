# Phase 9 summary

The driver can hold Right Ctrl, ask a short racing question, and hear an answer from the existing ElevenLabs radio. The answer is chosen from live UDP, the Phase 5 brief, or the Phase 8 shadow file. Those sources are not mixed.

Talkback runs in its own process. The UDP listener and the completed-lap strategy loop were not modified. A shadow undercut cannot issue a box call. A critical radio message stops talkback and the cancelled answer is not played afterwards.

Speech defaults to a CPU tiny model when faster-whisper is installed, and to the existing OpenAI mini transcriber until then. The T248R was not connected while this was built, so a wheel button is unbound and the keyboard is the working control.

The offline suite covers the intents, the freshness rules, the priority interrupt, and failure recovery. Speech latency, wheel latency, and in-game frame time were not measured. The race can be used to test voice with those limitations. It should not be the first time the headset, the talk key, and a critical box call are heard together.
