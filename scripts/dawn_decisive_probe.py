"""Fixed diagnostic payload for the registered CTM engine. No checkpoint export."""

import re

from core.research.workflow.dawn_continuation import canonical, digest, require
from scripts import research_dawn_frozen as worker

PROBE = r"""
 torch.manual_seed(20261226)
 choices='甲乙丙丁'
 def score(prompt,vectors,verify=False):
  stem=prompt+'\n最终答案：'
  seq=ids(stem)
  candidates=[ids(stem+c) for c in choices]
  assert all(row[:-1]==seq for row in candidates)
  labels=[row[-1] for row in candidates]
  assert len(set(labels))==4
  batch=tensor([seq]*len(vectors))
  def forward():
   h=model.model(input_ids=batch,use_cache=True,return_dict=True).last_hidden_state
   return F.linear(h[:,-1].float(),model.lm_head.weight[labels].float())
  if verify:ref=forward()
  stats=[]
  hook=layer.register_forward_pre_hook(hook_for(vectors,stats),with_kwargs=True)
  try: out=forward()
  finally:hook.remove()
  assert torch.isfinite(out).all() and len(stats)==1
  assert (stats[0]-.12*vectors.norm(dim=-1)).abs().max()<.006
  if verify:assert torch.equal(ref[0],out[0]) and not torch.equal(out[0],out[1])
  return out
 @torch.no_grad()
 def encode(prompt):
  x=read_tokens(prompt)[0]
  return x,core.start(x,src)
 facts={}
 def oracle(state,x,st):
  # Only the supplied holder/color facts enter long memory. No answer or query in these keys.
  buf=torch.zeros_like(core.read(st))
  assert len(state)==4
  for j,fact in enumerate(state):
   if fact not in facts:
    facts[fact]=_rms(read_tokens(fact)[0][:,-1].float())
   buf[:,j]=facts[fact]
  native=dataclasses.replace(st.ctm,long=circuit.project(buf.to(st.activity.dtype)))
  fixed=dataclasses.replace(st,ctm=native)
  assert torch.allclose(core.read(fixed),buf,rtol=1e-4,atol=1e-4)
  return vector(fixed,x)
 with torch.no_grad():
  src=reason(read_tokens(pr['example'])[0])[0]
  test=[]
  for row in pr['test']:
   suffix='每次两人交换当时手里的文件夹，其他人不动。继续按顺序交接：\n'+row['suffix']
   x,st=encode(suffix)
   a,b=[oracle(row[k],x,st) for k in ('rightFacts','wrongFacts')]
   delta=(a-b).norm().item()
   assert delta>0
   zero=torch.zeros_like(a)
   empty,right,wrong=score(suffix,torch.cat([zero,a,b]),not test).tolist()
   explicit,swapped=[score(row[k]+'\n'+suffix,zero)[0].tolist() for k in ('state','wrong')]
   x,st=encode(row['target'])
   nxt=st
   for _ in range(3):nxt,_=core.tick(nxt,x)
   full,first,before=score(row['target'],torch.cat([zero,vector(st,x),vector(nxt,x)])).tolist()
   test.append(dict(id=row['id'],empty=empty,right=right,wrong=wrong,delta=delta,
                    explicit=explicit,swapped=swapped,full=full,first=first,before=before))
  put(outdir/'oracle.json',dict(test=test,unchanged=unchanged()))
  print('oracle',len(test),flush=True)
 clone=copy.deepcopy(circuit)
 learner=Integrated(clone,'CTM',slots=32)
 names={'temporal.w1','temporal.b1','temporal.w2','temporal.b2','gate_context','gate_bias'}
 cp={k:v for k,v in clone.named_parameters() if k in names}
 assert set(cp)==names and sum(p.numel() for p in cp.values())==8413184
 initial={k:p.detach().clone() for k,p in cp.items()}
 for p in cp.values():p.requires_grad_(True)
 def roll(x,st):
  for j in range(3):st,_=learner.tick(st,x)
  return vector(st,x)
 fit=pr['fit']
 cache=[encode(row['target']) for row in fit]
 free=nn.Parameter(torch.cat([vector(st,x) for x,st in cache]).detach().clone())
 opt=torch.optim.AdamW([dict(params=list(cp.values()),lr=.002),dict(params=[free],lr=.01)],weight_decay=0.)
 def predict(i):
  return score(fit[i]['target'],torch.cat([roll(*cache[i]),unit(free[i:i+1])]))
 @torch.no_grad()
 def evaluate(step):
  out=torch.stack([predict(i) for i in range(8)])
  correct=(out.argmax(-1)==targets[:,None]) & (out.eq(out.amax(-1,keepdim=True)).sum(-1)==1)
  print('step',step,correct.sum(0).tolist(),flush=True)
  return dict(step=step,scores=out.tolist()),bool(correct.all())
 targets=tensor([choices.index(row['gold']) for row in fit])
 history=[evaluate(0)[0]]
 rng=random.Random(20261226)
 order=list(range(8))
 stable=False
 gradients=[]
 for step in range(1,385):
  if step%8==1:rng.shuffle(order)
  i=order[(step-1)%8]
  opt.zero_grad(set_to_none=True)
  scores=predict(i)
  loss=F.cross_entropy(scores,targets[i:i+1].expand(2),reduction='sum')
  assert torch.isfinite(loss)
  loss.backward()
  norms=[torch.nn.utils.clip_grad_norm_(group['params'],1.,error_if_nonfinite=True).item() for group in opt.param_groups]
  if step==1:assert min(norms)>0 and any(p.grad is not None and p.grad.norm()>0 for k,p in cp.items() if k.startswith('temporal'))
  gradients.append(norms)
  opt.step()
  if step%16==0:
   check,ok=evaluate(step)
   history.append(check)
   if stable and ok:break
   stable=ok
 assert all(p.grad is None for p in model.parameters()) and all(p.grad is None for p in w.parameters())
 with torch.no_grad():
  change=sum((p.detach()-initial[k]).float().square().sum().item() for k,p in cp.items())
  assert math.isfinite(change) and change>0
  for row,ob in zip(pr['test'],test):
   x,st=encode(row['target'])
   ob['after']=score(row['target'],roll(x,st))[0].tolist()
 result=dict(test=test,history=history,gradients=gradients,updates=step,change=change,
             fit=[r['id'] for r in fit],gpu=uid,round=pr['round'],unchanged=unchanged(),
             source=sha(outdir/'run.py'))
 put(outdir/'result.json',result)
run('eval',REQUEST)
"""


def prepare(pin, child, cases):
    engine, _, manifest = worker.installed(pin)
    require(engine.endswith(worker.PROBE), "unrecognized loader")
    test = []
    for row in cases["test"]:
        item = {k: row[k] for k in ("id", "suffix", "target", "state", "wrong")}
        for field, name in (("state", "rightFacts"), ("wrong", "wrongFacts")):
            facts = re.findall(
                r"([甲乙丙丁])[^甲乙丙丁蓝红黄绿]*([蓝红黄绿])", row[field]
            )
            require(
                len(facts) == 4
                and "".join(x for x, y in facts) == "甲乙丙丁"
                and len({y for x, y in facts}) == 4,
                "bad slot facts",
            )
            item[name] = [x + "持有" + y + "夹" for x, y in facts]
        test.append(item)
    fit = [{k: row[k] for k in ("id", "target", "gold")} for row in cases["fit"]]
    payload = {
        "stage": "diagnostic",
        "arm": "CTM",
        "round": child,
        "gpu": 1,
        "example": worker.EXAMPLE,
        "test": test,
        "fit": fit,
    }
    program = (
        "from __future__ import annotations\nREQUEST="
        + repr(payload)
        + "\n"
        + engine.removesuffix(worker.PROBE)
        + PROBE
    )
    compile(program, "run.py", "exec")
    return program, {
        "engine": manifest,
        "program": digest(program.encode()),
        "inputs": digest(canonical(payload)),
    }
