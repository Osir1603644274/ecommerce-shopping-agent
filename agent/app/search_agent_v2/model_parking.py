"""Park idle weights in read-only file-backed CPU tensors, without reloading models."""
import json
import os
import warnings
from .ann import FAST_DATA
from .assets import dump


class ModelParking:
    def __init__(self):self.states={};self.maps={}

    def available(self, name):
        root=FAST_DATA/'model-parking-v1'
        return (root/(name+'.json')).is_file() and (root/(name+'.bin')).is_file()

    def restore(self, name, module, torch):
        """Initialize a meta architecture from the already prepared inference cache.

        Avoid a second transient checkpoint copy on this memory-limited host.
        Nonpersistent buffers are restored too; no optimizer owns these parameters.
        """
        import numpy as np
        root=FAST_DATA/'model-parking-v1'
        file=root/(name+'.bin')
        meta=json.loads((root/(name+'.json')).read_text(encoding='utf-8'))
        parameters=list(module.named_parameters());buffers=list(module.named_buffers())
        tensors=parameters+buffers
        signature=[dict(name=k,shape=list(t.shape),dtype=str(t.dtype),bytes=t.numel()*t.element_size()) for k,t in tensors]
        if (meta.get('immutable_model_version')!='v2-fast-20261110'
                or meta['signature']!=signature or file.stat().st_size!=meta['bytes']):
            raise ValueError('Prepared model cache differs from this architecture')
        backing=np.memmap(file,mode='r',dtype=np.uint8)
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore',message='The given buffer is not writable')
            views={spec['name']:torch.frombuffer(backing,dtype=t.dtype,count=t.numel(),offset=spec['offset']).reshape(t.shape)
                   for spec,(_,t) in zip(meta['entries'],tensors)}
        for key,_ in parameters:
            parent,_,attribute=key.rpartition('.')
            module.get_submodule(parent)._parameters[attribute]=torch.nn.Parameter(views[key],requires_grad=False)
        for key,_ in buffers:
            parent,_,attribute=key.rpartition('.')
            module.get_submodule(parent)._buffers[attribute]=views[key]
        self.maps[name]=backing;self.states[name]=views
        module.requires_grad_(False)

    def park(self,name,module,torch):
        if name not in self.states:
            import numpy as np
            root=FAST_DATA/'model-parking-v1';root.mkdir(parents=True,exist_ok=True)
            file=root/(name+'.bin');receipt=root/(name+'.json')
            tensors=list(module.named_parameters())+list(module.named_buffers())
            signature=[dict(name=k,shape=list(t.shape),dtype=str(t.dtype),bytes=t.numel()*t.element_size()) for k,t in tensors]
            # NF4 state stays with the live model. Rewrite its backing once per
            # process so it always matches this instance's quantization state.
            if name=='qwen' or not receipt.exists():
                partial=file.with_suffix('.partial');offset=0;entries=[]
                with partial.open('wb') as stream:
                    for spec,(_,tensor) in zip(signature,tensors):
                        padding=(-offset)%8;stream.write(b'\0'*padding);offset+=padding
                        entries.append({**spec,'offset':offset})
                        values=tensor.detach().reshape(-1)
                        step=max(1,8*1024**2//tensor.element_size())
                        for start in range(0,values.numel(),step):
                            chunk=values[start:start+step].to('cpu').contiguous().view(torch.uint8).numpy()
                            stream.write(memoryview(chunk))
                        offset+=spec['bytes']
                os.replace(partial,file)
                dump(receipt,dict(signature=signature,entries=entries,bytes=offset,immutable_model_version='v2-fast-20261110'))
            meta=json.loads(receipt.read_text(encoding='utf-8'))
            if meta['signature']!=signature or file.stat().st_size!=meta['bytes']:raise ValueError('Parked model version differs; prepare a new cache version')
            backing=np.memmap(file,mode='r',dtype=np.uint8);self.maps[name]=backing
            with warnings.catch_warnings():
                warnings.filterwarnings('ignore',message='The given buffer is not writable')
                self.states[name]={spec['name']:torch.frombuffer(backing,dtype=t.dtype,count=t.numel(),offset=spec['offset']).reshape(t.shape)
                    for spec,(_,t) in zip(meta['entries'],tensors)}
        # References to the architecture/tokenizer and CPU views survive each
        # GPU move. Read-only weights are never mutated during inference.
        module.requires_grad_(False)
        for key,tensor in list(module.named_parameters())+list(module.named_buffers()):tensor.data=self.states[name][key]
