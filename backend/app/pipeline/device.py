"""Pick the compute device for model inference.

torch is imported lazily: Module 0 does not install it, and the API must keep
working on machines that only run the web app.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def cuda_available() -> bool:
    try:
        import torch
    except ImportError:
        return False
    return bool(torch.cuda.is_available())


def get_device(preference: str = "auto") -> str:
    """Return "cuda" or "cpu".

    "auto" uses CUDA when present. Asking for "cuda" on a machine without it
    falls back to CPU with a warning rather than crashing, so the same code runs
    locally (CPU) and on Colab (GPU).
    """
    preference = preference.lower()
    if preference not in ("auto", "cpu", "cuda"):
        raise ValueError(f"Unknown device preference {preference!r}")
    if preference == "cpu":
        return "cpu"
    if cuda_available():
        return "cuda"
    if preference == "cuda":
        logger.warning("DEVICE=cuda requested but CUDA is not available; using CPU")
    return "cpu"
