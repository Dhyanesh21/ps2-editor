"""Capture ONE real Deepgram answer for a video and save it exactly as received.

Run from the project root, with the key in the environment (it is never printed or stored):

    set -a; . ./.env; set +a
    .venv/bin/python prototypes/capture_deepgram.py samples/ami_ES2002a.mp4 \
        tests/fixtures/deepgram_ami_es2002a.json

This SENDS the audio to Deepgram (one paid request, mip_opt_out as configured). It refuses to
overwrite an existing file, so a capture is never silently replaced.
"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.media.config import MediaSettings
from app.media.normalise import extract_wav
from app.media.stt import DeepgramSTT, _urllib_post


def main(video: Path, out: Path) -> None:
    if out.exists():
        sys.exit(f"{out} already exists; refusing to overwrite a capture")
    settings = MediaSettings()
    key = settings.deepgram_api_key.get_secret_value()
    if not key:
        sys.exit("DEEPGRAM_API_KEY is not set in the environment")

    raw: list[bytes] = []

    def recording_post(
        url: str, headers: dict[str, str], data: bytes, timeout_s: int
    ) -> tuple[int, bytes]:
        status, payload = _urllib_post(url, headers, data, timeout_s)
        if status == 200:
            raw.append(payload)
        return status, payload

    stt = DeepgramSTT(
        key,
        settings.stt_model,
        post=recording_post,
        timeout_s=settings.stt_timeout_s,
        mip_opt_out=settings.deepgram_mip_opt_out,
    )
    with tempfile.TemporaryDirectory() as tmp:
        wav = extract_wav(video, Path(tmp) / "audio.wav", has_audio=True)
        print(f"model={settings.stt_model} mip_opt_out={settings.deepgram_mip_opt_out}")
        print(f"sending {wav.stat().st_size / 1e6:.1f} MB of audio ...")
        transcript = stt.transcribe(wav)  # raises MediaError with a code on any failure

    out.write_bytes(raw[0])  # the answer byte for byte, like the other captures
    speakers = sorted({w.speaker for w in transcript.words if w.speaker})
    print(f"saved {out} ({out.stat().st_size / 1e3:.0f} kB)")
    print(f"words={len(transcript.words)} speakers={speakers} warnings={transcript.warnings}")
    print("check the cost in the Deepgram Console now, then tell Claude the figure")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]))
