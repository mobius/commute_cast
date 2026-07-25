from __future__ import annotations

import io
import os
import tempfile
import threading
from typing import Annotated

import soundfile as sf
import torch
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from kokoro import KPipeline
from transformers import pipeline


app = FastAPI(title="Spark2 Local Voice", version="0.1.0")
device = 0 if torch.cuda.is_available() else -1
asr_model_name = os.getenv("ASR_MODEL", "openai/whisper-large-v3-turbo")
default_language = os.getenv("ASR_LANGUAGE", "").strip() or None
default_voice = os.getenv("TTS_DEFAULT_VOICE", "zf_xiaobei")

_asr = None
_tts: dict[str, KPipeline] = {}
_model_lock = threading.Lock()


def get_asr():
    global _asr
    with _model_lock:
        if _asr is None:
            dtype = torch.float16 if torch.cuda.is_available() else torch.float32
            _asr = pipeline(
                "automatic-speech-recognition",
                model=asr_model_name,
                torch_dtype=dtype,
                device=device,
                model_kwargs={"low_cpu_mem_usage": True},
            )
    return _asr


def get_tts(language_code: str) -> KPipeline:
    lang = "z" if language_code.lower().startswith("zh") else "a"
    with _model_lock:
        if lang not in _tts:
            _tts[lang] = KPipeline(lang_code=lang)
    return _tts[lang]


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "ok": True,
        "gpu": torch.cuda.is_available(),
        "gpu_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "asr_model": asr_model_name,
        "asr_loaded": _asr is not None,
        "tts_languages_loaded": sorted(_tts),
    }


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: Annotated[UploadFile, File()],
    model: Annotated[str, Form()] = "whisper-large-v3-turbo",
    language: Annotated[str | None, Form()] = None,
) -> dict[str, str]:
    del model
    suffix = os.path.splitext(file.filename or "")[1] or ".webm"
    payload = await file.read()
    if not payload:
        raise HTTPException(400, "empty audio file")
    with tempfile.NamedTemporaryFile(suffix=suffix) as audio_file:
        audio_file.write(payload)
        audio_file.flush()
        options = {}
        selected_language = language or default_language
        if selected_language:
            options["language"] = selected_language
        result = get_asr()(audio_file.name, generate_kwargs=options)
    return {"text": str(result.get("text", "")).strip()}


@app.post("/v1/audio/speech")
async def speech(
    input: Annotated[str, Form()],
    model: Annotated[str, Form()] = "kokoro",
    voice: Annotated[str, Form()] = default_voice,
    language: Annotated[str, Form()] = "zh",
    speed: Annotated[float, Form()] = 1.0,
) -> Response:
    del model
    if not input.strip():
        raise HTTPException(400, "input must not be empty")
    chunks = []
    sample_rate = 24000
    for _, _, audio in get_tts(language)(input, voice=voice, speed=max(0.7, min(speed, 1.3))):
        chunks.extend(audio.tolist())
    output = io.BytesIO()
    sf.write(output, chunks, sample_rate, format="WAV")
    return Response(output.getvalue(), media_type="audio/wav")
