"""Reusable CPU DIN and query encoder, preserving trained IDs and feature assembly."""
import json
from pathlib import Path
import sys

from .assets import SAVED,REPLICA,Catalog
from .ann import FAST_DATA


class DINCache:
    def __init__(self):
        import numpy as np
        import torch
        from transformers import AutoModel,AutoTokenizer
        self.np,self.torch=np,torch
        root=FAST_DATA/"din"
        manifest=json.loads((root/"COMPLETE.json").read_text(encoding="utf-8"))
        assert manifest["status"]=="COMPLETE"
        assert Path(manifest["source"]).stat().st_size==manifest["source_bytes"]
        self.ids=np.load(root/"item-ids.npy",mmap_mode="r")
        self.indices=np.load(root/"feature-indices.npy",mmap_mode="r")
        features=SAVED/"rank-features-titleonly"
        self.title_vectors=np.load(features/"item_title_emb.npy",mmap_mode="r")
        contract=json.loads((features/"run-contract.json").read_text(encoding="utf-8"))
        bge=Path("D:/agent-datasets/search-stage1-v1/models/dense-7999e1d3359715c523056ef9478215996d62a620")
        self.tokenizer=AutoTokenizer.from_pretrained(bge,local_files_only=True)
        self.encoder=AutoModel.from_pretrained(bge,local_files_only=True,low_cpu_mem_usage=True).eval()
        sys.path.insert(0,str(REPLICA/"upstream/ranking"))
        from models import DINModel
        checkpoint=REPLICA/"artifacts/f71-ranking-titleonly-v1/DIN/best.pt"
        loaded=torch.load(checkpoint,map_location="cpu",weights_only=True,mmap=True)
        if loaded["source_sha256"]!=contract["rank_sha256"]:raise ValueError("DIN feature/model binding differs")
        with torch.device("meta"):
            self.model=DINModel(config={},num_cross_layers=3,hidden_size=256,dropout_rate=.3,user_id_embedding_dim=32)
        self.model.load_state_dict(loaded["model"],strict=True,assign=True)
        self.model.eval();self.model.requires_grad_(False)
        self.checkpoint=checkpoint

    def score(self,request):
        from .tool_worker import replay_cases
        selected=next((r for r in replay_cases() if r["id"]==request.get("replay_id")),None)
        if selected is None:return {"scores":None,"reason":"new_user_no_compatible_history"}
        torch,np=self.torch,self.np
        with torch.inference_mode():
            query=self.encoder(**self.tokenizer([request["query"]],padding=True,truncation=True,max_length=32,return_tensors="pt")).last_hidden_state[:,0,:].to(torch.float16).float()
        products=request["products"];ids=np.asarray([int(p["id"]) for p in products],dtype=np.int32)
        pos=np.searchsorted(self.ids,ids)
        if (pos>=len(self.ids)).any() or not np.array_equal(self.ids[pos],ids):raise ValueError("DIN feature item missing")
        title=torch.tensor(np.asarray(self.title_vectors[self.indices[pos]],dtype=np.float32))
        history=[int(x) for x in selected["history"]]
        catalog=Catalog()
        try:hp={int(p["id"]):p for p in catalog.get([str(i) for i in history])}
        finally:catalog.close()
        hist=[0]*(20-len(history))+[i if i in hp else 0 for i in history]
        hc=[hp[i]["raw_category_ids"] if i else [0,0,0] for i in hist];n=len(products)
        user=dict(gender=torch.full((n,),selected["gender"],dtype=torch.long),age=torch.full((n,),selected["age"],dtype=torch.long),
            user_id=torch.full((n,),selected["user_id"],dtype=torch.long),recent_clicked_items=torch.tensor([hist]*n))
        for level in (1,2,3):user[f"recent_clicked_cat{level}"]=torch.tensor([[r[level-1] for r in hc]]*n)
        item=dict(item_id=torch.tensor(ids.astype(np.int64)),title_emb=title)
        for level in (1,2,3):item[f"category_level{level}_id"]=torch.tensor([p["raw_category_ids"][level-1] for p in products])
        with torch.inference_mode():scores=torch.sigmoid(self.model({"query_emb":query.expand(n,-1)},user,item)).flatten().tolist()
        return dict(scores=scores,model=str(self.checkpoint),replay=selected,
            feature_contract="raw CLS512/max32/title-only/original ID/history20",device="cpu")
