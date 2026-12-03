# Training `hey_sushi.onnx` for ₹0 (Free Colab / `openWakeWord` Pipeline)

Project Sushi runs a zero-`sklearn`, zero-`tflite-runtime` 3-stage ONNX wake pipeline directly on `onnxruntime`:

1. `data/models/melspectrogram.onnx` (openWakeWord v0.5.1 base feature extractor)
2. `data/models/embedding_model.onnx` (openWakeWord v0.5.1 speech embedding model)
3. `data/models/hey_sushi.onnx` (your custom wake-word classifier)

If `data/models/hey_sushi.onnx` is not present, Sushi automatically logs a warning and keeps **Double-Clap DSP** active with zero crash.

---

## Step 1 — Provision Base ONNX Models (₹0)

```powershell
uv run python scripts/download_voice_models.py
```

This downloads `silero_vad.onnx`, `melspectrogram.onnx`, `embedding_model.onnx`, and `en_US-lessac-low.onnx` (+ `.onnx.json`) into gitignored `data/models/`.

---

## Step 2 — Synthesize & Train `hey_sushi.onnx` in Free Google Colab

1. Open the official **openWakeWord Automatic Model Training Colab** (free T4 GPU, ₹0).
2. Set:
   - `target_phrase`: `"hey sushi"`
   - `model_name`: `"hey_sushi"`
   - `n_samples`: `3000`–`5000` synthetic Piper/VITS samples (fast ~15 min on free Colab T4)
   - `false_activation_penalty`: `1500`
3. Export the ONNX classifier (`hey_sushi.onnx`) — **not** `.tflite`.
4. Copy the exported file to:

```text
data/models/hey_sushi.onnx
```

(Or set `SUSHI_WAKEWORD_MODEL=path/to/hey_sushi.onnx` in `.env`.)

---

## Step 3 — Verify Locally Against a WAV Fixture

```powershell
uv run python scripts/verify_wake_word.py tests/fixtures/hey_sushi_sample.wav --model data/models/hey_sushi.onnx
```

Adjust `SUSHI_WAKEWORD_THRESHOLD=0.5` and `SUSHI_WAKEWORD_COOLDOWN_S=2.0` in `.env` if needed.
