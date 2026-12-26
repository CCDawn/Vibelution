"""Registered, frozen 4B probe. Only the operator-installed engine may run."""

import base64
import importlib.util
import json
import re
import shlex
import subprocess
from pathlib import Path

from core.research.workflow.dawn_binding import ARMS
from core.research.workflow.dawn_continuation import canonical, digest, require

# No generated program, shell command or label comes from a proposal or a batch.
ASSETS = ("loader.inc", "wcore.py", "integrated.inc", "transport.py")
EXAMPLE = (
    "已解示例：最初，赵、钱、孙、李分别持有蓝夹、红夹、黄夹、绿夹，每人一件。"
    "按顺序进行9次交接，每次两人交换当时手里的文件夹，其他人不动："
    "1）赵和钱；2）孙和李；3）钱和孙；4）赵和李；5）钱和李；6）赵和孙；7）李和赵；8）孙和钱；9）赵和钱。"
    "跟踪所问的绿夹，初始及每次交接后的持有人依次为李→李→孙→钱→钱→李→李→赵→赵→钱。最终答案：钱"
)

PROBE = r"""
 with torch.no_grad():
  src=reason(read_tokens(pr['example'])[0])[0]
  results=[]
  for prompt in pr['inputs']:
   x=read_tokens(prompt)[0]
   a=vector(core.start(x,src),x)
   stem=prompt+'\n最终答案：'
   seq=ids(stem)
   possible=[ids(stem+c) for c in '甲乙丙丁']
   assert all(p[:-1]==seq for p in possible)
   labels=[p[-1] for p in possible]
   assert len(set(labels))==4
   batch=tensor([seq,seq])
   if not results:
    ref=head(Cursor(model).push(ids=batch))
   amps=[]
   hook=layer.register_forward_pre_hook(hook_for(torch.cat([torch.zeros_like(a),a]),amps),with_kwargs=True)
   try: scores=head(Cursor(model).push(ids=batch))
   finally: hook.remove()
   if not results:
    assert torch.equal(ref[0],scores[0]) and not torch.equal(scores[0],scores[1])
    assert torch.equal(a,vector(core.start(x,src),x))
   assert len(amps)==1 and amps[0][0]==0 and abs(amps[0][1].item()-.12)<.006
   assert torch.isfinite(scores).all()
   b,e=scores[:,labels].tolist()
   results.append(dict(input=hashlib.sha256(prompt.encode()).hexdigest(),base=b,early=e,
    state=hashlib.sha256(a.contiguous().cpu().numpy().tobytes()).hexdigest()))
  assert len(results)==144
  result=dict(values=results,round=pr['round'],gpu=uid,updates=0,unchanged=unchanged(),
              wire=True,source=sha(outdir/'run.py'))
  put(outdir/'result.json',result)
  print('DAWN_RESULT '+json.dumps(result,allow_nan=False),flush=True)
run('eval',REQUEST)
"""


def installed(pin):
    folder = Path(__file__).resolve().parent / "binding-assets"
    require(not folder.is_symlink(), "unsafe engine")
    parts = {}
    for n in ASSETS:
        f = folder / n
        require(f.is_file() and not f.is_symlink(), "missing registered engine")
        parts[n] = f.read_bytes()
    manifest = {n: digest(x) for n, x in parts.items()}
    manifest["adapter"] = digest(Path(__file__).read_bytes())
    require(digest(canonical(manifest)) == pin, "unregistered engine")
    loader, core, integrated, _ = [v.decode() for v in parts.values()]
    engine = loader.replace(
        "def run(mode,pr):",
        core.replace("from __future__ import annotations", "") + "\ndef run(mode,pr):",
    )
    head, separator, _ = integrated.partition(" def short_probe(")
    require(
        separator and "reader=plain if st.arm=='plain' else core" in head,
        "unknown CTM engine",
    )
    head = head.replace(
        "reader=plain if st.arm=='plain' else core", "assert st.arm=='CTM'; reader=core"
    )
    engine += "\n" + head + PROBE
    return engine, folder / "transport.py", manifest


def prepare(pin, child, cases):
    engine, _, manifest = installed(pin)
    inputs = [r["arms"][arm]["target"] for r in cases for arm in ARMS]
    payload = {
        "stage": "eval",
        "arm": "CTM",
        "round": child,
        "gpu": 1,
        "example": EXAMPLE,
        "inputs": inputs,
    }
    program = (
        "from __future__ import annotations\nREQUEST=" + repr(payload) + "\n" + engine
    )
    compile(program, "run.py", "exec")
    return program, {
        "engine": manifest,
        "program": digest(program.encode()),
        "inputs": digest(canonical(inputs)),
    }


def remote(pin, command, *, data=None, timeout=20):
    _, path, manifest = installed(pin)
    src = path.read_bytes()
    require(digest(src) == manifest["transport.py"], "transport changed")
    spec = importlib.util.spec_from_file_location("registered_dawn_transport", path)
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    prefix = (
        "test $(hostname) = "
        + shlex.quote(transport.REMOTE_HOSTNAME.decode().strip())
        + " && cd "
        + shlex.quote(transport.REMOTE_DIR)
        + " && "
    )
    response = subprocess.run(
        transport.remote_argv(transport.CONNECTION, prefix + command),
        input=data,
        timeout=timeout,
        capture_output=True,
        check=False,
    )
    if response.returncode:
        raise RuntimeError(
            f"registered probe failed, exit {response.returncode}; check worker receipt"
        )
    return response.stdout.decode()


def idle(pin):
    data = remote(
        pin,
        "nvidia-smi -i 1 --query-gpu=memory.used,utilization.gpu --format=csv,noheader,nounits",
    )
    used, util = map(int, data.strip().split(","))
    return 0 <= used < 256 and util == 0


def execute(pin, child, program, sha):
    require(
        re.fullmatch(r"rnd_[0-9a-f]{32}", child) and digest(program.encode()) == sha,
        "wrong dispatch",
    )
    # O_EXCL job directory, native GPU lease inside the loader, no retries on lost ACK.
    script = f"""import base64,hashlib,os,subprocess
from pathlib import Path
os.umask(0o077)
root=Path.cwd().parent/'binding-{child}'
root.mkdir()
src=root/'run.py'
src.write_bytes(base64.b64decode('{base64.b64encode(program.encode()).decode()}'))
if hashlib.sha256(src.read_bytes()).hexdigest()!='{sha}': raise ValueError('transport mismatch')
os.environ.update(OMP_NUM_THREADS='2',MKL_NUM_THREADS='2',HF_HUB_OFFLINE='1',DAWN_R173_HOME=str(Path.home()))
os.nice(12)
with (root/'worker.log').open('xb') as log:
 proc=subprocess.run(['timeout','-k','10','300',str(Path.home()/'anaconda3/envs/llm/bin/python'),'-Bu',str(src)],stdout=log,stderr=subprocess.STDOUT)
(root/'exit').write_text(str(proc.returncode))
proc.check_returncode()
print('DAWN_RESULT '+(root/'result.json').read_text())
"""
    text = remote(pin, "python3 -B -", data=script.encode(), timeout=345)
    [record] = [
        line.removeprefix("DAWN_RESULT ")
        for line in text.splitlines()
        if line.startswith("DAWN_RESULT ")
    ]
    result = json.loads(record)
    require(
        result["source"] == sha and result["round"] == child, "unknown GPU response"
    )
    return result
