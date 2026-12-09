from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--steps", type=int, default=25)
    parser.add_argument("--width", type=int, default=512)
    parser.add_argument("--height", type=int, default=512)
    parser.add_argument("--seed", type=int, default=-1)
    parser.add_argument("--model", default="dreamshaper-8")
    args = parser.parse_args()

    import torch
    from diffusers import StableDiffusionPipeline

    model_path = Path(__file__).resolve().parent.parent / "data" / "images" / args.model
    pipeline = StableDiffusionPipeline.from_pretrained(
        str(model_path),
        dtype=torch.float32,
        safety_checker=None,
        requires_safety_checker=False,
        variant="fp16",
    )
    pipeline = pipeline.to("cuda")
    if hasattr(pipeline, "enable_attention_slicing"):
        pipeline.enable_attention_slicing()
    if hasattr(pipeline, "enable_vae_slicing"):
        pipeline.enable_vae_slicing()
    pipeline.safety_checker = None
    generator = torch.Generator(device="cuda")
    if args.seed >= 0:
        generator.manual_seed(args.seed)
    result = pipeline(
        args.prompt,
        generator=generator,
        num_inference_steps=args.steps,
        height=args.height,
        width=args.width,
    )
    image = result.images[0]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    info = {
        "ok": True,
        "path": str(out),
        "prompt": args.prompt,
        "bytes": out.stat().st_size,
        "model": str(model_path),
    }
    print(json.dumps(info))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
