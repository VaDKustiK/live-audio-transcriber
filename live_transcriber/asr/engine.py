from __future__ import annotations

import numpy as np

from ..paths import ModelFiles

COMPUTE_MODES = ("cpu", "cuda", "directml", "coreml")


def provider_for(compute_mode: str) -> str:
    mode = (compute_mode or "cpu").lower()
    if mode not in COMPUTE_MODES:
        return "cpu"
    return mode


class AsrEngine:


    def __init__(self, files: ModelFiles, compute_mode: str = "cpu", num_threads: int = 4, debug: bool = False):
        import sherpa_onnx

        provider = provider_for(compute_mode)
        kwargs = dict(
            encoder=str(files.encoder),
            decoder=str(files.decoder),
            joiner=str(files.joiner),
            tokens=str(files.tokens),
            num_threads=max(1, int(num_threads)),
            sample_rate=16000,
            feature_dim=128,
            decoding_method="greedy_search",
            model_type="nemo_transducer",
            provider=provider,
            debug=bool(debug),
        )
        if files.bpe_vocab is not None:
            kwargs["bpe_vocab"] = str(files.bpe_vocab)
        try:
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)
        except TypeError:
            kwargs.pop("bpe_vocab", None)
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)
        self.provider = provider

    def decode(self, samples: np.ndarray) -> str:
        x = np.ascontiguousarray(samples, dtype=np.float32).reshape(-1)
        if x.size < 160:
            return ""
        stream = self._recognizer.create_stream()
        stream.accept_waveform(16000, x)
        self._recognizer.decode_stream(stream)
        text = stream.result.text
        return text.strip() if text else ""
