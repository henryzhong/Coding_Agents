"""Demo target project: a minimal FastAPI service (vulnerable pins on purpose)."""

from fastapi import FastAPI

app = FastAPI(title="demo-api")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return {"service": "demo-api", "version": "0.1.0"}