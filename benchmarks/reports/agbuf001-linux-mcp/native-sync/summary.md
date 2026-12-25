# Resident Stdio MCP Server vs Cold Subprocess Handoff

- **Host**: `AMD EPYC 7763 64-Core Processor` · `Linux-7.0.0-1024-azure-x86_64-with-glibc2.43` · `CPython 3.14.3`
- **Config**: `sync=True`, `preload_native=True` (native installed: `True`), `rounds=5`, `steal_pct=0.0%`

| Rows | Binary Payload B | Reference B / RPC Wire B | Cold 2-Proc MCP ms | Resident MCP ms (`collect` + `summarize`) | Speedup |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1,740 | 238 / 1163 | 288.734 | 1.278 (1.033 + 0.245) | **225.93x** |
| 10,000 | 170,040 | 240 / 1180 | 290.723 | 4.590 (2.913 + 1.345) | **63.34x** |
| 100,000 | 1,700,040 | 241 / 1187 | 312.885 | 28.717 (17.884 + 10.855) | **10.9x** |
| 1,000,000 | 17,000,040 | 242 / 1194 | 553.022 | 270.913 (164.452 + 106.088) | **2.04x** |
