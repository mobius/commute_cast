from __future__ import annotations

import io
import os
import subprocess
import tempfile
import threading
from typing import Annotated

import soundfile as sf
import torch
import torch.nn.functional as F
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from qwen_tts import Qwen3TTSModel
from transformers import AutoFeatureExtractor, AutoModelForAudioXVector, pipeline


app = FastAPI(title="Spark2 Local Voice", version="0.1.0")
device = 0 if torch.cuda.is_available() else -1
asr_model_name = os.getenv("ASR_MODEL", "openai/whisper-large-v3-turbo")
speaker_model_name = os.getenv("SPEAKER_MODEL", "microsoft/wavlm-base-plus-sv")
speaker_threshold = float(os.getenv("SPEAKER_THRESHOLD", "0.72"))
default_language = os.getenv("ASR_LANGUAGE", "").strip() or None
tts_model_name = os.getenv("TTS_MODEL", "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice")
default_voice = os.getenv("TTS_DEFAULT_VOICE", "Vivian")
supported_voices = {
    "Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric",
    "Ryan", "Aiden", "Ono_Anna", "Sohee",
}

_asr = None
_tts = None
_speaker_extractor = None
_speaker_model = None
_model_lock = threading.Lock()
_inference_lock = threading.Lock()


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


def get_tts() -> Qwen3TTSModel:
    global _tts
    with _model_lock:
        if _tts is None:
            load_args = {
                "device_map": "cuda:0" if torch.cuda.is_available() else "cpu",
                "dtype": torch.bfloat16 if torch.cuda.is_available() else torch.float32,
                "attn_implementation": "sdpa",
            }
            _tts = Qwen3TTSModel.from_pretrained(tts_model_name, **load_args)
    return _tts


def get_speaker_model():
    global _speaker_extractor, _speaker_model
    with _model_lock:
        if _speaker_model is None:
            _speaker_extractor = AutoFeatureExtractor.from_pretrained(speaker_model_name)
            _speaker_model = AutoModelForAudioXVector.from_pretrained(speaker_model_name)
            _speaker_model = _speaker_model.to("cuda:0" if torch.cuda.is_available() else "cpu").eval()
    return _speaker_extractor, _speaker_model


def assign_speakers(audio_path: str, segments: list[dict[str, object]]) -> None:
    """Assign stable hostN labels by clustering WavLM speaker embeddings."""
    if not segments:
        return
    decoded = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", audio_path, "-f", "wav", "-ac", "1", "-ar", "16000", "pipe:1"],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    samples, sample_rate = sf.read(io.BytesIO(decoded), dtype="float32")
    if sample_rate != 16000:
        raise RuntimeError(f"unexpected decoded sample rate: {sample_rate}")
    waveform = torch.from_numpy(samples)
    extractor, model = get_speaker_model()
    clusters: list[torch.Tensor] = []
    counts: list[int] = []
    previous = 0
    for segment in segments:
        start = max(0, int(float(segment["start"]) * 16000))
        end_value = segment.get("end")
        end = min(waveform.numel(), int(float(end_value if end_value is not None else float(segment["start"]) + 3) * 16000))
        clip = waveform[start:end]
        if clip.numel() < 12800:
            segment["speaker"] = f"host{previous}"
            continue
        inputs = extractor(clip.numpy(), sampling_rate=16000, return_tensors="pt")
        values = inputs["input_values"].to(model.device)
        with torch.inference_mode():
            embedding = F.normalize(model(values).embeddings[0].float(), dim=0).cpu()
        if not clusters:
            clusters.append(embedding)
            counts.append(1)
            previous = 0
        else:
            scores = torch.stack([torch.dot(embedding, center) for center in clusters])
            best = int(torch.argmax(scores))
            if float(scores[best]) < speaker_threshold and len(clusters) < 8:
                clusters.append(embedding)
                counts.append(1)
                previous = len(clusters) - 1
            else:
                previous = best
                counts[best] += 1
                clusters[best] = F.normalize(
                    clusters[best] * ((counts[best] - 1) / counts[best]) + embedding / counts[best],
                    dim=0,
                )
        segment["speaker"] = f"host{previous}"


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "ok": True,
        "gpu": torch.cuda.is_available(),
        "gpu_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "asr_model": asr_model_name,
        "asr_loaded": _asr is not None,
        "speaker_model": speaker_model_name,
        "speaker_loaded": _speaker_model is not None,
        "tts_model": tts_model_name,
        "tts_loaded": _tts is not None,
        "tts_default_voice": default_voice,
        "tts_voices": sorted(supported_voices),
    }


def _timestamp(second: float) -> str:
    total = max(0, int(second))
    return f"[{total // 60:02d}:{total % 60:02d}]"


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: Annotated[UploadFile, File()],
    model: Annotated[str, Form()] = "whisper-large-v3-turbo",
    language: Annotated[str | None, Form()] = None,
) -> dict[str, object]:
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
        result = get_asr()(
            audio_file.name,
            generate_kwargs=options,
            return_timestamps=True,
        )
    segments = []
    for chunk in result.get("chunks", []):
        start, end = chunk.get("timestamp", (None, None))
        if start is None:
            continue
        segments.append(
            {
                "start": float(start),
                "end": float(end) if end is not None else None,
                "text": str(chunk.get("text", "")).strip(),
            }
        )
    with tempfile.NamedTemporaryFile(suffix=suffix) as speaker_file:
        speaker_file.write(payload)
        speaker_file.flush()
        with _inference_lock:
            assign_speakers(speaker_file.name, segments)
    timestamped_text = "\n".join(
        f"{_timestamp(segment['start'])} "
        f"{'{' + str(segment['speaker']) + '} ' if index == 0 or segment.get('speaker') != segments[index - 1].get('speaker') else ''}"
        f"{segment['text']}"
        for index, segment in enumerate(segments)
        if segment["text"]
    )
    return {
        "text": str(result.get("text", "")).strip(),
        "timestamped_text": timestamped_text,
        "segments": segments,
    }


@app.post("/v1/audio/speech")
async def speech(
    input: Annotated[str, Form()],
    model: Annotated[str, Form()] = "qwen3-tts",
    voice: Annotated[str, Form()] = default_voice,
    language: Annotated[str, Form()] = "Chinese",
    speed: Annotated[float, Form()] = 1.0,
) -> Response:
    del model, speed
    if not input.strip():
        raise HTTPException(400, "input must not be empty")
    if voice not in supported_voices:
        raise HTTPException(422, f"unsupported voice: {voice}")
    normalized_language = {
        "zh": "Chinese",
        "zh-cn": "Chinese",
        "en": "English",
        "ja": "Japanese",
        "ko": "Korean",
    }.get(language.lower(), language)
    with _inference_lock:
        wavs, sample_rate = get_tts().generate_custom_voice(
            text=input.strip(),
            language=normalized_language,
            speaker=voice,
        )
    output = io.BytesIO()
    sf.write(output, wavs[0], sample_rate, format="WAV")
    return Response(output.getvalue(), media_type="audio/wav")
