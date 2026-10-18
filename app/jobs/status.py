"""What a finished job leaves behind, as download links (I7)."""

from app.jobs.render import output_key
from app.storage.base import ObjectStore

# link name -> file name under renders/<job_id>/ (see the keys run_render writes)
RENDER_FILES = {
    "output": "output.mp4",
    "captions_srt": "captions.srt",
    "captions_vtt": "captions.vtt",
    "captions_ass": "captions.ass",
    "preview_720p": "preview_720p.mp4",
    "manifest": "manifest.json",
}


def render_links(store: ObjectStore, job_id: str, expires_s: int) -> dict[str, str]:
    """A presigned URL for each file this render actually made."""
    links: dict[str, str] = {}
    for name, file in RENDER_FILES.items():
        key = output_key(job_id, file)
        if store.exists(key):
            links[name] = store.url(key, expires_s)
    return links
