# Resident Stdio MCP Server vs Cold Subprocess Handoff

- **Host**: `AMD EPYC 7763 64-Core Processor` · `Linux-7.0.0-1024-azure-x86_64-with-glibc2.43` · `CPython 3.14.3`
- **Config**: `sync=False`, `preload_native=False` (native installed: `False`), `rounds=5`, `steal_pct=0.0%`

| Rows | Binary Payload B | Reference B / RPC Wire B | Cold 2-Proc MCP ms | Resident MCP ms (`collect` + `summarize`) | Speedup |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1,740 | 238 / 1163 | 286.982 | 0.764 (0.476 + 0.299) | **375.63x** |
| 10,000 | 170,040 | 240 / 1180 | 290.484 | 6.952 (4.600 + 2.362) | **41.78x** |
| 100,000 | 1,700,040 | 241 / 1187 | 346.180 | 60.553 (40.602 + 19.980) | **5.72x** |
| 1,000,000 | 17,000,040 | 242 / 1194 | 880.020 | 592.121 (393.839 + 197.189) | **1.49x** |
