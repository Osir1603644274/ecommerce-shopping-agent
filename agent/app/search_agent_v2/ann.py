"""Frozen DPR vectors -> compressed ANN candidates -> original FP16 inner products.

No corpus-wide hashes run on query paths. Small manifests and file metadata bind
the explicitly prepared read-only asset version. The build receipt owns hashes.
"""
from __future__ import annotations
import bisect
from collections import OrderedDict
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from .assets import REPO, SAVED

FAST_DATA = Path(os.environ.get("SEARCH_AGENT_V2_FAST_DATA", "D:/agent-datasets/search-agent-v2-fast-20261110"))
FAST_SITE = REPO / ".runtime/search-agent-v2-fast-20261110/site"
TOTAL, DIM = 6634118, 768


def faiss_module():
    # The wheel's separate OpenBLAS runtime otherwise reserves gigabytes for
    # a desktop-sized thread pool. IVF already uses the four Faiss OMP threads.
    os.environ['OPENBLAS_NUM_THREADS']='1'
    if str(FAST_SITE) not in sys.path: sys.path.insert(0, str(FAST_SITE))
    import faiss
    faiss.omp_set_num_threads(4)
    return faiss


def readonly(path):
    db = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    if os.environ.get("SEARCH_AGENT_V2_LOW_LATENCY") == "true":
        db.execute("PRAGMA mmap_size=536870912")
    return db


class FrozenVectors:
    def __init__(self):
        self.progress = json.loads((SAVED/"dpr-full-v1/progress.json").read_text(encoding="utf-8"))
        complete = json.loads((SAVED/"dpr-full-v1/complete.json").read_text(encoding="utf-8"))
        assert complete["status"] == "COMPLETE" and complete["rows"] == TOTAL
        assert self.progress["config"] == complete["config"]
        self.shards = self.progress["shards"]
        self.ends = [s["end"] for s in self.shards]
        self.cache = OrderedDict()
        self.keep_maps = os.environ.get("SEARCH_AGENT_V2_LOW_LATENCY") == "true"
        cursor = 1
        for s in self.shards:
            assert s["start"] == cursor and s["end"] == cursor+s["rows"]-1
            assert (SAVED/"dpr-full-v1"/s["file"]).stat().st_size == s["bytes"]
            cursor = s["end"]+1
        assert cursor == TOTAL+1

    def array(self, n):
        import numpy as np
        if n not in self.cache:
            s = self.shards[n]
            a = np.load(SAVED/"dpr-full-v1"/s["file"], mmap_mode="r", allow_pickle=False)
            assert a.shape == (s["rows"], DIM) and a.dtype == np.float16
            self.cache[n] = a
        self.cache.move_to_end(n)
        return self.cache[n]

    def release_except(self, keep):
        for n in list(self.cache):
            if n not in keep:
                self.cache.pop(n)._mmap.close()

    def get(self, rowids, check=None):
        import numpy as np
        ids = np.asarray(rowids, dtype=np.int64)
        if ids.ndim != 1 or ((ids < 0) | (ids >= TOTAL)).any(): raise ValueError("Invalid ANN row identity")
        result = np.empty((len(ids), DIM), dtype=np.float16)
        groups = {}
        for i, rid in enumerate(ids): groups.setdefault(bisect.bisect_right(self.ends, int(rid)), []).append(i)
        for n in sorted(groups) if self.keep_maps else groups:
            if check:
                check()
            positions = groups[n]
            a = self.array(n)
            pos = np.asarray(positions)
            if self.keep_maps:
                pos = pos[np.argsort(ids[pos])]
            result[pos] = a[ids[pos]-(self.shards[n]["start"]-1)]
        if not self.keep_maps:
            self.release_except(list(groups)[-2:])
        return result


class Lexical:
    """Same frozen FTS5 query and row mapping, with lightweight startup binding."""
    def __init__(self):
        self.meta = json.loads((SAVED/"lexical-expanded.manifest.json").read_text(encoding="utf-8"))
        for name in ("expanded", "original"):
            m = json.loads((SAVED/f"lexical-{name}.manifest.json").read_text(encoding="utf-8"))
            assert m["status"] == "COMPLETE" and m["documents"] == TOTAL
            assert (SAVED/f"lexical-{name}.sqlite").stat().st_size == m["index_bytes"]
        self.db = readonly(SAVED/"lexical-expanded.sqlite")
        self.mapping = readonly(SAVED/"lexical-original.sqlite")
        import jieba
        assert jieba.__version__ == "0.42.1"
        jieba.setLogLevel(30); jieba.initialize()

    def docids(self, rowids):
        result = {}
        for start in range(0, len(rowids), 500):
            part = [int(x)+1 for x in rowids[start:start+500]]
            if part:
                result.update((rid-1, str(iid)) for rid, iid in self.mapping.execute(
                    "SELECT rowid,item_id FROM docs WHERE rowid IN ("+",".join("?" for _ in part)+")", part))
        if len(result) != len(set(rowids)): raise ValueError("ANN row does not map to frozen catalog")
        return [result[int(r)] for r in rowids]

    def search(self, query, cancelled=None):
        # Use the exact frozen token builder rather than a new tokenizer policy.
        sys.path.insert(0, str(SAVED.parents[1]))
        from build_baseline_f71 import terms
        tokens = list(dict.fromkeys(terms(query).split()))
        expr = " OR ".join('"'+t.replace('"','""')+'"' for t in tokens)
        if not expr: return []
        self.db.set_progress_handler(lambda: int(bool(cancelled and cancelled.is_set())), 1000)
        try:
            rows = self.db.execute("SELECT rowid,bm25(words) AS score FROM words WHERE words MATCH ? ORDER BY score,rowid LIMIT 300", (expr,)).fetchall()
        finally: self.db.set_progress_handler(None, 0)
        return self.docids([r-1 for r, _ in rows])


class ANN:
    def __init__(self):
        f = faiss_module()
        self.manifest = json.loads((FAST_DATA/"ann/COMPLETE.json").read_text(encoding="utf-8"))
        assert self.manifest["status"] == "COMPLETE" and self.manifest["rows"] == TOTAL
        assert self.manifest["metric"] == "inner_product" and self.manifest["dimension"] == DIM
        file = FAST_DATA/"ann"/self.manifest["index_file"]
        assert file.stat().st_size == self.manifest["index_bytes"]
        self.faiss=f
        self.list_root=FAST_DATA/'ann-lists'
        self.mapped_lists=(self.list_root/'COMPLETE.json').exists()
        if self.mapped_lists:
            import numpy as np
            receipt=json.loads((self.list_root/'COMPLETE.json').read_text(encoding='utf-8'))
            assert receipt['status']=='COMPLETE' and receipt['source_index_sha256']==self.manifest['index_sha256']
            for name,size in receipt['artifacts'].items():assert (self.list_root/name).stat().st_size==size
            self.index=f.read_index(str(self.list_root/'structure.faiss'))
            self.codes=np.load(self.list_root/'codes.npy',mmap_mode='r')
            self.ids=np.load(self.list_root/'ids.npy',mmap_mode='r')
            self.offsets=np.load(self.list_root/'offsets.npy',mmap_mode='r')
            assert self.codes.shape==(TOTAL,self.index.code_size) and self.ids.shape==(TOTAL,)
            assert self.offsets.shape==(self.index.nlist+1,) and self.offsets[-1]==TOTAL
        else:
            self.index = f.read_index(str(file))
        assert self.index.ntotal == TOTAL and self.index.metric_type == f.METRIC_INNER_PRODUCT
        self.vectors = FrozenVectors()
        self.nprobe = int(os.environ.get("SEARCH_AGENT_V2_ANN_NPROBE", "64"))
        self.depth = int(os.environ.get("SEARCH_AGENT_V2_ANN_CANDIDATES", "4096"))
        self.index.nprobe = self.nprobe

    def candidates(self, query, nprobe=None, depth=None, check=None):
        import numpy as np
        self.index.nprobe = nprobe or self.nprobe
        query=np.asarray(query,dtype=np.float32).reshape(1,DIM)
        if self.mapped_lists:
            # This wheel lacks OnDiskInvertedLists. Feed exactly the requested
            # lists from read-only maps into a bounded native scanning buffer.
            f=self.faiss
            distances,lists=self.index.quantizer.search(query,self.index.nprobe)
            active=f.ArrayInvertedLists(self.index.nlist,self.index.code_size)
            for number in lists[0]:
                if check:
                    check()
                if number<0:continue
                a,b=map(int,self.offsets[int(number):int(number)+2])
                if b>a:active.add_entries(int(number),b-a,f.swig_ptr(self.ids[a:b]),f.swig_ptr(self.codes[a:b].reshape(-1)))
            self.index.replace_invlists(active,True);active.thisown=False
            _,ids=self.index.search_preassigned(query,depth or self.depth,lists,distances)
        else:
            _, ids = self.index.search(query, depth or self.depth)
        return ids[0][ids[0] >= 0]

    def search(self, query, torch, nprobe=None, depth=None, check=None, stage=None):
        import numpy as np
        started = time.perf_counter()
        if stage: stage("query_transfer")
        host_query = query.detach().float().cpu().numpy()
        host_at = time.perf_counter()
        if stage: stage("faiss")
        ids = self.candidates(host_query, nprobe, depth, check)
        candidates_at = time.perf_counter()
        if stage: stage("vector_read")
        vectors = self.vectors.get(ids, check)
        read_at = time.perf_counter()
        if stage: stage("vector_transfer")
        block = torch.from_numpy(vectors).to("cuda")
        vectors_at = time.perf_counter()
        if stage: stage("exact_score")
        with torch.inference_mode(): scores = torch.mv(block, query.to(torch.float16)).float().cpu().numpy()
        scores_at = time.perf_counter()
        # Stable ID ties make repeated ANN responses deterministic.
        if stage: stage("topk")
        order = np.lexsort((ids, -scores))[:300]
        selected = ids[order].tolist()
        finished = time.perf_counter()
        return selected, dict(ann_seconds=finished-started, candidates=len(ids),
            query_transfer_seconds=host_at-started, faiss_seconds=candidates_at-host_at,
            vector_read_seconds=read_at-candidates_at, vector_transfer_seconds=vectors_at-read_at,
            exact_score_seconds=scores_at-vectors_at, topk_seconds=finished-scores_at,
            pq_seconds=candidates_at-started, original_vector_seconds=vectors_at-candidates_at,
            nprobe=self.index.nprobe, metric="original_dpr_fp16_inner_product", index=self.manifest["index_file"])
