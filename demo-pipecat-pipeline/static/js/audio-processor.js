/**
 * AudioWorklet processor for mic → WebSocket streaming.
 *
 * Receives Float32 frames from the browser mic, downsamples from the
 * hardware sample rate to TARGET_SAMPLE_RATE (16 000 Hz), converts to
 * Int16 PCM, and posts the buffer back to the main thread.
 */

const TARGET_SAMPLE_RATE = 16000;

class MicProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super(options);
    // sampleRate is a global inside AudioWorkletGlobalScope
    this._inputRate = sampleRate;
    this._ratio = this._inputRate / TARGET_SAMPLE_RATE;
    this._buffer = new Float32Array(0);
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;

    const raw = input[0]; // Float32Array, one channel

    // Append incoming samples
    const merged = new Float32Array(this._buffer.length + raw.length);
    merged.set(this._buffer);
    merged.set(raw, this._buffer.length);

    // Downsample to TARGET_SAMPLE_RATE
    const outLen = Math.floor(merged.length / this._ratio);
    const out = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const src = Math.min(Math.floor(i * this._ratio), merged.length - 1);
      const s = Math.max(-1, Math.min(1, merged[src]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }

    // Keep the unused fractional tail
    const used = Math.floor(outLen * this._ratio);
    this._buffer = merged.slice(used);

    if (outLen > 0) {
      this.port.postMessage(out.buffer, [out.buffer]);
    }
    return true;
  }
}

registerProcessor("mic-processor", MicProcessor);
