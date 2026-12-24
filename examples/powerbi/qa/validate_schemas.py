from pathlib import Path
import json, concurrent.futures, urllib.request, functools
from jsonschema import validators
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7
p=Path(__file__).resolve().parent.parent
@functools.cache
def retrieve(uri):
 with urllib.request.urlopen(uri,timeout=30) as r: return Resource.from_contents(json.load(r), default_specification=DRAFT7)
registry=Registry(retrieve=retrieve)
files=[f for f in p.rglob('*') if f.suffix in ('.json','.pbip','.pbir','.pbism')]
def check(f):
 d=json.loads(f.read_text())
 s=retrieve(d['$schema']).contents
 v=validators.validator_for(s)(s,registry=registry)
 errs=list(v.iter_errors(d))
 if errs:return (str(f.relative_to(p)),[e.message for e in errs])
 return (str(f.relative_to(p)),[])
with concurrent.futures.ThreadPoolExecutor(5) as exec:
 failed=0
 for f,e in exec.map(check,files):
  failed+=bool(e)
  print(f, 'PASS' if not e else e,flush=True)
 raise SystemExit(bool(failed))
