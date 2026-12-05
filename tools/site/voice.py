"""The tour's narration: one clip a chapter of tools/site/tour.json, spoken by Kokoro (an open-weights neural voice,
Apache 2.0, run on this computer: https://github.com/thewh1teagle/kokoro-onnx), and each clip's length, which sets
how long its chapter stays on screen (tools/site/record.py).

    python tools/site/voice.py --model DIR OUT_DIR

DIR holds kokoro-v1.0.onnx and voices-v1.0.bin (the kokoro-onnx project's model files). Writes OUT_DIR/<id>.wav for
each chapter and OUT_DIR/lengths.json ({id: seconds}).

tour.json's "sounds" maps how Kokoro spells a word in sounds (its phonemes) to how it should: Kokoro reads "iPod" as
the letter I and then "pod", two words, which holds the I ("eyeee-pod"); said as one word with a short o it is 0.09 s
shorter and sounds as people say it. Each chapter is spelled in sounds, these swapped, then spoken from the sounds;
with nothing to swap that is the same clip, to the sample, as speaking the text."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("out", type=Path)
    ap.add_argument("--voice", default="")
    a = ap.parse_args()
    import soundfile as sf
    from kokoro_onnx import Kokoro

    tour = json.loads((HERE / "tour.json").read_text(encoding="utf-8"))
    voice = a.voice or tour["voice"]
    k = Kokoro(str(a.model / "kokoro-v1.0.onnx"), str(a.model / "voices-v1.0.bin"))
    a.out.mkdir(parents=True, exist_ok=True)
    lengths = {}
    for ch in tour["chapters"]:
        sounds = k.tokenizer.phonemize(ch["say"], "en-us")
        for was, now in tour.get("sounds", {}).items():
            sounds = sounds.replace(was, now)
        audio, rate = k.create(sounds, voice=voice, speed=tour.get("speed", 1.0), lang="en-us", is_phonemes=True)
        sf.write(a.out / f"{ch['id']}.wav", audio, rate)
        lengths[ch["id"]] = round(len(audio) / rate, 2)
        print(ch["id"], lengths[ch["id"]], flush=True)
    (a.out / "lengths.json").write_text(json.dumps(lengths, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
