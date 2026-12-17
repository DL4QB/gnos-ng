// Offline Codec2 (FreeDV) WASM encoder & decoder for browser (Linux & Windows).
// Wraps c2enc.js/c2enc.wasm and c2dec.js/c2dec.wasm without CDN or bundler.

const MAGIC = [0x43, 0x32]; // "C2" + 2-byte big-endian mode (e.g. 2400 -> 0x0960)
const DEFAULT_MODE = 2400;

function loadScriptOnce(url, globalName) {
  if (globalThis[globalName]) return Promise.resolve(globalThis[globalName]);
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = url;
    s.onload = () => {
      if (globalThis[globalName]) resolve(globalThis[globalName]);
      else reject(new Error(`${globalName} not loaded`));
    };
    s.onerror = () => reject(new Error(`Failed to load ${url}`));
    document.head.appendChild(s);
  });
}

function int16ToRawBytes(int16) {
  const out = new Uint8Array(int16.length * 2);
  const view = new DataView(out.buffer);
  for (let i = 0; i < int16.length; i++) {
    view.setInt16(i * 2, int16[i], true);
  }
  return out;
}

export function pcmToWavBlob(rawPcmBytes, sampleRate = 8000) {
  const dataLen = rawPcmBytes.length;
  const wav = new Uint8Array(44 + dataLen);
  const v = new DataView(wav.buffer);
  const str = (off, s) => { for (let i = 0; i < s.length; i++) wav[off + i] = s.charCodeAt(i); };
  str(0, "RIFF");
  v.setUint32(4, 36 + dataLen, true);
  str(8, "WAVE");
  str(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); // PCM
  v.setUint16(22, 1, true); // Mono
  v.setUint32(24, sampleRate, true);
  v.setUint32(28, sampleRate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  str(36, "data");
  v.setUint32(40, dataLen, true);
  wav.set(rawPcmBytes, 44);
  return new Blob([wav], { type: "audio/wav" });
}

export async function encodeCodec2(int16Pcm, mode = DEFAULT_MODE) {
  const encUrl = new URL("./c2enc.js", import.meta.url).href;
  const createC2Enc = await loadScriptOnce(encUrl, "createC2Enc");
  const raw = int16ToRawBytes(int16Pcm);
  const bitBytes = await new Promise((resolve, reject) => {
    const mod = {
      locateFile: (p) => new URL(p, import.meta.url).href,
      arguments: [String(mode), "input.raw", "output.bit"],
      preRun: () => mod.FS.writeFile("input.raw", raw),
      postRun: () => {
        try {
          resolve(mod.FS.readFile("output.bit", { encoding: "binary" }));
        } catch (err) {
          reject(err);
        }
      },
      onAbort: (why) => reject(new Error(String(why || "c2enc abort"))),
    };
    createC2Enc(mod);
  });
  const m = Number(mode) || DEFAULT_MODE;
  const out = new Uint8Array(4 + bitBytes.length);
  out[0] = MAGIC[0];
  out[1] = MAGIC[1];
  out[2] = (m >> 8) & 0xff;
  out[3] = m & 0xff;
  out.set(bitBytes, 4);
  return out;
}

export async function decodeCodec2ToWav(bytes, fallbackMode = DEFAULT_MODE) {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let mode = Number(fallbackMode) || DEFAULT_MODE;
  let payload = arr;
  if (arr.length > 4 && arr[0] === MAGIC[0] && arr[1] === MAGIC[1]) {
    mode = (arr[2] << 8) | arr[3];
    payload = arr.subarray(4);
  }
  const decUrl = new URL("./c2dec.js", import.meta.url).href;
  const createC2Dec = await loadScriptOnce(decUrl, "createC2Dec");
  const rawPcm = await new Promise((resolve, reject) => {
    const mod = {
      locateFile: (p) => new URL(p, import.meta.url).href,
      arguments: [String(mode), "input.bit", "output.raw"],
      preRun: () => mod.FS.writeFile("input.bit", payload),
      postRun: () => {
        try {
          resolve(mod.FS.readFile("output.raw", { encoding: "binary" }));
        } catch (err) {
          reject(err);
        }
      },
      onAbort: (why) => reject(new Error(String(why || "c2dec abort"))),
    };
    createC2Dec(mod);
  });
  return pcmToWavBlob(rawPcm, 8000);
}
