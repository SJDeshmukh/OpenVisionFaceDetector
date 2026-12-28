#!/usr/bin/env python3
"""Generate the approved face-visualization artifacts in an isolated process.

The external reconstruction package uses top-level module names that overlap
with this application. Running it as a subprocess prevents those imports and
native renderer state from contaminating the API or attendance workers.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


ARTIFACTS = {
    "2d_sparse": "2d_sparse.jpg",
    "2d_dense": "2d_dense.jpg",
    "three_d": "three_d.jpg",
    "depth": "depth.jpg",
    "pncc": "pncc.jpg",
    "uv_texture": "uv_texture.jpg",
    "pose": "pose.jpg",
    "ply": "face.ply",
    "object": "face.obj",
}


def _contained_file(value: str, *, root: Path | None = None) -> Path:
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("Expected a regular file")
    if root is not None and path != root and root not in path.parents:
        raise ValueError("Path is outside the configured root")
    return path


def _contained_directory(value: str, *, must_exist: bool) -> Path:
    path = Path(value).expanduser().resolve(strict=must_exist)
    if must_exist and not path.is_dir():
        raise ValueError("Expected a directory")
    return path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine-root", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    engine_root = _contained_directory(args.engine_root, must_exist=True)
    input_path = _contained_file(args.input)
    output_dir = _contained_directory(args.output, must_exist=False)
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=False)

    config_path = _contained_file(
        str(engine_root / "configs" / "mb1_120x120.yml"), root=engine_root,
    )
    os.chdir(engine_root)
    sys.path.insert(0, str(engine_root))
    os.environ.setdefault("MPLBACKEND", "Agg")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")

    import cv2  # noqa: PLC0415
    import torch  # noqa: PLC0415
    import yaml  # noqa: PLC0415
    from TDDFA_ONNX import TDDFA_ONNX  # noqa: PLC0415
    from utils.depth import depth  # noqa: PLC0415
    from utils.functions import draw_landmarks  # noqa: PLC0415
    from utils.pncc import pncc  # noqa: PLC0415
    from utils.pose import viz_pose  # noqa: PLC0415
    from utils.render import render  # noqa: PLC0415
    from utils.serialization import ser_to_obj, ser_to_ply  # noqa: PLC0415
    from utils.uv import uv_tex  # noqa: PLC0415

    # Newer PyTorch releases default to a dynamo exporter that pulls in an
    # additional compiler stack. These small compatibility conversions use the
    # stable legacy exporter and are cached as ONNX files after the first run.
    original_export = torch.onnx.export
    def legacy_export(*export_args, **export_kwargs):
        export_kwargs.setdefault("dynamo", False)
        return original_export(*export_args, **export_kwargs)
    torch.onnx.export = legacy_export

    with config_path.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    for key in ("checkpoint_fp", "bfm_fp", "param_mean_std_fp", "onnx_fp"):
        value = config.get(key)
        if value and not Path(value).is_absolute():
            config[key] = str((engine_root / value).resolve())

    image = cv2.imread(str(input_path), cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        raise ValueError("The source face image could not be decoded")

    model = TDDFA_ONNX(gpu_mode=False, **config)
    # Stored profile images are already face crops produced by the attendance
    # detector. Reusing that trusted crop avoids running a second detector and
    # guarantees that a background face cannot be selected for this person.
    height, width = image.shape[:2]
    box = [0.0, 0.0, float(width - 1), float(height - 1), 1.0]
    parameters, regions = model(image, [box])
    dense_vertices = model.recon_vers(parameters, regions, dense_flag=True)
    sparse_vertices = model.recon_vers(parameters, regions, dense_flag=False)

    draw_landmarks(image.copy(), sparse_vertices, show_flag=False, dense_flag=False,
                   wfp=str(output_dir / ARTIFACTS["2d_sparse"]))
    draw_landmarks(image.copy(), dense_vertices, show_flag=False, dense_flag=True,
                   wfp=str(output_dir / ARTIFACTS["2d_dense"]))
    render(image.copy(), dense_vertices, model.tri, alpha=0.6, show_flag=False,
           wfp=str(output_dir / ARTIFACTS["three_d"]))
    depth(image.copy(), dense_vertices, model.tri, show_flag=False,
          wfp=str(output_dir / ARTIFACTS["depth"]), with_bg_flag=True)
    pncc(image.copy(), dense_vertices, model.tri, show_flag=False,
         wfp=str(output_dir / ARTIFACTS["pncc"]), with_bg_flag=True)
    uv_tex(image.copy(), dense_vertices, model.tri, show_flag=False,
           wfp=str(output_dir / ARTIFACTS["uv_texture"]))
    viz_pose(image.copy(), parameters, sparse_vertices, show_flag=False,
             wfp=str(output_dir / ARTIFACTS["pose"]))
    ser_to_ply(dense_vertices, model.tri, height=image.shape[0],
               wfp=str(output_dir / ARTIFACTS["ply"]))
    ser_to_obj(image.copy(), dense_vertices, model.tri, height=image.shape[0],
               wfp=str(output_dir / ARTIFACTS["object"]))

    missing = [key for key, filename in ARTIFACTS.items() if not (output_dir / filename).is_file()]
    if missing:
        raise RuntimeError(f"Artifact generation was incomplete: {', '.join(missing)}")
    print(json.dumps({"artifacts": ARTIFACTS}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
