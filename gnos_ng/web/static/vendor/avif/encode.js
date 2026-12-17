// Browser-ready single-threaded AVIF WASM encoder (offline, no bundler/CDN).
import { defaultOptions } from './meta.js';
import { initEmscriptenModule } from './utils.js';
import avifEncoderFactory from './codec_init.js';

let emscriptenModule;

export async function init(moduleOptionOverrides) {
    if (!emscriptenModule) {
        const opts = {
            locateFile: (path) => new URL(path, import.meta.url).href,
            ...(moduleOptionOverrides || {}),
        };
        emscriptenModule = initEmscriptenModule(avifEncoderFactory, undefined, opts);
    }
    return emscriptenModule;
}

export default async function encode(data, options = {}) {
    await init();
    const _options = { ...defaultOptions, ...options };
    const module = await emscriptenModule;
    const output = module.encode(
        new Uint8Array(data.data.buffer, data.data.byteOffset, data.data.byteLength),
        data.width,
        data.height,
        _options,
    );
    if (!output) {
        throw new Error('AVIF encoding error.');
    }
    return output.buffer;
}
