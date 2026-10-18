from fastapi import FastAPI

from app.api.storage_deps import storage_lifespan

app = FastAPI(title="IncuBrix PS2 editor", lifespan=storage_lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
