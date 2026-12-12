"""R2: ekstrak field referensi (*_id/*_ids/ref_*) yang ditulis per koleksi dari write_sites.json (baca-saja)."""
import json,collections,re,os,sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'harness'))
from auditpaths import WORK, work
d=json.load(open(WORK/'inventaris'/'write_sites.json'))['situs']
ref=collections.defaultdict(lambda: collections.defaultdict(set))
for s in d:
    if s['scope']!='app': continue
    tk=s.get('tulis_keys') or {}
    for c in s['colls'] or []:
        for grp,keys in tk.items():
            for k in keys:
                if re.search(r'(_id|_ids)$|^ref_|^source_|^parent',k):
                    ref[c][k].add(s['lokasi'])
out={c:{k:sorted(v)[:3] for k,v in f.items()} for c,f in ref.items()}
json.dump(out,open(os.path.join(work('r2'),'refs_fields.json'),'w'),indent=1)
for c in sorted(out):
    print(c, sorted(out[c]))
