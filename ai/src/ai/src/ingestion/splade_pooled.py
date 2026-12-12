"""SPLADE with its pooling inside the ONNX graph, for building the index on a GPU.

FastEmbed's SPLADE returns token-level logits (batch x tokens x 30,522 vocabulary) and pools
them on the CPU with numpy: max over tokens of log(1 + relu(logits)) * attention_mask. On a
Kaggle T4 that copy and numpy pass ran at 8 chunks/s while the GPU sat idle (measured
2026-12-12); a batch of 64 at 512 tokens is about 4 GB of logits.

`pooled_model_dir` appends exactly those operations to the pinned model.onnx, so the graph
returns one (batch x 30,522) row per text. The weights and the math are the same as
FastEmbed's (fastembed/sparse/splade_pp.py `_post_process_onnx_output`); only where the
pooling runs changes. `attach` points a loaded FastEmbed SPLADE at that graph and swaps its
post-processing for "keep the non-zero entries". Queries keep using plain FastEmbed on CPU.

Used only when EMBED_SPARSE_POOLED=1 (ai/kaggle/build_rag_index.sh). Needs the `onnx`
package, which the app does not install.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Iterable

import numpy as np

POOLED_NAME = "model.onnx"


def pooled_model_dir(source_dir: str, out_dir: str) -> str:
    """Write <out_dir>/model.onnx (pooled) plus the tokenizer files from `source_dir`."""
    import onnx
    from onnx import TensorProto, helper

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for f in Path(source_dir).iterdir():
        if f.name != "model.onnx" and f.is_file():
            shutil.copy2(f, out / f.name)
    target = out / POOLED_NAME
    if target.exists():
        return str(out)

    model = onnx.load(str(Path(source_dir) / "model.onnx"))
    g = model.graph
    logits = g.output[0].name
    if "attention_mask" not in {i.name for i in g.input}:
        raise ValueError("SPLADE graph has no attention_mask input")
    opset = next(o.version for o in model.opset_import if o.domain in ("", "ai.onnx"))
    g.initializer.append(helper.make_tensor("cfi_one", TensorProto.FLOAT, [], [1.0]))
    # Unsqueeze takes axes as an input from opset 13, ReduceMax from opset 18; before, attributes.
    if opset >= 13:
        g.initializer.append(helper.make_tensor("cfi_axes_last", TensorProto.INT64, [1], [-1]))
        unsqueeze = helper.make_node("Unsqueeze", ["cfi_mask_f", "cfi_axes_last"], ["cfi_mask_e"])
    else:
        unsqueeze = helper.make_node("Unsqueeze", ["cfi_mask_f"], ["cfi_mask_e"], axes=[-1])
    if opset >= 18:
        g.initializer.append(helper.make_tensor("cfi_axes_tok", TensorProto.INT64, [1], [1]))
        reduce = helper.make_node("ReduceMax", ["cfi_weighted", "cfi_axes_tok"], ["cfi_pooled"], keepdims=0)
    else:
        reduce = helper.make_node("ReduceMax", ["cfi_weighted"], ["cfi_pooled"], axes=[1], keepdims=0)
    g.node.extend([
        helper.make_node("Relu", [logits], ["cfi_relu"]),
        helper.make_node("Add", ["cfi_relu", "cfi_one"], ["cfi_add"]),
        helper.make_node("Log", ["cfi_add"], ["cfi_log"]),
        helper.make_node("Cast", ["attention_mask"], ["cfi_mask_f"], to=TensorProto.FLOAT),
        unsqueeze,
        helper.make_node("Mul", ["cfi_log", "cfi_mask_e"], ["cfi_weighted"]),
        reduce,
    ])
    del g.output[:]
    g.output.extend([helper.make_tensor_value_info("cfi_pooled", TensorProto.FLOAT, ["batch", "vocab"])])
    onnx.checker.check_model(model)
    onnx.save(model, str(target))
    return str(out)


def _post_process_pooled(output: Any, **kwargs: Any) -> Iterable[Any]:
    from fastembed.sparse.sparse_embedding_base import SparseEmbedding

    for row in np.asarray(output.model_output):
        indices = row.nonzero()[0]
        yield SparseEmbedding(values=row[indices], indices=indices)


def attach(sparse_text_embedding: Any) -> Any:
    """Use the pooled graph's output as-is (it is already the pooled row)."""
    inner = sparse_text_embedding.model
    inner._post_process_onnx_output = _post_process_pooled
    return sparse_text_embedding


def enabled() -> bool:
    return os.getenv("EMBED_SPARSE_POOLED", "").strip().lower() in ("1", "true", "yes")
