/* Static AudioWorkletProcessor for 16 kHz mono int16 PCM streaming (STRICT_LOCAL_CSP). */

class SushiPcm16Processor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._targetRate = 16000;
    this._chunkSamples = 512;
    this._pending = [];
    this._phase = 0;
  }

  process(inputs) {
    const input = inputs && inputs[0];
    if (!input || !input[0] || input[0].length === 0) {
      return true;
    }
    const channel = input[0];
    const inRate = typeof sampleRate === "number" && sampleRate > 0 ? sampleRate : 48000;
    const ratio = inRate / this._targetRate;

    if (ratio <= 1.001 && ratio >= 0.999) {
      for (let i = 0; i < channel.length; i++) {
        const clamped = Math.max(-1, Math.min(1, channel[i]));
        this._pending.push(clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767));
      }
    } else {
      let pos = this._phase;
      while (pos < channel.length) {
        const idx0 = Math.floor(pos);
        const idx1 = Math.min(channel.length - 1, idx0 + 1);
        const frac = pos - idx0;
        const sample = channel[idx0] * (1 - frac) + channel[idx1] * frac;
        const clamped = Math.max(-1, Math.min(1, sample));
        this._pending.push(clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767));
        pos += ratio;
      }
      this._phase = pos - channel.length;
    }

    while (this._pending.length >= this._chunkSamples) {
      const slice = this._pending.splice(0, this._chunkSamples);
      const pcm = new Int16Array(slice.length);
      for (let i = 0; i < slice.length; i++) {
        pcm[i] = slice[i];
      }
      this.port.postMessage(pcm.buffer, [pcm.buffer]);
    }
    return true;
  }
}

registerProcessor("sushi-pcm16-processor", SushiPcm16Processor);
