from pydantic import SecretStr
from pydantic_settings import BaseSettings

from app.media.data_warnings import DataRules
from app.media.sentences import SentenceRules

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"


class MediaSettings(BaseSettings):
    """Read from the environment (SILENCE_NOISE_DB, STT_PROVIDER, DEEPGRAM_API_KEY, and so on).

    These control silence *detection* only; the 250 ms silence shortening is a resolver rule.
    """

    silence_noise_db: int = -30
    silence_min_ms: int = 300
    media_tool_timeout_s: int = 600
    # RQ kills an intake job after this long (its own default is 180 s). It must outlast the
    # stages together: normalise runs several tools, then speech to text.
    intake_job_timeout_s: int = 3600
    # RQ kills a render job after this long. A render is one ffmpeg run plus the upload.
    render_job_timeout_s: int = 3600
    # Where an upload waits for its intake job (ADR-0010). The api and the worker must both see
    # it: compose mounts one shared volume at /uploads in both.
    upload_spool_dir: str = "/tmp/incubrix-uploads"

    # Speech to text. An empty STT_PROVIDER means: deepgram if a key is set, otherwise the mock.
    stt_provider: str = ""
    stt_model: str = "nova-2"  # ADR-0002: nova-3 drops filler words on our recordings
    stt_base_url: str = ""  # where the audio goes; empty = Deepgram's own address
    deepgram_api_key: SecretStr = SecretStr("")
    stt_mock_fixture: str = "tests/fixtures/deepgram_sample.json"
    stt_timeout_s: int = 600
    deepgram_mip_opt_out: bool = True  # True = Deepgram may not keep our audio to train models
    # Cost estimate in the render manifest only. 0.0043 is what our own nova-2 request was billed
    # (Console, 2026-10-18: $0.08951 for 1248 s) and the pre-recorded Nova-3 monolingual rate on
    # deepgram.com/pricing. That page no longer lists nova-2 batch. See SOURCES.md.
    stt_usd_per_minute: float = 0.0043

    # Topic search (A2c, ADR-0011). An empty EMBEDDER means: onnx if the model file is there,
    # otherwise the mock. The image bakes all-MiniLM-L6-v2 into /models at build time.
    embedder: str = ""
    embed_model_dir: str = "/models/all-MiniLM-L6-v2"

    # Sentence segmentation bounds (rule version 1); the values used are recorded in each index.
    sentence_max_words: int = 40
    sentence_max_ms: int = 15000
    sentence_min_words: int = 3

    # Transcript data warnings (O1b, O1d, ADR-0014): reported, never acted on.
    # The bounds are checked by DataRules, as SentenceRules checks its own.
    low_confidence_threshold: float = 0.5
    label_swap_max_words: int = 2
    label_swap_max_gap_ms: int = 250

    def data_rules(self) -> DataRules:
        return DataRules(
            low_confidence=self.low_confidence_threshold,
            swap_max_words=self.label_swap_max_words,
            swap_max_gap_ms=self.label_swap_max_gap_ms,
        )

    def sentence_rules(self) -> SentenceRules:
        return SentenceRules(
            max_words=self.sentence_max_words,
            max_ms=self.sentence_max_ms,
            min_words=self.sentence_min_words,
        )
