Somali alert recordings (played locally; nothing is sent anywhere when they play)

Microsoft Edge speaks the full announcement live (with the male Somali voice "Muuse") when it lists a Somali voice:
  "Fiiro gaar ah! [NAME] ayaa lagu arkay kaamirada degmada [DISTRICT], [CAMERA]. Fadlan hubi goobta."
The district is spoken only after an administrator has confirmed it on the Cameras page.

Chrome and Firefox have no Somali voice. For them the app plays the MP3 recordings in this folder.

The recordings installed on 2026-10-30 are a SYNTHETIC voice: Microsoft's male Somali voice "Muuse" (so-SO-MuuseNeural), generated once with the
edge-tts tool, with the administrator's approval. Only the fixed sentences in ../../voice-script.md were sent to Microsoft's speech service to make
them; no person's name and no district. They are not a recording of a real person.

To replace them with the school's own recordings:
1. Open ../../voice-script.md. It lists every sentence and the exact file name (one per camera, CAM-01 .. CAM-09, plus alert-so.mp3).
2. A male Somali speaker records each sentence (3-8 seconds, MP3).
3. Put the MP3 files in this folder (same names, replacing the old ones), then run:  npm run build   (it refreshes manifest.json)
4. The app plays alert-so-<CAMERA>.mp3 (for example alert-so-CAM-05.mp3), or else alert-so.mp3.

A recording cannot contain a person's name or a district; the screen shows them. Never record a person's name. If neither a Somali voice nor a recording
exists the app uses an alert TONE and says so on screen (it is never described as speech).
