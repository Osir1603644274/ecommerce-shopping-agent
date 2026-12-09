"""Extract only provisional answer text, never model JSON or tool arguments."""
import json
import re


def answer_draft(raw):
    action=re.search(r'(?<!\\)"action"\s*:\s*"(?:answer|clarify)"',raw)
    if not action:return ''
    start=re.search(r'(?<!\\)"text"\s*:\s*"',raw[action.end():])
    if not start:return ''
    value=raw[action.end()+start.end():]
    # Finish the incomplete JSON string at the last valid character boundary.
    end=0;escaped=False
    for i,ch in enumerate(value):
        if ch=='"' and not escaped:
            end=i;break
        escaped=(not escaped) if ch=='\\' else False
    else:end=len(value)
    value=value[:end]
    for trim in range(min(7,len(value)+1)):
        try:return json.loads('"'+(value[:-trim] if trim else value)+'"')[:1800]
        except (ValueError,TypeError):pass
    return ''
