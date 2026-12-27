// WASM plugin management transport. Paths mirror the Robyn routes in
// server/trigger/http/wasm_plugins.py (no /api prefix).

export interface WasmPluginInfo {
  name: string;
  version?: string;
  description?: string;
  language?: string;
  module?: string;
  capabilities?: Record<string, string[]>;
  metadata?: Record<string, unknown>;
  timeout_ms?: number | null;
  enabled: boolean;
  healthy: boolean;
  error?: string;
}

export async function listWasmPlugins(): Promise<{
  success: boolean;
  plugins: WasmPluginInfo[];
}> {
  return fetchApiPayload<{ success: boolean; plugins: WasmPluginInfo[] }>({ url: '/wasm-plugins', method: 'get' });
}

export async function uploadWasmPlugin(payload: {
  name: string;
  manifest: string;
  module: File;
}): Promise<{ success: boolean; message?: string }> {
  const form = new FormData();
  form.append('plugin.json', new Blob([payload.manifest], { type: 'application/json' }), 'plugin.json');
  form.append('module', payload.module, payload.module.name || 'module.wasm');
  form.append('name', payload.name);
  return fetchApiPayload<{ success: boolean; message?: string }>({
    url: '/wasm-plugins/upload',
    opts: form,
    method: 'post',
    contentType: 'multipart/form-data'
  });
}

export async function toggleWasmPlugin(
  name: string,
  enabled: boolean
): Promise<{ success: boolean; name: string; enabled: boolean; message?: string }> {
  return fetchApiPayload<{ success: boolean; name: string; enabled: boolean; message?: string }>({
    url: `/wasm-plugins/${encodeURIComponent(name)}/toggle`,
    opts: { enabled },
    method: 'post'
  });
}

export async function deleteWasmPlugin(name: string): Promise<{ success: boolean; message?: string }> {
  return fetchApiPayload<{ success: boolean; message?: string }>({
    url: `/wasm-plugins/${encodeURIComponent(name)}`,
    method: 'delete'
  });
}

export async function testWasmPlugin(
  name: string,
  args: Record<string, unknown>
): Promise<{ success: boolean; result?: Record<string, unknown>; message?: string }> {
  return fetchApiPayload<{ success: boolean; result?: Record<string, unknown>; message?: string }>({
    url: `/wasm-plugins/${encodeURIComponent(name)}/test`,
    opts: { args },
    method: 'post'
  });
}
