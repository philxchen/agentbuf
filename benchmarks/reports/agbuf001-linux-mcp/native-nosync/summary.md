# Resident Stdio MCP Server vs Cold Subprocess Handoff

- **Host**: `AMD EPYC 7763 64-Core Processor` · `Linux-7.0.0-1024-azure-x86_64-with-glibc2.43` · `CPython 3.14.3`
- **Config**: `sync=False`, `preload_native=True` (native installed: `True`), `rounds=5`, `steal_pct=0.0%`

| Rows | Binary Payload B | Reference B / RPC Wire B | Cold 2-Proc MCP ms | Resident MCP ms (`collect` + `summarize`) | Speedup |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 1,740 | 238 / 1163 | 287.919 | 0.693 (0.449 + 0.240) | **415.47x** |
| 10,000 | 170,040 | 240 / 1180 | 289.373 | 3.370 (2.121 + 1.275) | **85.87x** |
| 100,000 | 1,700,040 | 241 / 1187 | 312.653 | 26.606 (16.104 + 10.432) | **11.75x** |
| 1,000,000 | 17,000,040 | 242 / 1194 | 541.528 | 252.750 (151.788 + 101.184) | **2.14x** |
