# Somali alert recordings: what to record

Record each sentence exactly as written, in a calm, clear male voice, 3-8 seconds, and save it as an MP3 with the file name shown.
Put the files in `frontend/public/voice/`, then run `npm run build` (it refreshes `manifest.json`). A missing file is simply skipped.
These recordings are the fall-back for browsers without a Somali voice (Chrome, Firefox). A recording cannot contain the person's name or the
district (they change with every alert); both are shown on screen. Microsoft Edge speaks the full announcement live instead:
"Fiiro gaar ah! [NAME] ayaa lagu arkay kaamirada degmada [DISTRICT], [CAMERA]. Fadlan hubi goobta."
Never record a person's name.

Only alerts made by a security rule are spoken: `cross_branch` (the cross-site rule) and `rule_match` (a rule set up for a registered person).

The app looks for `alert-so-<CAMERA>.mp3` first, then the optional one-for-everything `alert-so.mp3` (it cannot name the camera).

| File | Sentence |
|---|---|
| alert-so-CAM-01.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-01. Fadlan hubi goobta. |
| alert-so-CAM-02.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-02. Fadlan hubi goobta. |
| alert-so-CAM-03.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-03. Fadlan hubi goobta. |
| alert-so-CAM-04.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-04. Fadlan hubi goobta. |
| alert-so-CAM-05.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-05. Fadlan hubi goobta. |
| alert-so-CAM-06.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-06. Fadlan hubi goobta. |
| alert-so-CAM-07.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-07. Fadlan hubi goobta. |
| alert-so-CAM-08.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-08. Fadlan hubi goobta. |
| alert-so-CAM-09.mp3 | Fiiro gaar ah! Qof diiwaangashan ayaa lagu arkay kaamirada CAM-09. Fadlan hubi goobta. |
