"""One GPU phase per process: unload is guaranteed by process termination."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from .assets import QWEN, SITE, dump
    sys.path.insert(0, str(SITE))
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import torch
    import transformers
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from .prompts import messages, VERSION
    started = time.monotonic()
    request = json.loads(args.input.read_text(encoding="utf-8"))
    if not torch.cuda.is_available():
        raise RuntimeError("Local Qwen NF4 requires CUDA")
    torch.set_num_threads(4)
    tokenizer = AutoTokenizer.from_pretrained(QWEN, local_files_only=True)
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                              bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16)
    model = AutoModelForCausalLM.from_pretrained(QWEN, local_files_only=True,
                torch_dtype=torch.bfloat16, quantization_config=quant, device_map={"": 0},
                low_cpu_mem_usage=True, attn_implementation="sdpa")
    model.eval(); model.requires_grad_(False)
    results = []
    cases = request.get("cases", [request])
    for index, case in enumerate(cases, 1):
        prompt = tokenizer.apply_chat_template(messages(case["stage"], case["payload"]), tokenize=False, add_generation_prompt=True)
        tokens = tokenizer(prompt, return_tensors="pt").to("cuda")
        from .context_window import INPUT_LIMIT
        if tokens.input_ids.shape[1] > INPUT_LIMIT:
            raise ValueError(f"Local prompt exceeds explicit {INPUT_LIMIT} token input budget")
        with torch.inference_mode():
            generated = model.generate(**tokens, do_sample=False, max_new_tokens=768,
                                       pad_token_id=tokenizer.eos_token_id, eos_token_id=tokenizer.eos_token_id)
        raw = tokenizer.decode(generated[0, tokens.input_ids.shape[1]:], skip_special_tokens=True)
        dump(args.output.with_suffix(".raw.json"), {"stage":case["stage"],"case":index,"raw":raw,
             "input_tokens":tokens.input_ids.shape[1],"generated_tokens":generated.shape[1]-tokens.input_ids.shape[1],
             "prompt_version":VERSION})
        stripped = raw.strip()
        if stripped.startswith("```json") and stripped.endswith("```"):
            stripped = stripped[7:-3]
        try:
            value = json.loads(stripped)
            parse_error = None
        except json.JSONDecodeError as exc:
            # Preserve the full failure and let the orchestrator spend its one
            # repair attempt; never execute or silently accept malformed output.
            value = None
            parse_error = str(exc)
        results.append({"output": value, "raw": raw, "parse_error":parse_error,"input_tokens": tokens.input_ids.shape[1],
                        "generated_tokens": generated.shape[1] - tokens.input_ids.shape[1]})
        if len(cases) > 1:
            dump(args.output.with_suffix(".progress.json"), {"completed":index,"total":len(cases),"results":results})
            print(json.dumps({"completed":index,"total":len(cases)}), flush=True)
    dump(args.output, {"results": results, "model": str(QWEN), "quantization": "NF4", "prompt_version": VERSION,
                      "transformers": transformers.__version__, "seconds": time.monotonic()-started,
                      "peak_allocated_mib": torch.cuda.max_memory_allocated()/1024**2})


if __name__ == "__main__":
    from .assets import device_lease
    with device_lease():
        main()
