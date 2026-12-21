"""Optional lean C++23 native accelerator for AgentBuf."""

from ._native import (
    all_finite_doubles,
    iter_column,
    iter_scan,
    pack_batch,
    pack_record,
    pack_seq,
)

__all__ = [
    "all_finite_doubles",
    "iter_column",
    "iter_scan",
    "pack_batch",
    "pack_record",
    "pack_seq",
]
