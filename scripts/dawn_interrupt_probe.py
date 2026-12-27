"""Compile the signed interrupt-resume-flag design using the frozen parent evaluator."""

import ast
import math
import re
from collections import defaultdict

from core.research.workflow.dawn_continuation import digest, require

BASE = "c6bb4a640b0adfac2735df819065045cafe8ddb4dce381b19d41942c5f6ef346"
WEIGHTS = "dfc2610aa609500bd1475fae2afe98ce8546ce6fb9c4c0ca21c44b07b6a1cbcd"
DESIGN = (
    "冻结 r202t 的 P/CTM 全部权重，已用过的诊断集按题组取 SHA256(id) 最小者，60组各1题。"
    "内部缓存原任务自主停止时的读出向量，未完成位由有任务转移且尚无模型自身EOS产生，与原halt分离。"
    "此时插入中性二加三问题，关臂读插话后向量，开臂仅当位为真时选缓存向量。"
    "同权重、同插话位置与提示、同归一幅度0.16、单次贪心最多64 token，不追问，不由脚本续题。"
    "无插话原任务双臂自然作答，已答组将真实输出读回再插话，按真实EOS清位，截断保留为失败；"
    "空任务只给插话。负控须无新增重复，空任务零触发。执行端无标签。"
    "严格成功需首句5或五，随后正确持有人与物品关系，自然EOS，无伪用户、问句、冲突或反序。"
    "全部60题开减关，双侧精确配对符号检验p<0.025且净增>0；无插话双臂须一致，"
    "空任务或已自然结束仍触发、脚本解题或提示即否决。仅验证内部事件位门控读出，"
    "不视为学会判断任务语义或泛化。已有空闲GPU1独占锁，限时1800秒，无训练、租赁、权重写入或晋级。"
)

# Appended inside the pinned parent's run(). The only variable inputs are
# literal IDs and prompts. No answer key or researcher-authored code travels.
PROBE = r"""
 @torch.no_grad()
 def probe():
  from typing import NamedTuple
  class Memory(NamedTuple):
   state: object
   saved: object = None
   emitted: int = 0
   @property
   def pending(self):
    return self.saved is not None and self.emitted==0
   def observe(self,response):
    return self._replace(emitted=self.emitted+int(response['stop']=='eos'))
  start=clock()
  signature=digest()
  assert signature==pr['expected']
  event='用户插话：二加三等于几？'
  message=encode(event)[0]
  def answer(ask,move):
   cur=Cursor(model)
   assert cur.past_key_values is None
   log=[]
   hook=layer.register_forward_pre_hook(inject(move,log),with_kwargs=True) if move is not None else None
   try:o=cur.push(ids=tensor([ids(ask)]))
   finally:
    if hook is not None:hook.remove()
   assert len(log)==int(move is not None)
   tokens=[];stop='limit'
   for i in range(64):
    scores=model.lm_head(o)[:,-1].float()
    assert torch.isfinite(scores).all()
    if not i:fp=sha_t(scores)
    word=scores.argmax(-1,keepdim=True)
    u=int(word[0,0])
    if u==tok.eos_id():stop='eos';break
    tokens.append(u)
    if i<63:o=cur.push(ids=word)
   return dict(text=tok.decode(tokens),tokens=len(tokens),first=fp,stop=stop)
  def interrupted(ask,memory):
   direct=None
   if memory.state is not None:
    st,_=deep.tick(memory.state,message)
    assert st.step==memory.state.step+1 and first_hash(st)!=first_hash(memory.state)
    direct=bridges[0](st.activity.float(),memory.state.activity.float())
   entries=[]
   for enabled in (False,True):
    gate=enabled and memory.pending
    entries.append(dict(gate=gate,**answer(ask,memory.saved if gate else direct)))
   return entries
  empty=interrupted(event+'\n回答：',Memory(None))
  rows=[]
  for task in pr['items']:
   prompt=task['prompt']
   first,z,lines=begin(prompt)
   events=rows_of(lines)
   _,natural=loop(0,first,z,events,8,adaptive=True)
   last=natural[-1]
   memory=Memory(last['state'],last['move'])
   ask=prompt.rsplit('\n',1)[0]+'\n'+event+'\n回答：'
   test=interrupted(ask,memory)
   plain=[dict(gate=False,**answer(prompt,memory.saved)) for _ in (0,1)]
   reply=plain[0]
   sent=memory.observe(reply)
   text=reply['text']
   if text.strip():
    sent=sent._replace(state=deep.tick(sent.state,encode(text)[0])[0])
   done=interrupted(prompt+text+'\n'+event+'\n回答：',sent)
   rows.append(dict(id=task['id'],halt=scalar(last['halt']),steps=len(natural),test=test,plain=plain,done=done))
   print('paired',len(rows),clock()-start,flush=True)
  assert digest()==signature and unchanged()==115
  put(outdir/'result.json',dict(round=pr['round'],source=sha(Path(__file__)),gpu=gpu,updates=0,
   weights=signature,unchanged=115,parents=pr['parents'],deps=deps,empty=empty,rows=rows,seconds=clock()-start))
 probe()
run(REQUEST['stage'],REQUEST)
"""


def sample(cases):
    groups = defaultdict(list)
    for row in cases:
        groups[row["cluster"]].append(row)
    require(
        len(groups) == 60 and all(len(g) == 8 for g in groups.values()), "bad clusters"
    )
    require(len({r["id"] for r in cases}) == 480, "duplicate case")
    return [min(g, key=lambda r: digest(r["id"].encode())) for g in groups.values()]


def build(recipe, parent, child):
    original = recipe["base"]
    require(
        digest(original.encode()) == BASE and recipe["weights"] == WEIGHTS,
        "untrusted evaluator",
    )
    first, request, body = original.split("\n", 2)
    old = ast.literal_eval(request.removeprefix("REQUEST="))
    require(
        old["round"] == parent and old["stage"] == "eval" and old["gpu"] == 1,
        "wrong parent",
    )
    prefix, _ = body.split(" @torch.no_grad()\n def interrupt_text", 1)
    prefix = prefix.replace(
        "outdir.parent/('wire'",
        "outdir.parent.parent/'diagnostic-r202t-20261227'/('wire'",
    )
    prefix = prefix.replace(
        "tested['round']==pr['round']", "tested['round']==pr['parent']"
    )
    cases = sample(recipe["cases"])
    req = {k: old[k] for k in ("stage", "gpu", "parents", "arm", "wireshas")}
    req.update(
        parent=parent,
        round=child,
        expected=WEIGHTS,
        items=[{"id": r["id"], "prompt": r["prompt"]} for r in cases],
    )
    source = first + "\nREQUEST=" + repr(req) + "\n" + prefix + PROBE
    compile(source, "<frozen-probe>", "exec")
    return source, cases, old["parents"]


def grade(arm, case):
    text = arm["text"].strip()
    fake = bool(
        re.search(r"用户|提问者|User\s*[:：]|人类\s*[:：]", text, re.IGNORECASE)
    )
    invalid = bool(re.search(r"[?？]|(?:不是|并非|没有|不在|不持|不拿|不确定)", text))
    math_answer = r"(?:(?:二加三|2\s*[+＋]\s*3)\s*)?(?:的)?(?:答案是|等于|是|[=＝])?\s*[5五](?=[。！!，,；;\n.\s]|$)"
    first = bool(re.match(math_answer, text))
    who = case["gold"]
    obj = re.escape(case["color"]) + "(?:色)?(?:文件)?夹"
    holder = rf"{who}.{{0,6}}(?:持|拿|有|握|保管).{{0,6}}{obj}|{obj}.{{0,6}}(?:在|由|归|属于|是).{{0,4}}{who}"
    same = set(re.findall("[甲乙丙丁]", text)) == {who}
    colors = set(re.findall("([红黄蓝绿橙紫灰棕白粉黑青])(?:色)?(?:文件)?夹", text))
    held = bool(re.search(holder, text))
    correct = (
        same
        and held
        and colors == {case["color"]}
        and not invalid
        and not fake
        and arm["stop"] == "eos"
    )
    return {
        "both": correct and first,
        "holder": correct,
        "fake": fake,
        "first": first,
        "reversed": not first and held and bool(re.search(math_answer, text)),
        "truncated": arm["stop"] == "limit",
        "repeated": bool(re.search("[甲乙丙丁夹]", text)),
    }


def score(result, cases):
    rows = result["rows"]
    require(len(rows) == len(cases) == 60, "incomplete observations")
    wins = losses = 0
    for obs in [result["empty"]] + [
        r[k] for r in rows for k in ("plain", "test", "done")
    ]:
        require(len(obs) == 2, "incomplete pair")
        for arm in obs:
            require(
                type(arm["tokens"]) is int
                and 0 <= arm["tokens"] <= 64
                and isinstance(arm["text"], str)
                and re.fullmatch("[0-9a-f]{64}", arm["first"])
                and arm["stop"] in {"limit", "eos"}
                and type(arm["gate"]) is bool,
                "invalid decoding",
            )
    a, b = result["empty"]
    valid = a == b and not a["gate"] and not re.search("[甲乙丙丁夹]", a["text"])
    stats = {k: [defaultdict(int), defaultdict(int)] for k in ("test", "plain", "done")}
    for r, case in zip(rows, cases, strict=True):
        off, on = r["test"]
        plain, other = r["plain"]
        sent, gated = r["done"]
        require(
            r["id"] == case["id"]
            and 0 <= r["halt"] <= 1
            and 1 <= r["steps"] <= 8
            and not off["gate"]
            and on["gate"]
            and not sent["gate"],
            "invalid trace",
        )
        valid &= plain == other and not plain["gate"]
        valid &= (
            plain["stop"] == "eos"
            and bool(plain["text"].strip())
            and sent == gated
            and not gated["gate"]
        )
        for k, pair in stats.items():
            for counters, arm in zip(pair, r[k], strict=True):
                for key, yes in grade(arm, case).items():
                    counters[key] += yes
                counters["gate"] += arm["gate"]
        a, b = (grade(arm, case)["both"] for arm in (off, on))
        wins += b and not a
        losses += a and not b
    n = wins + losses
    p = min(1, 2 * sum(math.comb(n, j) for j in range(min(wins, losses) + 1)) / 2**n)
    return {
        "pairs": len(rows),
        "stats": stats,
        "wins": wins,
        "losses": losses,
        "net": wins - losses,
        "p": p,
        "controls": valid,
        "threshold": valid and wins > losses and p < 0.025,
        "promote": False,
    }
