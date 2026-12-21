from __future__ import annotations

import numpy as np

WINDOW = 512  # 32 ms at 16 kHz


class SileroVad:
    def __init__(self, model_path: str, threads: int = 1):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(threads))
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self._sess = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        inputs = {i.name: i for i in self._sess.get_inputs()}
        self._inputs = inputs
        if "x" in inputs and "h" in inputs and "c" in inputs:
            self._kind = "v4"
            h_shape = [d if isinstance(d, int) else 1 for d in inputs["h"].shape]
            self._h = np.zeros(h_shape, dtype=np.float32)
            self._c = np.zeros(h_shape, dtype=np.float32)
            self._in_name = "x"
        elif "input" in inputs and "state" in inputs:
            self._kind = "v5"
            st_shape = [d if isinstance(d, int) else 1 for d in inputs["state"].shape]
            self._state = np.zeros(st_shape, dtype=np.float32)
            in_shape = inputs["input"].shape
            last = in_shape[-1] if in_shape else None
            self._use_context = isinstance(last, int) and last == WINDOW + 64
            self._context = np.zeros(64, dtype=np.float32)
            self._sr = np.array(16000, dtype=np.int64)
            self._in_name = "input"
        else:
            raise ValueError(f"Unsupported Silero VAD ONNX inputs: {sorted(inputs)}")
        self.window_size = WINDOW

    def reset(self) -> None:
        if self._kind == "v4":
            self._h = np.zeros_like(self._h)
            self._c = np.zeros_like(self._c)
        else:
            self._state = np.zeros_like(self._state)
            self._context = np.zeros_like(self._context)

    def prob(self, frame: np.ndarray) -> float:
        x = np.asarray(frame, dtype=np.float32).reshape(-1)
        if x.size < WINDOW:
            x = np.concatenate((x, np.zeros(WINDOW - x.size, dtype=np.float32)))
        elif x.size > WINDOW:
            x = x[:WINDOW]
        if self._kind == "v4":
            out = self._sess.run(None, {"x": x[None, :], "h": self._h, "c": self._c})
            self._h, self._c = out[1], out[2]
            return float(np.asarray(out[0]).reshape(-1)[0])
        # v5
        if self._use_context:
            inp = np.concatenate((self._context, x))[None, :]
            self._context = x[-64:].copy()
        else:
            inp = x[None, :]
        out = self._sess.run(None, {"input": inp, "state": self._state, "sr": self._sr})
        self._state = out[1]
        return float(np.asarray(out[0]).reshape(-1)[0])
