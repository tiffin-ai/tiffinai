from pathlib import Path
import json,statistics,csv,sys
out=Path(__file__).resolve().parent
rows=[]
cases=[]
for name in ['flask','express','chi','all']:
 if name!='all':
  data=json.loads((out/(name+'.json')).read_text(encoding='utf8'))
  group=data['cases']
  assert len(group)==len(set(c['hash'] for c in group))==100
  cases+=group
 else: group=cases
 for sample,subset in [('All',group),('Multiple files',[c for c in group if len(c['files'])>1])]:
  scores=[]
  for c in subset:
   truth=set(c['files'])
   scores.append([len(set(c[k])&truth)/len(truth) for k in ['found','baseline_found','frequent']])
  means=list(map(statistics.mean,zip(*scores)))
  hits=[sum(x>0 for x in s) for s in zip(*scores)]
  wl=[sum((m>f,m==f,m<f)[i] for m,b,f in scores) for i in range(3)]
  row=[name,sample,len(subset),*[round(100*x,2) for x in means],*hits,*wl]
  rows.append(row)
  print(row)
  if sample=='All' and name!='all':
   assert abs(means[0]-data['summary']['recall'])<1e-8 and abs(means[1]-data['summary']['baseline_recall'])<1e-8
if '--write' in sys.argv:  # scores.csv is published: checking it must not change it
 with (out/'scores.csv').open('w',newline='') as file:
  w=csv.writer(file)
  w.writerow(['Repo','Subset','Changes','Map recall %','Code search recall %','Frequency recall %','Map hits','Search hits','Frequency hits','Map wins vs frequency','Ties','Map losses vs frequency'])
  w.writerows(rows)
