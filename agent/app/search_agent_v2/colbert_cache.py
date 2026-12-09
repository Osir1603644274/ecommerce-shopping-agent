"""BGE-M3 ColBERT-only inference, preserving FlagEmbedding token/MaxSim behavior.

Avoid the unused training/dataset import tree: it triggered an arrow.dll native
access violation after the resident GPU/ANN stack on this Windows host.
"""
from .assets import COLBERT
from .ann import FAST_DATA


def _batch_maxsim(query_vectors, passage_vectors, passage_mask):
    similarities = query_vectors @ passage_vectors.transpose(-1, -2)
    # Padding must not win the maximum when all real similarities are negative.
    similarities.masked_fill_(passage_mask[:, None, :] == 0, float('-inf'))
    return similarities.amax(dim=-1).mean(dim=-1)


def load(torch, parking=None):
    from transformers import AutoConfig,AutoModel,AutoTokenizer
    prepared = parking is not None and parking.available('colbert')
    class Encoder(torch.nn.Module):
        def __init__(self):
            super().__init__()
            if prepared:
                config=AutoConfig.from_pretrained(FAST_DATA/'colbert-fp16',local_files_only=True)
                with torch.device('meta'):
                    self.encoder=AutoModel.from_config(config,torch_dtype=torch.float16,attn_implementation='sdpa')
                    self.projection=torch.nn.Linear(config.hidden_size,config.hidden_size,dtype=torch.float16)
                parking.restore('colbert',self,torch)
                self.to('cuda')
                return
            self.encoder=AutoModel.from_pretrained(FAST_DATA/'colbert-fp16',local_files_only=True,
                torch_dtype=torch.float16,low_cpu_mem_usage=True,device_map={'':0})
            width=self.encoder.config.hidden_size
            self.projection=torch.nn.Linear(width,width,device='cuda',dtype=torch.float16)
            self.projection.load_state_dict(torch.load(COLBERT/'colbert_linear.pt',map_location='cpu',weights_only=True))
        def forward(self,tokens):
            hidden=self.encoder(**tokens,return_dict=True).last_hidden_state
            vectors=self.projection(hidden[:,1:])*tokens['attention_mask'][:,1:,None].float()
            return torch.nn.functional.normalize(vectors,dim=-1)
    class ColBERT:
        def __init__(self):
            self.tokenizer=AutoTokenizer.from_pretrained(FAST_DATA/'colbert-fp16',local_files_only=True)
            self.model=Encoder().eval();self.model.requires_grad_(False)
            self.initialization='prepared_parking_cache' if prepared else 'checkpoint'

        def _encode_batch(self, texts, max_length):
            tokens = self.tokenizer(
                texts, truncation=True, max_length=max_length, padding=True, return_tensors='pt'
            ).to('cuda')
            return self.model(tokens), tokens['attention_mask'][:, 1:]

        def score(self, query, passages, check):
            if not passages:
                return []
            scores = []
            batch_size = 16
            with torch.inference_mode():
                # A single query is padded to its own length.
                query_vectors, _ = self._encode_batch([query], 64)
                for start in range(0, len(passages), batch_size):
                    check()
                    vectors, mask = self._encode_batch(passages[start:start + batch_size], 128)
                    scores.append(_batch_maxsim(query_vectors, vectors, mask))
                return torch.cat(scores).cpu().tolist()
    return ColBERT()
