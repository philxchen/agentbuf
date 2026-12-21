"""Optional lean C++23 packing accelerator for AgentBuf."""

from ._native import pack_batch, pack_record

__all__ = ["pack_batch", "pack_record"]
