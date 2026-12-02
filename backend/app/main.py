"""HTTP API for the studio frontend."""

import json
import shutil
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import dsp, generators, producer, store, studio
from .traditions import SCALES

app = FastAPI(title="Yonas AI Music Studio")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(studio.StudioError)
@app.exception_handler(dsp.OpError)
async def _studio_error(_: Request, exc: Exception):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(KeyError)
async def _not_found(_: Request, exc: KeyError):
    return JSONResponse(status_code=404, content={"detail": str(exc).strip("'\"")})


def _project(pid: str) -> dict:
    return store.load(pid)


# ---------------------------------------------------------------- meta & projects


@app.get("/api/meta")
def meta():
    ok, reason = producer.available()
    return {
        "ai_available": ok, "ai_unavailable_reason": reason, "model": producer.MODEL,
        "ops": {name: {"description": d, "params": {p: {"type": t.__name__, "default": None if v is dsp.REQUIRED else v, "description": pd}
                                                   for p, (t, v, pd) in spec.items()}} for name, (d, spec, _) in dsp.OPS.items()},
        "drum_styles": {k: v["desc"] for k, v in generators.DRUM_STYLES.items()},
        "instruments": generators.INSTRUMENTS,
        "scales": list(SCALES),
    }


@app.get("/api/projects")
def list_projects():
    return store.list_projects()


@app.post("/api/projects")
def create_project(file: UploadFile = File(...)):
    suffix = Path(file.filename or "upload").suffix[:10]
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = Path(tmp.name)
    try:
        return studio.create_project(tmp_path, file.filename or "Untitled")
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        tmp_path.unlink(missing_ok=True)


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _project(pid)


class Rename(BaseModel):
    name: str


@app.patch("/api/projects/{pid}")
def rename_project(pid: str, body: Rename):
    with store.edit(pid) as p:
        p["name"] = body.name.strip()[:80] or p["name"]
        return p


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _project(pid)
    shutil.rmtree(store.project_dir(pid))
    return {"ok": True}


# ---------------------------------------------------------------- audio files


def _wav(path: Path) -> FileResponse:
    if not path.exists():
        raise HTTPException(404, "audio not found")
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-cache"})


@app.get("/api/projects/{pid}/audio/{stem}")
def stem_audio(pid: str, stem: str):
    project = _project(pid)
    return _wav(studio.source_path(pid, project, stem.removesuffix(".wav")))


@app.post("/api/projects/{pid}/stems")
def separate(pid: str):
    _project(pid)
    return studio.start_stems(pid, wait=False)


# ---------------------------------------------------------------- samples


class RegionSample(BaseModel):
    start: float
    end: float
    stem: str = "mix"
    name: str | None = None
    snap: bool = True


@app.post("/api/projects/{pid}/samples")
def create_sample(pid: str, body: RegionSample):
    sample = studio.create_region_sample(pid, body.start, body.end, body.stem, body.name, "user", body.snap)
    src = sample["source"]
    if studio.stem_levels(pid, src["start"], src["end"]).get(src["stem"], 0) < studio.SILENT_DB:
        sample = {**sample, "warning": f"The {src['stem']} stem is nearly silent in this region. Try another stem or the original mix."}
    return sample


class Process(BaseModel):
    operations: list[dict]
    mode: str = "variant"
    name: str | None = None


@app.post("/api/projects/{pid}/samples/{sid}/process")
def process(pid: str, sid: str, body: Process):
    return studio.process_sample(pid, sid, body.operations, body.mode, body.name, "user")


class SampleUpdate(BaseModel):
    name: str | None = None
    notes: str | None = None
    start: float | None = None
    end: float | None = None
    ops: list[dict] | None = None
    remove_op_indices: list[int] | None = None
    color: str | None = None


@app.patch("/api/projects/{pid}/samples/{sid}")
def patch_sample(pid: str, sid: str, body: SampleUpdate):
    return studio.update_sample(pid, sid, **body.model_dump())


@app.delete("/api/projects/{pid}/samples/{sid}")
def remove_sample(pid: str, sid: str):
    studio.delete_sample(pid, sid)
    return {"ok": True}


@app.get("/api/projects/{pid}/samples/{sid}/audio")
def sample_audio(pid: str, sid: str, download: bool = False):
    path, _ = studio.render_sample(pid, sid)
    if download:
        name = studio.find_sample(_project(pid), sid)["name"]
        return FileResponse(path, media_type="audio/wav", filename=f"{name}.wav")
    return _wav(path)


@app.get("/api/projects/{pid}/samples/{sid}/measure")
def measure(pid: str, sid: str):
    return studio.measure_sample(pid, sid)


@app.post("/api/projects/{pid}/chops")
def chops(pid: str, body: dict):
    return studio.suggest_chops(pid, body["start"], body["end"], int(body.get("count", 4)), body.get("stem", "mix"),
                                created_by="user")


class Drums(BaseModel):
    style: str = "boom_bap"
    bars: int = 4
    bpm: float | None = None
    swing: float | None = None
    kit: str = "synth"


@app.post("/api/projects/{pid}/drums")
def drums(pid: str, body: Drums):
    return studio.generate_drums(pid, body.style, body.bars, body.bpm, body.swing, body.kit)


# ---------------------------------------------------------------- timeline & export


@app.put("/api/projects/{pid}/timeline")
def put_timeline(pid: str, body: dict):
    return studio.replace_timeline(pid, body)


@app.post("/api/projects/{pid}/timeline/clips")
def post_clips(pid: str, body: dict):
    return studio.add_clips(pid, body["clips"])


@app.post("/api/projects/{pid}/export")
def export(pid: str, body: dict):
    return studio.export_mix(pid, body.get("format", "wav"), body.get("name"))


@app.get("/api/projects/{pid}/exports/{name}")
def get_export(pid: str, name: str):
    path = store.project_dir(pid) / "exports" / Path(name).name
    if not path.exists():
        raise HTTPException(404, "export not found")
    return FileResponse(path, filename=path.name)


# ---------------------------------------------------------------- AI producer


class Chat(BaseModel):
    message: str
    ui: dict = {}


@app.post("/api/projects/{pid}/producer")
def producer_chat(pid: str, body: Chat):
    _project(pid)
    ok, reason = producer.available()
    if not ok:
        raise HTTPException(503, reason)
    stream = (json.dumps(e) + "\n" for e in producer.chat(pid, body.message, body.ui))
    return StreamingResponse(stream, media_type="application/x-ndjson")


@app.get("/api/projects/{pid}/producer")
def producer_history(pid: str):
    _project(pid)
    return producer.history(pid)


@app.delete("/api/projects/{pid}/producer")
def producer_reset(pid: str):
    _project(pid)
    producer.reset(pid)
    return {"ok": True}
