// Live από τον browser: μικρόφωνο -> WebSocket -> κάρτα -> πίσω στα ηχεία (ή σε VB-Cable).
// Δουλεύει τοπικά και στο RunPod (wss:// μέσα από το proxy).
"use strict";

const LIVE_SR = 48000;

const INPUT_WORKLET = `
class Chunker extends AudioWorkletProcessor {
  constructor() {
    super();
    this.cap = 48000 * 4; this.buf = new Float32Array(this.cap);
    this.w = 0; this.r = 0; this.n = 0; this.block = 12000; this.on = false;
    this.port.onmessage = (e) => {
      if (e.data.block) this.block = e.data.block;
      if ("on" in e.data) { this.on = e.data.on; this.n = 0; this.r = this.w; }
    };
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch || !this.on) return true;
    for (let i = 0; i < ch.length; i++) {
      this.buf[this.w] = ch[i]; this.w = (this.w + 1) % this.cap;
    }
    this.n = Math.min(this.cap, this.n + ch.length);
    while (this.n >= this.block) {
      const out = new Float32Array(this.block);
      for (let i = 0; i < this.block; i++) { out[i] = this.buf[this.r]; this.r = (this.r + 1) % this.cap; }
      this.n -= this.block;
      this.port.postMessage(out, [out.buffer]);
    }
    return true;
  }
}
registerProcessor("rvc-chunker", Chunker);

class Player extends AudioWorkletProcessor {
  constructor() {
    super();
    this.cap = 48000 * 6; this.buf = new Float32Array(this.cap);
    this.w = 0; this.r = 0; this.n = 0; this.pre = 0; this.started = false; this.tick = 0;
    this.port.onmessage = (e) => {
      if (e.data.pre !== undefined) { this.pre = e.data.pre; return; }
      if (e.data.reset) { this.n = 0; this.r = this.w; this.started = false; return; }
      const c = e.data;
      if (this.n + c.length > this.cap) { this.n = 0; this.r = this.w; this.started = false; }
      for (let i = 0; i < c.length; i++) { this.buf[this.w] = c[i]; this.w = (this.w + 1) % this.cap; }
      this.n += c.length;
      // αν μαζευτεί πολύ καθυστέρηση (π.χ. κόλλησε το δίκτυο), πέτα το παλιό
      if (this.n > this.pre + c.length * 3) { const drop = this.n - (this.pre + c.length); this.r = (this.r + drop) % this.cap; this.n -= drop; }
    };
  }
  process(_i, outputs) {
    const out = outputs[0][0];
    if (!this.started && this.n >= this.pre) this.started = true;
    for (let i = 0; i < out.length; i++) {
      if (this.started && this.n > 0) { out[i] = this.buf[this.r]; this.r = (this.r + 1) % this.cap; this.n--; }
      else { out[i] = 0; if (this.n === 0) this.started = false; }
    }
    for (let c = 1; c < outputs[0].length; c++) outputs[0][c].set(out);
    if (++this.tick % 25 === 0) this.port.postMessage({ buffered: this.n });
    return true;
  }
}
registerProcessor("rvc-player", Player);
`;

class LiveClient {
  constructor(cb) {
    this.cb = cb;           // {status, ready, stats, error, closed, recording}
    this.ws = null;
    this.ctx = null;
    this.sent = [];
    this.rtt = 0;
    this.server = 0;
    this.buffered = 0;
    this.block = 0;
  }

  static async devices() {
    try {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true });
      s.getTracks().forEach((t) => t.stop());
    } catch (e) { /* χωρίς άδεια βλέπουμε μόνο «Προεπιλογή» */ }
    const all = await navigator.mediaDevices.enumerateDevices();
    return {
      inputs: all.filter((d) => d.kind === "audioinput"),
      outputs: all.filter((d) => d.kind === "audiooutput"),
      canSink: typeof AudioContext.prototype.setSinkId === "function" || typeof HTMLMediaElement.prototype.setSinkId === "function",
    };
  }

  async start({ model, params, micId, sinkId }) {
    if (!window.isSecureContext) throw new Error("Ο browser δίνει μικρόφωνο μόνο σε https ή localhost. Άνοιξε τη σελίδα από το https link του RunPod.");
    this.stopped = false;
    this.ctx = new AudioContext({ sampleRate: LIVE_SR, latencyHint: "interactive" });
    const url = URL.createObjectURL(new Blob([INPUT_WORKLET], { type: "application/javascript" }));
    await this.ctx.audioWorklet.addModule(url);
    URL.revokeObjectURL(url);

    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { deviceId: micId ? { exact: micId } : undefined, echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 },
    });
    const src = this.ctx.createMediaStreamSource(this.stream);
    this.anIn = this.ctx.createAnalyser(); this.anIn.fftSize = 2048;
    this.chunker = new AudioWorkletNode(this.ctx, "rvc-chunker");
    const mute = this.ctx.createGain(); mute.gain.value = 0;
    src.connect(this.anIn); src.connect(this.chunker); this.chunker.connect(mute); mute.connect(this.ctx.destination);

    this.player = new AudioWorkletNode(this.ctx, "rvc-player", { outputChannelCount: [2] });
    this.anOut = this.ctx.createAnalyser(); this.anOut.fftSize = 2048;
    this.player.connect(this.anOut);
    await this.setSink(sinkId);
    this.player.port.onmessage = (e) => { if (e.data.buffered !== undefined) this.buffered = e.data.buffered; };

    this.chunker.port.onmessage = (e) => {
      if (this.ws && this.ws.readyState === 1) {
        if (this.ws.bufferedAmount > e.data.byteLength * 4) return;   // δίκτυο πίσω: πέτα, μην μαζεύεις καθυστέρηση
        this.sent.push(performance.now());
        if (this.sent.length > 20) this.sent.shift();
        this.ws.send(e.data);
      }
    };

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    this.ws = new WebSocket(`${proto}//${location.host}${location.pathname.replace(/[^/]*$/, "")}ws/live`);
    this.ws.binaryType = "arraybuffer";
    this.ws.onopen = () => this.ws.send(JSON.stringify({ model, ...params }));
    this.ws.onmessage = (ev) => {
      if (typeof ev.data !== "string") {
        const t0 = this.sent.shift();
        if (t0) this.rtt = this.rtt ? this.rtt * 0.8 + (performance.now() - t0) * 0.2 : performance.now() - t0;
        this.player.port.postMessage(new Float32Array(ev.data));
        return;
      }
      const m = JSON.parse(ev.data);
      if (m.type === "ready") {
        this.block = m.block_frame;
        this.chunker.port.postMessage({ block: m.block_frame, on: true });
        this.player.port.postMessage({ pre: Math.round(m.block_frame * 0.5) });
        this.cb.ready && this.cb.ready(m);
      } else if (m.type === "stats") {
        this.server = m.ms;
        this.cb.stats && this.cb.stats(this.latency(), m.vol);
      } else if (m.type === "config_applied") {
        if (m.block_frame && m.block_frame !== this.block) {
          this.block = m.block_frame;
          this.chunker.port.postMessage({ block: m.block_frame });
          this.player.port.postMessage({ pre: Math.round(m.block_frame * 0.5) });
        }
      } else if (m.type === "status") this.cb.status && this.cb.status(m.message);
      else if (m.type === "recording") this.cb.recording && this.cb.recording(m);
      else if (m.type === "error") this.cb.error && this.cb.error(m.message);
    };
    this.ws.onclose = () => { if (!this.stopped) { this.stop(); this.cb.closed && this.cb.closed(); } };
    this.ws.onerror = () => this.cb.error && this.cb.error("Χάθηκε η σύνδεση με τον server.");
  }

  async setSink(sinkId) {
    if (!this.ctx) return;
    try { this.player.disconnect(); } catch (e) { /* */ }
    this.player.connect(this.anOut);
    if (this.el) { this.el.pause(); this.el.remove(); this.el = null; }
    if (!sinkId || sinkId === "default") {
      if (this.ctx.setSinkId) { try { await this.ctx.setSinkId(""); } catch (e) { /* */ } }
      this.player.connect(this.ctx.destination);
      return;
    }
    if (this.ctx.setSinkId) {
      await this.ctx.setSinkId(sinkId);
      this.player.connect(this.ctx.destination);
      return;
    }
    const dest = this.ctx.createMediaStreamDestination();
    this.player.connect(dest);
    this.el = new Audio(); this.el.srcObject = dest.stream;
    await this.el.setSinkId(sinkId);
    await this.el.play();
  }

  latency() {
    const blockMs = (this.block / LIVE_SR) * 1000;
    const bufMs = (this.buffered / LIVE_SR) * 1000;
    const outMs = ((this.ctx && (this.ctx.outputLatency || 0) + (this.ctx.baseLatency || 0)) || 0) * 1000;
    return { total: blockMs + this.rtt + bufMs + outMs, block: blockMs, rtt: this.rtt, server: this.server, buffer: bufMs + outMs };
  }

  send(obj) { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(obj)); }
  update(changes) { this.send({ type: "config", changes }); }

  stop() {
    this.stopped = true;
    try { this.chunker && this.chunker.port.postMessage({ on: false }); } catch (e) { /* */ }
    if (this.ws) { try { this.ws.close(); } catch (e) { /* */ } this.ws = null; }
    if (this.stream) this.stream.getTracks().forEach((t) => t.stop());
    if (this.el) { this.el.pause(); this.el.remove(); this.el = null; }
    if (this.ctx) { this.ctx.close(); this.ctx = null; }
    this.stream = null; this.sent = []; this.rtt = 0;
  }
}

window.LiveClient = LiveClient;
