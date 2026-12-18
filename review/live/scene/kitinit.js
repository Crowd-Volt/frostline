// CanvasKit started in a tile's worker from the module the page compiled once (renderer.js loadCanvasKit). CanvasKit 0.42's
// loader takes no module (it ignores instantiateWasm and wasmBinary): it fetches canvaskit.wasm itself and instantiates
// what comes. While it starts, its fetch of the wasm gets nothing from the link and its instantiateStreaming instantiates the
// page's module. Without this every tile's worker would take the 7 MB again, whole, on one connection: on a slow link minutes.

export async function startCanvasKit(init, module, base, scope = globalThis) {
  const fetch0 = scope.fetch, streaming0 = scope.WebAssembly.instantiateStreaming;
  const wasm = new URL('canvaskit.wasm', base).href;
  scope.fetch = (url, opts) => (new URL(String(url), base).href === wasm ? Promise.resolve(new Response(null))
                                                                        : fetch0.call(scope, url, opts));
  scope.WebAssembly.instantiateStreaming = async (response, imports) => {
    await response;
    return { module, instance: await scope.WebAssembly.instantiate(module, imports) };
  };
  try {
    return await init({ locateFile: f => base + f });
  } finally {
    scope.fetch = fetch0; scope.WebAssembly.instantiateStreaming = streaming0;
  }
}
