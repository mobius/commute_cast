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
