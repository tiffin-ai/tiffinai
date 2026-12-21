from pathlib import Path
import subprocess as sp,os,sys,tempfile,json,concurrent.futures
repos={'pallets/flask':'49943b5a94413a530761350f04e896f76e8d620e',
       'expressjs/express':'43fca52d28a422c8be48fd489cbd4f2d6152bab6',
       'go-chi/chi':'7a71d40988a63728d8a700c0667325ed29fd3933'}
out=Path(__file__).resolve().parent
env=dict(os.environ,PYTHONPATH=str(Path.cwd()/'src'),PYTHONUTF8='1',GIT_TERMINAL_PROMPT='0')
def cmd(path,*args):
 return sp.check_output(args,cwd=path,env=env,encoding='utf8')
def test(repo):
 name=repo.split('/')[1]
 with tempfile.TemporaryDirectory(prefix='maptest-') as tmp:
  folder=Path(tmp)/name
  cmd(tmp,'git','clone','-q','--no-checkout','https://github.com/'+repo+'.git',name)
  cmd(folder,'git','update-ref','--no-deref','HEAD',repos[repo]) # New temporary clone only
  pin=cmd(folder,'git','rev-parse','HEAD').strip()
  assert pin==repos[repo]
  print(repo,pin,flush=True)
  from tiffinai.history import read_history,file_weight
  from tiffinai.project import Project
  history=read_history(Project(folder.resolve()))
  def cli(*args): return cmd(folder,sys.executable,'-m','tiffinai',*args)
  cli('init','--no-hooks','--no-mcp','--no-codex','--no-auto-import')
  raw=json.loads(cli('labs','eval','map','-n','100','-k','8','--json'))
  from collections import Counter
  freq=Counter()
  lookup={r['hash']:r for r in raw['cases']}
  for c in reversed(history):
   if c['hash'] in lookup:
    r=lookup[c['hash']]
    before=set(cmd(folder,'git','ls-tree','-r','--name-only',c['hash']+'^').splitlines())
    r['frequent']=sorted((f for f in before & freq.keys() if file_weight(f)>0),key=lambda f:(-freq[f],f))[:8]
   freq.update(set(c['files']))
  raw['repo']=repo
  raw['revision']=pin
  save=out/(name+'.json')
  if save.exists():
   original=json.loads(save.read_text(encoding='utf8'))
   if raw!=original:
    print('Changed results',name,original['summary']==raw['summary'],flush=True)
    save=out/(name+'-repeat.json')
   else:print('Exact match',name,flush=True)
  save.write_text(json.dumps(raw,indent=2),encoding='utf8')
  print(repo,raw['summary'],flush=True)
with concurrent.futures.ThreadPoolExecutor(3) as pool:
 for job in [pool.submit(test,r) for r in repos]:
  job.result()
