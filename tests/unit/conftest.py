import os
import shutil
from pathlib import Path

import pytest

from tests.fixtures import media


@pytest.fixture(scope="session")
def ffmpeg_required() -> None:
    # Same policy as the storage integration tests: `make test` sets REQUIRE_INTEGRATION=1,
    # so a missing ffmpeg fails there instead of passing on a silent skip.
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    reason = "ffmpeg/ffprobe not found on PATH"
    if os.environ.get("REQUIRE_INTEGRATION") == "1":
        pytest.fail(f"ffmpeg tests required but {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="session")
def clip_dir(tmp_path_factory: pytest.TempPathFactory, ffmpeg_required: None) -> Path:
    return tmp_path_factory.mktemp("clips")


@pytest.fixture(scope="session")
def av_clip(clip_dir: Path) -> Path:
    return media.make_av_clip(clip_dir / "av.mp4")


@pytest.fixture(scope="session")
def silent_video_clip(clip_dir: Path) -> Path:
    return media.make_silent_video_clip(clip_dir / "silent.mp4")


@pytest.fixture(scope="session")
def vfr_clip(clip_dir: Path) -> Path:
    return media.make_vfr_clip(clip_dir / "vfr.mp4")


@pytest.fixture(scope="session")
def not_media(clip_dir: Path) -> Path:
    return media.make_not_media(clip_dir / "garbage.mp4")


@pytest.fixture(scope="session")
def late_audio_clip(clip_dir: Path) -> Path:
    return media.make_late_audio_clip(clip_dir / "late_audio.mp4")


@pytest.fixture(scope="session")
def early_audio_clip(clip_dir: Path) -> Path:
    return media.make_early_audio_clip(clip_dir / "early_audio.mp4")


@pytest.fixture(scope="session")
def vfr_late_audio_clip(clip_dir: Path) -> Path:
    return media.make_vfr_late_audio_clip(clip_dir / "vfr_late_audio.mp4")
