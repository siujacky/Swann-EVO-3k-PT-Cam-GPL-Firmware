// The microphone's samples in blocks of 1024 for app.js (which filters, encodes and sends them).
class Mic extends AudioWorkletProcessor {
  constructor() { super(); this.b = new Float32Array(1024); this.n = 0; }
  process(inputs) {
    const x = inputs[0] && inputs[0][0];
    if (!x) return true;
    for (let i = 0; i < x.length; i++) {
      this.b[this.n++] = x[i];
      if (this.n === this.b.length) {
        const chunk = this.b;
        this.port.postMessage(chunk, [chunk.buffer]);
        this.b = new Float32Array(1024);
        this.n = 0;
      }
    }
    return true;
  }
}
registerProcessor('mic', Mic);
