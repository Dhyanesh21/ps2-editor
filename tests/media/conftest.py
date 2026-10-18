import os
import shutil
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def ffmpeg_required() -> None:
    # Same policy as tests/unit/conftest.py: `make test` sets REQUIRE_INTEGRATION=1, so a missing
    # ffmpeg fails there instead of passing on a silent skip.
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    reason = "ffmpeg/ffprobe not found on PATH"
    if os.environ.get("REQUIRE_INTEGRATION") == "1":
        pytest.fail(f"ffmpeg tests required but {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="session")
def clip_dir(tmp_path_factory: pytest.TempPathFactory, ffmpeg_required: None) -> Path:
    return tmp_path_factory.mktemp("render_clips")
