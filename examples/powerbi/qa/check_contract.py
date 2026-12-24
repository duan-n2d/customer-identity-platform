"""Static bindings, layout and independent semantic hand-check; not a DAX engine."""
from pathlib import Path
import json
import re
from collections import Counter, defaultdict
p = Path(__file__).resolve().parent.parent
model = p/'CIP Identity.SemanticModel/definition'
assert not (model/'relationships.tmdl').exists()
refs = {}
for f in (model/'tables').glob('*.tmdl'):
    refs[f.stem] = {n: kind.capitalize() for kind,n in re.findall(r"^\t(column|measure) '([^']+)'",f.read_text(),re.M)}
assert set(refs) == {"Coverage","Persons","Snapshot"}
n=0
visuals = sorted(p.rglob('visual.json'))
assert len(visuals) == 7, f'Expected 7 visuals, found {len(visuals)}'
for file in visuals:
    v=json.loads(file.read_text())
    pos=v["position"]
    assert 0 <= pos["x"] < pos["x"]+pos["width"]<=1280
    assert 0 <= pos["y"] < pos["y"]+pos["height"]<=720
    for state in v["visual"]["query"]["queryState"].values():
        for projection in state["projections"]:
            kind,obj = next(iter(projection["field"].items()))
            table=obj["Expression"]["SourceRef"]["Entity"]
            assert refs[table][obj["Property"]]==kind, projection
            n+=1
    page=json.loads((file.parent.parent.parent/'page.json').read_text())['displayName']
    tables={obj["Expression"]["SourceRef"]["Entity"] for state in v["visual"]["query"]["queryState"].values() for projection in state["projections"] for obj in projection["field"].values()}
    assert ("Coverage" not in tables if page.startswith("01") else "Persons" not in tables)
rows=[("CRM","P1"),("CRM","P1"),("CRM","P2"),("Web","P2"),("Web","P3")]
people=defaultdict(set)
counts=Counter(person for _,person in rows)
for source,person in rows: people[person].add(source)
assert len(people)==3
assert sum(len(sources)>1 for sources in people.values())==1
coverage={}
for source in {"CRM","Web"}:
    records=[p for s,p in rows if s==source]
    coverage[source]=(len(records),len(set(records)),sum(counts[p]>1 for p in records)/len(records))
assert coverage=={"CRM":(3,2,1.0),"Web":(2,2,0.5)}
assert sum(v[1] for v in coverage.values())==4!=len(people)
assert n == 15, f'Expected 15 visual field bindings, found {n}'
print(f"PASS {n} visual bindings, {len(visuals)} visual bounds, disconnected person/coverage pages and independent fixture (3 people, 1 multi-source; CRM100%, Web50%). No DAX runtime claim.")
