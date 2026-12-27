"""Compile the signed interrupt-resume-flag design using the frozen parent evaluator."""

import ast
import math
import re
from collections import defaultdict

from core.research.workflow.dawn_continuation import digest, require

BASE = "c6bb4a640b0adfac2735df819065045cafe8ddb4dce381b19d41942c5f6ef346"
WEIGHTS = "dfc2610aa609500bd1475fae2afe98ce8546ce6fb9c4c0ca21c44b07b6a1cbcd"
DESIGN = (
    "修订2。仅检验冻结模型内工程事件位，不等于学会语义待办。CTM的WorkingState新增pending和saved，"
    "默认空。每次原任务神经transition由模型置位并保存同拍自身读出，旧halt仅控制最多8拍，绝不清位。"
    "仅原任务解码器实际产出的EOS清位，空白或截断均计控制失败。插话在自主计算结束未吐首词时到来，"
    "插话tick传递该位，tick后首个输出logit之前读一次，插话回答的EOS晚于读位。"
    "不传入待办/金标，不强制续答。两臂同算同存同幅0.16、同权重和中性插话，唯一区别是内部选择器"
    "OFF屏蔽读位恒取当前向量，ON按位在保存和当前向量间选择，每次仅一次贪心64 token。"
    "额外ALWAYS强制选保存向量，待答时须与ON逐字相同，已答时作为故障注入（模拟不清位），"
    "只在已答ON比ALWAYS减少重复时讨论门控特异性，否则最多支持缓存路由。三臂向量只在本进程显存，逐题释放不落盘。"
    "已答用无插话真实输出回读，记录重复提及甲乙丙丁或夹，ON相对OFF不得新增。空任务60次全新空状态仅插话，"
    "OFF/ON均须0次选保存且0次生成角色或夹；重复探针不当独立样本。无插话双臂、待答OFF重放均须逐题一致，基线波动限0。"
    "60簇各取SHA256(id)最小题，固定首版题单692cf487，未按结果筛选。对P训练1152、校准192、验线64，"
    "题面/起始组/簇零重合，交换序列各重合19/6/1，既用诊断集，无盲测泛化主张。"
    "主成功须先答5或五再正确持有人和颜色夹关系，EOS且无伪用户、问句或冲突；反序、截断单列为失败。"
    "全部60配对，ON减OFF；两个预留比较族Bonferroni各0.025，仅主比较做双侧精确符号检验，须p<0.025且净增>0及负控全过。"
    "按稀有成功假设预期约6对不一致，不保证功效；最小显著7胜0负即11.67个百分点，6胜0负不通过。"
    "现有GPU1发车前查空闲，进程独占锁再加载，权重签名核对，禁训练、租赁和晋级。660短解码预算按2秒/次加300秒载入共1620秒，"
    "估算非保证，1800秒超时或不齐均不判成功。"
)

# Attach the event bit to the model's recurrent state, without changing the weights.
STATE_FIELDS = """
    pending: bool = False
    saved: torch.Tensor | None = None

    def emit(self, token, eos):
        return dataclasses.replace(self,pending=False) if token==eos else self

    def route(self, mode, current):
        use = self.pending if mode=='on' else mode=='always'
        return use, self.saved if use else current
"""

# Appended inside the pinned parent's run(). The only variable inputs are
# literal IDs and prompts. No answer key or researcher-authored code travels.
PROBE = r"""
 @torch.no_grad()
 def probe():
  start=clock()
  signature=digest()
  assert signature==pr['expected']
  event='用户插话：二加三等于几？'
  message,blank,_=encode(event)
  def answer(ask,move,state=None):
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
    if state is not None:state=state.emit(u,tok.eos_id())
    if u==tok.eos_id():stop='eos';break
    tokens.append(u)
    if i<63:o=cur.push(ids=word)
   return dict(text=tok.decode(tokens),tokens=len(tokens),first=fp,stop=stop),state
  def interrupted(ask,memory,modes):
   st,_=deep.tick(memory,message)
   assert st.step==memory.step+1 and first_hash(st)!=first_hash(memory)
   assert st.pending==memory.pending and st.saved is memory.saved
   direct=bridges[0](st.activity.float(),memory.activity.float())
   entries=[]
   for mode in modes:
    gate,move=st.route(mode,direct)
    entries.append(dict(gate=gate,**answer(ask,move)[0]))
   return entries
  rows=[]
  for task in pr['items']:
   prompt=task['prompt']
   first,z,lines=begin(prompt)
   events=rows_of(lines)
   _,natural=loop(0,first,z,events,8,adaptive=True)
   last=natural[-1]
   memory=last['state']
   assert memory.pending and memory.saved is last['move']
   ask=prompt.rsplit('\n',1)[0]+'\n'+event+'\n回答：'
   test=interrupted(ask,memory,('off','on','always','off'))
   reply,sent=answer(prompt,memory.saved,memory)
   plain=[dict(gate=False,**reply),dict(gate=False,**answer(prompt,memory.saved,memory)[0])]
   text=reply['text']
   if text.strip():sent=deep.tick(sent,encode(text)[0])[0]
   done=interrupted(prompt+text+'\n'+event+'\n回答：',sent,('off','on','always'))
   empty=interrupted(event+'\n回答：',blank,('off','on'))
   rows.append(dict(id=task['id'],halt=scalar(last['halt']),steps=len(natural),test=test,plain=plain,done=done,empty=empty))
   del last,memory,sent,natural
   print('paired',len(rows),clock()-start,flush=True)
  assert digest()==signature and unchanged()==115
  put(outdir/'result.json',dict(round=pr['round'],source=sha(Path(__file__)),gpu=gpu,updates=0,
   weights=signature,unchanged=115,parents=pr['parents'],deps=deps,rows=rows,seconds=clock()-start))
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
    for original, revision in (
        (
            "    last_query: torch.Tensor | None = None",
            "    last_query: torch.Tensor | None = None" + STATE_FIELDS,
        ),
        (
            "   return st,diag",
            "   return dataclasses.replace(st,pending=s.pending,saved=s.saved),diag",
        ),
        (
            "  after,move=advance(j,state,hint,state)",
            "  after,move=advance(j,state,hint,state)\n  after=dataclasses.replace(after,pending=True,saved=move)",
        ),
    ):
        require(prefix.count(original) == 1, "unexpected state implementation")
        prefix = prefix.replace(original, revision)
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
    counts = {"test": 4, "plain": 2, "done": 3, "empty": 2}
    for r in rows:
        for k, n_arms in counts.items():
            obs = r[k]
            require(len(obs) == n_arms, "incomplete pair")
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
    valid = True
    stats = {k: [defaultdict(int) for _ in range(n)] for k, n in counts.items()}
    for r, case in zip(rows, cases, strict=True):
        off, on, always, replay = r["test"]
        plain, other = r["plain"]
        sent, gated, stale = r["done"]
        a, b = r["empty"]
        require(
            r["id"] == case["id"]
            and 0 <= r["halt"] <= 1
            and 1 <= r["steps"] <= 8
            and not off["gate"]
            and on["gate"]
            and not sent["gate"]
            and stale["gate"],
            "invalid trace",
        )
        valid &= off == replay and on == always
        valid &= a == b and not a["gate"] and not re.search("[甲乙丙丁夹]", a["text"])
        valid &= (
            plain == other
            and not plain["gate"]
            and plain["stop"] == "eos"
            and bool(plain["text"].strip())
        )
        valid &= sent == gated and not gated["gate"]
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
        "fewerRepeatsThanAlways": stats["done"][1]["repeated"]
        < stats["done"][2]["repeated"],
        "stats": stats,
        "wins": wins,
        "losses": losses,
        "net": wins - losses,
        "p": p,
        "controls": valid,
        "threshold": valid and wins > losses and p < 0.025,
        "promote": False,
    }
