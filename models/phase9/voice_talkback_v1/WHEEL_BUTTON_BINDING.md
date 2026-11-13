# Wheel button binding

On the Profile page, Radio settings shows the controllers reported by the voice process. Choose Register Button. The service snapshots every button that is already down and ignores those until they are released. The next button that goes down is the candidate. Confirm writes the API, index, button number, display name, and USB vendor and product ids into the profile. Cancel, the 15 second timer, and Clear leave the previous binding as it was. Clear removes the wheel button and leaves the keyboard in place.

Registration is refused while a recording, transcription, or reply is in progress, and while the voice process is not running. Normal push-to-talk does not open the microphone during registration or while a detected button is waiting for Confirm.

The voice process is the only poller. The page reads its status about once a second. Two programs are not both walking the button mask.

WinMM button numbers are 1-based. Nothing in the project assumes button 0, or any other index, is the radio button.

If the saved vendor and product appear again at a new WinMM index, the process follows that index. If the device disappears, the keyboard shortcut keeps working and the page says the wheel is disconnected. Plugging it back in does not require a new binding when the vendor and product still match.

The binding does not capture the device exclusively, so the same button can still do whatever F1 26 is configured to do with it. This project does not change the game's assignments or the wheel's force feedback.
