"""Readiness and receipts for the isolated local demonstration."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from .assets import DATA, DB, QWEN, CE, COLBERT, SAVED, REPLICA, Catalog, dump


def readiness():
    catalog=Catalog()
    try:
        examples=catalog.get(["kuaisearch:1919651","kuaisearch:1795886","kuaisearch:1723509"])
        resolved=catalog.resolve({"brand":{"include":["华为"]},"category":"手机"})
        count=catalog.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        integrity=catalog.db.execute("PRAGMA quick_check").fetchone()[0]
    finally:catalog.close()
    assert count==6634118 and integrity=="ok"
    assert resolved["brand"]["include"]["ids"]==["145"]
    from .core import filter_product
    constraints={"brand":{"include":["华为"]},"category":"手机"}
    results=[{"product":p,"filter":filter_product(p,constraints,resolved)} for p in examples]
    assert results[0]["filter"][0]=="match"
    assert results[-1]["filter"][0]=="conflict"
    dump(DATA/"catalog-verification.json",{"rows":count,"quick_check":integrity,"resolved":resolved,"examples":results})
    print(json.dumps({"rows":count,"quick_check":integrity,"resolved":resolved},ensure_ascii=False))


def manifest():
    paths=[*QWEN.glob("*.safetensors"),QWEN/"config.json",QWEN/"tokenizer_config.json",
           CE/"adapter_model.safetensors",CE/"adapter_config.json",COLBERT/"pytorch_model.bin",
           COLBERT/"colbert_linear.pt",SAVED/"upstream/runs/dpr-v1/best/query_encoder/model.safetensors",
           REPLICA/"artifacts/f71-ranking-titleonly-v1/DIN/best.pt",
           SAVED/"dpr-full-v1/complete.json",SAVED/"lexical-expanded.manifest.json",
           SAVED/"rank-features-titleonly/run-contract.json",DATA/"catalog-v1.json"]
    files=[]
    for path in paths:
        if not path.exists():raise FileNotFoundError(path)
        h=hashlib.sha256()
        with path.open("rb") as f:
            while block:=f.read(8*1024*1024):h.update(block)
        files.append({"path":str(path),"bytes":path.stat().st_size,"sha256":h.hexdigest()})
    dump(DATA/"asset-manifest.json",{"files":files,"new_training":False,"external_model_api":False})
    print(json.dumps({"files":len(files),"bytes":sum(f["bytes"] for f in files)}))


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("action",choices=["catalog","manifest"])
    args=parser.parse_args()
    readiness() if args.action=="catalog" else manifest()
