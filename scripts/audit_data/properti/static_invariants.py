"""R6 — invarian statis atas snapshot HEAD (data seed): JE seimbang/unik sumber, AR/AP outstanding, stok vs movement."""
import pickle,collections,json,os,tempfile
d=list(pickle.load(open(os.environ.get('AUDIT_SNAPSHOT') or os.path.join(os.environ.get('AUDIT_WORK_DIR') or os.path.join(tempfile.gettempdir(),'erp_audit'),'snapshot_head.pkl'),'rb')).values())[0]
out={}
je=[x for x in d['journal_entries'] if not x.get('deleted_at')]
out['je_total']=len(je)
out['je_tidak_seimbang']=[x['doc_no'] for x in je if abs(sum(l.get('dr',0) for l in x['lines'])-sum(l.get('cr',0) for l in x['lines']))>0.01]
c=collections.Counter((x['source_type'],x.get('source_id')) for x in je if x.get('status')=='posted' and x.get('source_id') and not x.get('reversal_of'))
out['je_sumber_ganda']=[k for k,v in c.items() if v>1][:10]
for coll,tot,paid,out_k in (('ar_invoices','total_amount','paid_amount','outstanding'),('ap_invoices','total_amount','paid_amount','outstanding')):
    rows=[x for x in d.get(coll,[]) if not x.get('deleted_at')]
    bad=[x.get('invoice_no') or x['id'][:6] for x in rows if x.get(out_k,0)<-0.005 or x.get(paid,0)>x.get(tot,0)+0.015 or (x.get(tot) is not None and abs(x.get(out_k,0)-(x.get(tot,0)-x.get(paid,0)))>0.02 and x.get('status') not in ('written_off','cancelled','void','voided'))]
    out[coll]={'n':len(rows),'melanggar':bad[:10],'jumlah_melanggar':len(bad)}
print(sorted(k for k in d if 'stock' in k or 'inventor' in k or 'movement' in k or 'ledger' in k))
for k in d:
    if k in('stock_ledger','stock_movements','inventory_movements','stock_balances','inventory_balances','stock_levels'):
        print(k,len(d[k]),list(d[k][0].keys())[:20] if d[k] else '')
print(json.dumps(out,indent=1,default=str))
mv=[x for x in d['inventory_movements'] if not x.get('deleted_at')]
bal=collections.defaultdict(float);val=collections.defaultdict(float)
for x in mv: bal[(x['outlet_id'],x['item_id'])]+=x['qty']; val[(x['outlet_id'],x['item_id'])]+=x.get('total_value',0) or 0
neg=[k for k,v in bal.items() if v<-1e-9]
print('stok: kunci',len(bal),'saldo<0:',len(neg),'nilai<0:',sum(1 for v in val.values() if v<-0.01), collections.Counter(x['movement_type'] for x in mv).most_common(6))
print('tanda qty: keluar positif?',sum(1 for x in mv if x['movement_type'] in('issue','sale','transfer_out','usage') and x['qty']>0))
