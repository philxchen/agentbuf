## Benchmark Stability & Paired Summary

- **Host**: `cpu_count=2`, `steal_pct=0.0%`, `loadavg=[1.2802734375, 1.08056640625, 0.52734375]`

### Cross-Format Series Stability & Paired Pure vs Auto-Native Speedup
- Max binary drift (`first` vs `repeat`): `24.86%`; max handoff drift: `37.07%`

| Case | Rows | Pack Pure (ms) | Pack Native (ms) | Speedup | Read+Sum Pure (ms) | Read+Sum Native (ms) | Speedup |
|---|---:|---:|---:|---:|---:|---:|---:|
| small | 10000 | 1.820 | 1.833 | 0.99x | 0.512 | 0.500 | 1.02x |
| small | 1000 | 0.187 | 0.187 | 1.0x | 0.098 | 0.094 | 1.04x |
| small | 100000 | 15.861 | 4.957 | 3.2x | 4.640 | 1.512 | 3.07x |
| large | 100000 | 16.063 | 5.398 | 2.98x | 4.893 | 1.728 | 2.83x |
| small | 100 | 0.060 | 0.057 | 1.05x | 0.055 | 0.052 | 1.06x |
| mixed | 100000 | 31.391 | 6.398 | 4.91x | 8.148 | 1.937 | 4.21x |

| Handoff Rows | Publish Pure (ms) | Publish Native (ms) | Speedup | Wall Pure (ms) | Wall Native (ms) | Speedup |
|---:|---:|---:|---:|---:|---:|---:|
| 10000 | 3.413 | 3.296 | 1.04x | 169.440 | 167.798 | 1.01x |
| 1000000 | 357.448 | 215.404 | 1.66x | 636.749 | 408.812 | 1.56x |
| 100000 | 31.377 | 20.552 | 1.53x | 204.731 | 187.668 | 1.09x |
| 100 | 0.978 | 0.902 | 1.08x | 164.901 | 165.386 | 1.0x |

### Jitter Warnings (25)
- binary_drift pure small n=1000 verify_ms drift=-15.05%
- binary_drift pure small n=1000 sum_ms IQR=22.10%
- binary_drift pure small n=1000 read_sum_ms drift=-15.86%
- binary_drift pure small n=100 sum_ms drift=-18.27%
- binary_drift pure small n=100 pack_ms drift=-16.39%
- binary_drift pure small n=100 sum_ms drift=-19.04%
- binary_drift pure small n=100 sum_ms IQR=20.53%
- binary_drift native small n=1000 sum_ms IQR=35.66%
- binary_drift native small n=100 pack_ms drift=+18.99%
- binary_drift native small n=100 sum_ms drift=+24.86%
- binary_drift native small n=100 read_sum_ms drift=+18.04%
- binary_drift native small n=100 verify_ms IQR=27.00%
- binary_drift native small n=100 read_sum_ms IQR=27.79%
- handoff_drift pure arrow n=100 publish_ms drift=+19.59%
- handoff_drift pure arrow n=100 publish_ms IQR=48.57%
- handoff_drift pure arrow n=10000 publish_ms IQR=26.45%
- handoff_drift pure agentbuf n=100000 publish_ms IQR=22.01%
- handoff_drift native arrow n=100000 publish_ms IQR=24.24%
- handoff_drift native arrow n=100 publish_ms drift=+37.07%
- handoff_drift native arrow n=100 publish_ms IQR=53.04%
- handoff_drift native arrow n=100 verify_ms drift=+31.98%
- handoff_drift native arrow n=100 verify_ms IQR=25.19%
- handoff_drift native arrow n=100 single_ms drift=+15.48%
- handoff_drift native arrow n=10000 publish_ms drift=-25.06%
- handoff_drift native arrow n=10000 publish_ms IQR=23.56%
