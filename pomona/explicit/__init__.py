"""The explicit-content pipeline (phase 1): find the explicit words in a track, let the user listen and decide, and make
a CLEAN copy beside the original, as a deterministic state machine over one record per track (pipeline.py has the
stages S1 to S9).

  policy.py     the policy: words and classes, techniques, ASR, window, probe and filter settings, auto-approve
  record.py     the per-track record, stored by the audio's SHA-256 in <data folder>/explicit/
  identify.py   S1: the song and its original in Apple's catalogue
  reference.py  S2: Apple's flag and the masked lyric map
  align.py      S4: the lyrics aligned with the transcript, a predicted window for each expected word
  reconcile.py  S5: the rule table; and the pure steps between the worker's stages (S3, S6, S7)
  install.py    S9: the clean copy tagged and installed, the original moved to _to_delete
  protocol.py   the audio worker's protocol (JSON over a subprocess)
  worker.py     the boundary to the worker (S3, S6, S7, S8 run in a Python of the user's, never in Pomona's)
  pipeline.py   the stages in order, reading and writing the record
  service.py    the app's side: the store, Settings, the listening queue's view and decisions

No lyric or transcript text is ever stored, logged or shown: words are labels, masked forms and salted keys."""
