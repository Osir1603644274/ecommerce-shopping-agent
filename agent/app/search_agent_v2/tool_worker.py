"""Read-only model tool phases; each process releases CUDA before the next."""
from __future__ import annotations
import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import sys
from threading import Event
import time

from .item_ids import item_id
from .assets import REPLICA, REPO, SAVED, CE, COLBERT, Catalog, DATA, dump


def recall(request):
    sys.path.insert(0, str(REPLICA))
    from local_search_backend_expanded_two_route import LocalSearchBackend
    backend = LocalSearchBackend()
    try:
        backend._initialize()
        event = Event()
        started = time.perf_counter()
        lexical, _, matched = backend.lexical.search(request["query"], event)
        dense_at = time.perf_counter()
        dense = backend._scan([request["query"]], "dpr", event)[0]
        if isinstance(dense, Exception):
            raise dense
        return {"routes": {"bm25": [item_id(did) for did, _ in lexical], "dpr": [item_id(did) for did in dense]},
                "bm25_scores": {item_id(did): float(s) for did, s in lexical}, "lexical_matches": matched,
                "identity": {**backend.initialization_identity, "bm25_seconds":dense_at-started,
                             "full_scan_seconds":time.perf_counter()-dense_at}}
    finally:
        # This worker calls the synchronous backend on its main thread; SQLite
        # must be disposed on that same thread, rather than backend.close's executor.
        backend._dispose()
        backend.executor.shutdown(wait=True)


def colbert(request):
    sys.path.insert(0, str(REPO / ".runtime/bge-m3-colbert-v1/site-packages"))
    from FlagEmbedding import BGEM3FlagModel
    model = BGEM3FlagModel(str(COLBERT), devices="cuda:0", use_fp16=True, batch_size=1,
                          query_max_length=64, passage_max_length=128,
                          return_dense=False, return_sparse=False, return_colbert_vecs=True)
    q = model.encode_queries([request["query"]])["colbert_vecs"][0]
    vectors = model.encode_corpus([p["title"] for p in request["products"]])["colbert_vecs"]
    return {"scores": [float(model.colbert_score(q, v)) for v in vectors], "model": str(COLBERT)}


def cross_encoder(request):
    sys.path.insert(0, str(REPO / "experiments/search-stage1-v1"))
    from retrieve import CrossEncoder
    model = CrossEncoder(str(CE))
    # Exact original training text assembly: title + brand + category path.
    pairs = [[request["query"], " ".join([p["title"], p["brand"], *p["categories"]])] for p in request["products"]]
    return {"scores": model.score(pairs, batch_size=8), "model": str(CE), "method": "pairwise-LoRA"}


def replay_cases():
    path = DATA / "replay-cases.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    cases, seen = [], set()
    source = REPLICA / "source/rank_lite/train.jsonl"
    with source.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            obj = json.loads(line)
            sid = obj["session_id"]
            if sid in seen or not obj.get("recently_clicked_item_ids"):
                continue
            seen.add(sid)
            cases.append({"id": f"rank-session-{sid}", "query": obj["query"], "user_id": obj["user_id"],
                          "session_id": sid, "history": obj["recently_clicked_item_ids"][-20:],
                          "source": str(source), "line": line_no,
                          "history_source": "source recently_clicked_item_ids; current outcomes excluded"})
            if len(cases) == 8:
                break
    wanted = {c["user_id"] for c in cases}
    users = {}
    ages = {"0-11": 0, "12-17": 1, "18-23": 2, "24-30": 3, "31-40": 4, "41-49": 5, "50+": 6}
    with (REPLICA / "source/users_lite/train.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            u = json.loads(line)
            if u["user_id"] in wanted:
                users[u["user_id"]] = {"gender": {"M":0,"F":1}.get(u.get("gender"),2), "age": ages.get(u.get("age_bucket"),9)}
    for c in cases:
        c.update(users.get(c["user_id"], {"gender":2,"age":9}))
    dump(path, cases)
    return cases


def din(request):
    selected = next((c for c in replay_cases() if c["id"] == request.get("replay_id")), None)
    if selected is None:
        return {"scores": None, "reason": "new_user_no_compatible_history"}
    import numpy as np
    import torch
    from transformers import AutoModel, AutoTokenizer
    torch.set_num_threads(4)
    # Same BGE revision, raw CLS, max_length=32, no normalization as training.
    bge = Path("D:/agent-datasets/search-stage1-v1/models/dense-7999e1d3359715c523056ef9478215996d62a620")
    feature_root = SAVED / "rank-features-titleonly"
    contract = json.loads((feature_root/"run-contract.json").read_text(encoding="utf-8"))
    for filename in ("config.json","model.safetensors"):
        digest = hashlib.sha256()
        with (bge/filename).open("rb") as stream:
            while block := stream.read(8*1024*1024):digest.update(block)
        if digest.hexdigest() != contract["model_files_sha256"][filename]:
            raise ValueError("DIN query encoder differs from training feature encoder")
    tokenizer = AutoTokenizer.from_pretrained(bge, local_files_only=True)
    encoder = AutoModel.from_pretrained(bge, local_files_only=True).eval()
    with torch.inference_mode():
        qvector = encoder(**tokenizer([request["query"]], padding=True, truncation=True, max_length=32, return_tensors="pt")).last_hidden_state[:,0,:].to(torch.float16).float()
    del encoder; gc.collect()
    mapping = json.loads((feature_root / "item_id2idx.json").read_text(encoding="utf-8"))
    items = request["products"]
    ids = [int(p["id"]) for p in items]
    indices = [mapping[str(i)] for i in ids]
    del mapping; gc.collect()
    vecs = np.load(feature_root / "item_title_emb.npy", mmap_mode="r")
    title = torch.tensor(np.asarray(vecs[indices], dtype=np.float32))
    vecs._mmap.close()
    sys.path.insert(0, str(REPLICA / "upstream/ranking"))
    from models import DINModel
    model = DINModel(config={}, num_cross_layers=3, hidden_size=256, dropout_rate=.3, user_id_embedding_dim=32).eval()
    checkpoint = REPLICA / "artifacts/f71-ranking-titleonly-v1/DIN/best.pt"
    loaded = torch.load(checkpoint, map_location="cpu", weights_only=True)
    if loaded["source_sha256"] != contract["rank_sha256"]:
        raise ValueError("DIN checkpoint and frozen feature source differ")
    model.load_state_dict(loaded["model"], strict=True)
    del loaded; gc.collect()
    catalog = Catalog()
    history = [int(x) for x in selected["history"]]
    hp = {int(p["id"]): p for p in catalog.get([str(i) for i in history])}
    catalog.close()
    hist = [0]*(20-len(history)) + [i if i in hp else 0 for i in history]
    hc = [hp[i]["raw_category_ids"] if i else [0,0,0] for i in hist]
    n = len(items)
    user = {"gender":torch.full((n,),selected["gender"],dtype=torch.long),
            "age":torch.full((n,),selected["age"],dtype=torch.long),
            "user_id":torch.full((n,),selected["user_id"],dtype=torch.long),
            "recent_clicked_items":torch.tensor([hist]*n)}
    for level in (1,2,3):
        user[f"recent_clicked_cat{level}"] = torch.tensor([[row[level-1] for row in hc]]*n)
    item = {"item_id":torch.tensor(ids), "title_emb":title}
    for level in (1,2,3):
        item[f"category_level{level}_id"] = torch.tensor([p["raw_category_ids"][level-1] for p in items])
    torch.set_num_threads(4)
    with torch.inference_mode():
        scores = torch.sigmoid(model({"query_emb":qvector.expand(n,-1)},user,item)).flatten().tolist()
    return {"scores":scores, "model":str(checkpoint), "replay":selected,
            "feature_contract":"raw CLS512/max32/title-only/original ID/history20", "device":"cpu"}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--input",type=Path,required=True); p.add_argument("--output",type=Path,required=True)
    args = p.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"; os.environ["TRANSFORMERS_OFFLINE"] = "1"
    request = json.loads(args.input.read_text(encoding="utf-8"))
    started = time.monotonic()
    result = {"recall":recall,"colbert":colbert,"ce":cross_encoder,"din":din}[request["tool"]](request)
    result["seconds"] = time.monotonic()-started
    dump(args.output,result)


if __name__ == "__main__":
    from .assets import device_lease
    with device_lease():
        main()
