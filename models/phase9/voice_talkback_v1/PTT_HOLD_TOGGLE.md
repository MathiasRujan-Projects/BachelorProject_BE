# Hold and toggle

The default mode is Hold to Talk.

Hold opens the microphone on the button-down or key-down edge and closes it on the release. Extra polls while the control is down do not start another recording. After a timeout, the control must be released before the next press will open the microphone. That covers a button that is still held when the timer ends.

Toggle opens on the first down edge and closes on the next down edge. The release does nothing. A second down edge inside 180 ms of the previous one is ignored, so a bouncing contact or a key repeat does not open and close in one gesture.

The same machine serves the keyboard and the wheel. Either input being down counts as down. The keyboard remains available when the wheel reading fails.

The recording timer defaults to 20 seconds and can be set from 3 to 60 on the Profile page. The push-to-talk loop uses that timer even before the profile is saved. The older `max_record_s` value of 8 seconds is no longer the live cap. When the timer fires, the microphone stops, the close sound plays, the state returns to closed, and the log records the timeout. Audio captured before the timer is still sent on for transcription.

Restarting the voice process loads the saved mode, key, button, and timer. Nothing about the mode is kept only in the page.
