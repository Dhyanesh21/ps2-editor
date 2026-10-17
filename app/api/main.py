from fastapi import FastAPI

app = FastAPI(title="IncuBrix PS2 editor")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
