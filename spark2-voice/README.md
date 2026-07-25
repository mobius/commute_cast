# Spark2 Local Voice

OpenAI-compatible local ASR/TTS service for the DGX Spark voice node.

Endpoints:

- `GET /health`
- `POST /v1/audio/transcriptions`
- `POST /v1/audio/speech`

The first request downloads and warms the relevant model. Model data persists
under `./models`.
