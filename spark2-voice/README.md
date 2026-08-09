# Spark2 Local Voice

OpenAI-compatible local ASR/TTS service for the DGX Spark voice node. It uses
Whisper Large V3 Turbo for ASR and `Qwen3-TTS-12Hz-0.6B-CustomVoice` for TTS.

Endpoints:

- `GET /health`
- `POST /v1/audio/transcriptions`
- `POST /v1/audio/speech`

The first request downloads and warms the relevant model. Model data persists
under `./models`.

Available voices are `Vivian`, `Serena`, `Uncle_Fu`, `Dylan`, `Eric`, `Ryan`,
`Aiden`, `Ono_Anna`, and `Sohee`.

## Next-generation sidecar

`compose.next.yaml` starts a blue/green candidate on port `8791` without
replacing the stable service on `8790`. It uses Qwen3-ASR 1.7B, the Qwen3
ForcedAligner, Qwen3-TTS 1.7B, and optionally pyannote Community-1. If
pyannote cannot be loaded (for example, its model terms have not been accepted
for the supplied `HF_TOKEN`), speaker assignment falls back to WavLM.

```bash
docker compose -f compose.next.yaml up -d --build
curl -fsS http://localhost:8791/health
```
