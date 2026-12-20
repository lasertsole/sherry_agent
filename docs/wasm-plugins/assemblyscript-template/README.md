# AssemblyScript custom-ABI plugin template

The custom ABI exports `run_tool(ptr, len)`: the host writes the args JSON at
`ptr`, the plugin calls `host.host_return(result_ptr, result_len)` with the
result JSON. Capability functions (`host_read_file` etc.) are only injected
when declared in `plugin.json`.

Build with AssemblyScript:

```bash
npm install --save-dev assemblyscript
npx asc index.ts --target release --outFile module.wasm --runtime stub \
  --importMemory --exportRuntime
```

Then add `plugin.json` (see `plugin.json` in this directory) and install the
directory via the asset library WASM plugins tab.
