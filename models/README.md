# JARVIS Local Speech and AI Models Directory

This directory stores downloaded local voice models, Faster-Whisper weights, and wake-word configurations.

## Faster-Whisper Models

Faster-Whisper downloads models on-demand to standard Hugging Face cache or local cache:
- `tiny` (~75 MB VRAM / RAM) - Fastest, lower accuracy on complex multilingual speech.
- `base` (~145 MB VRAM / RAM) - **Recommended Default** for everyday multilingual speech and CPU inference.
- `small` (~460 MB VRAM / RAM) - Excellent balance for Tamil, Hindi, Japanese, and European languages.
- `medium` (~1.5 GB VRAM / RAM) - High precision for code-switching and dense dialects.
- `large-v3` (~3.1 GB VRAM / RAM) - Highest multilingual accuracy; recommended for CUDA GPU systems.

## Local Piper Voice Models (Optional)

If Piper TTS is utilized locally, store voice `.onnx` and `.onnx.json` files in:
`models/piper/`

## Privacy Guarantee

JARVIS only downloads speech models upon explicit user selection or configuration in `.env`. No model files are transmitted externally.
