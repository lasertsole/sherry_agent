// Custom-ABI plugin: echo the args JSON back through host_return.
// Build: asc index.ts --target release --outFile module.wasm --runtime stub --exportRuntime

@external("host", "host_return")
declare function hostReturn(ptr: usize, len: usize): void;

export function run_tool(ptr: usize, len: usize): void {
  // The args JSON lives at ptr..ptr+len in linear memory. For a pure echo we
  // pass the same slice straight back; real plugins parse and transform it.
  hostReturn(ptr, len);
}
