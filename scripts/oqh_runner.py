#!/usr/bin/env python3
"""oqh_runner.py — build an oQh v2 quant with this corpus's calibration data.

Run with the current-main oMLX venv Python. The runner monkeypatches only the
oHq refine loader (and, optionally, the oQ sensitivity loader) so oQh v2's
trellis search uses the token windows written by scripts/oqh_calibration.py.

Environment:
  OQH_SRC             BF16 source checkpoint
  OQH_OUT             output quant directory
  OQH_LEVEL           oQ level (2, 3, 4, 5, 6)
  OQH_CALIB_JSON      oqh-calib-<profile>.json from oqh_calibration.py
  OQH_SENS_CALIB_JSON  optional oqh-calib-sens-<profile>.json
  OQH_PRESERVE_MTP=1   keep the MTP draft head
  OQH_PRESERVE_NGRAM_TABLE=0  keep the source PLE n-gram table
  OQH_IMATRIX_SAMPLES=128, OQH_IMATRIX_SEQLEN=512
  OQH_IMATRIX_CACHE   optional .npz cache path
  OQH_SEARCH_HELPERS  optional comma-separated CUDA helper node ids
  OQH_DTYPE=bfloat16   bfloat16 or float16
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger("oqh_runner")


def _load_tokens(path: str, kind: str):
    p = Path(path).expanduser()
    data = json.loads(p.read_text(encoding="utf-8"))
    wins = data.get("windows") or []
    if not wins:
        raise SystemExit(f"{kind} calibration has no windows: {p}")
    seq = int(data.get("seq_length") or 0)
    if seq and any(len(w.get("tokens") or []) != seq for w in wins):
        raise SystemExit(f"{kind} calibration windows are not uniformly {seq} tokens: {p}")
    tokens = [w["tokens"] for w in wins]
    logger.info("%s calibration: %s windows x %s tokens (%s)", kind, len(tokens),
                len(tokens[0]), p)
    return tokens


def _install_custom_calibration():
    import mlx.core as mx
    import omlx.oq as oq

    calib_path = os.environ.get("OQH_CALIB_JSON", "")
    if not calib_path:
        logger.warning("OQH_CALIB_JSON is empty; oQh will use its stock calibration")
        return
    refine_tokens = mx.array(_load_tokens(calib_path, "oQh refine"), dtype=mx.int32)

    def custom_refine(tokenizer, num_samples, seq_length):
        # The artifact is already tokenized and rectangular; ignore the stock
        # sample count so a 240 x 512 or 30 x 4096 artifact is used as written.
        logger.info("using %d custom oQh refine windows x %d tokens",
                    refine_tokens.shape[0], refine_tokens.shape[1])
        return refine_tokens

    oq._load_oqe_refine_calibration = custom_refine

    sens_path = os.environ.get("OQH_SENS_CALIB_JSON", "")
    if sens_path:
        sens_tokens = mx.array(_load_tokens(sens_path, "oQ sensitivity"), dtype=mx.int32)
        original_load = oq._load_calibration_data

        def custom_load(tokenizer, dataset="code_multilingual", num_samples=64, seq_length=256):
            if dataset == "code_multilingual":
                logger.info("using %d custom oQ sensitivity windows x %d tokens",
                            sens_tokens.shape[0], sens_tokens.shape[1])
                return sens_tokens
            return original_load(tokenizer, dataset=dataset, num_samples=num_samples,
                                 seq_length=seq_length)

        oq._load_calibration_data = custom_load
    else:
        logger.info("OQH_SENS_CALIB_JSON is empty; oQh bit plan uses stock sensitivity data")


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    src = os.environ.get("OQH_SRC", "")
    out = os.environ.get("OQH_OUT", "")
    if not src or not out:
        raise SystemExit("OQH_SRC and OQH_OUT are required")
    try:
        import omlx.oqh.format as oqh_format
        import omlx.oqh.trellis  # noqa: F401  (native oQh v2 engine)
    except Exception as e:
        raise SystemExit(
            "this oMLX checkout has no oQh v2 engine; use current main and build the "
            f"native kernels (make install): {type(e).__name__}: {e}"
        )
    if getattr(oqh_format, "TRELLIS_VERSION", 0) != 2:
        raise SystemExit("this oMLX checkout does not write oQh trellis format v2")
    _install_custom_calibration()

    from omlx.oq import quantize_oq_streaming

    search = tuple(x for x in os.environ.get("OQH_SEARCH_HELPERS", "").split(",") if x)
    quantize_oq_streaming(
        model_path=src,
        output_path=out,
        oq_level=int(os.environ["OQH_LEVEL"]),
        dtype=os.environ.get("OQH_DTYPE", "bfloat16"),
        enhanced=True,
        hadamard=True,
        stream_calibration=True,
        preserve_mtp=os.environ.get("OQH_PRESERVE_MTP", "1") == "1",
        preserve_ngram_table=os.environ.get("OQH_PRESERVE_NGRAM_TABLE", "0") == "1",
        imatrix_cache_path=os.environ.get("OQH_IMATRIX_CACHE", ""),
        imatrix_reuse_cache=True,
        imatrix_num_samples=int(os.environ.get("OQH_IMATRIX_SAMPLES", "128")),
        imatrix_seq_length=int(os.environ.get("OQH_IMATRIX_SEQLEN", "512")),
        trust_remote_code=False,
        search_helpers=search,
    )
    logger.info("oQh v2 build finished: %s", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
