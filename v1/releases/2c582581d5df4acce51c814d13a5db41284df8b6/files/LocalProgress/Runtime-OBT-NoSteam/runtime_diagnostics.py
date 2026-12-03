"""Best-effort observation only. Never use for saves, receipts or commands."""
import json
from pathlib import Path

def append(path,body):
    raw=json.dumps(body,ensure_ascii=False)+'\n'
    try:
        with Path(path).open('a',encoding='utf8') as stream:stream.write(raw)
    except OSError:return False
    return True
