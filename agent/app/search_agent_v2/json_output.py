"""Strict JSON parsing with one lossless normalization of split merged objects."""
import json


def parse(raw,stage):
    text=raw.strip()
    if text.startswith('```json') and text.endswith('```'):text=text[7:-3]
    try:return json.loads(text),None,None
    except ValueError as error:
        if stage=='update_plan':
            try:
                parts=json.loads('['+text+']')
                if len(parts)==2 and all(isinstance(p,dict) for p in parts):
                    if {frozenset(p) for p in parts}=={frozenset({'update'}),frozenset({'decision'})}:
                        return {k:v for p in parts for k,v in p.items()},None,'joined_two_exact_merged_objects'
            except ValueError:pass
        return None,str(error),None
