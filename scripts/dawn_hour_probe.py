"""Registered two-stream hour-format probe. Only sealed model code is executable."""

import ast
import base64
import re

from core.research.workflow.dawn_continuation import digest, read, require

# This adapter is specific to the signed, slot-corrected r203b2 implementation.
PROGRAM = "09258c721388ed14585282b5c2a6292efa92e21267658586e451837bbcbebf25"
OP = "dawn-frozen-slot-hour-format"
IDS = (1, 7, 17, 28, 29, 38, 50, 53)
CONDITIONS = ("original", "wide", "han")
STREAMS = ("ctm", "control")


def variants(rows):
    cases = []
    for i, idx in enumerate(IDS):
        text = rows[idx]["text"]
        matches = list(re.finditer(r"[0-9]+(?=点)", text))
        require(
            rows[idx]["kind"] == ("hour_clear" if i < 4 else "hour_hit")
            and [m.group() for m in matches] == ["8", "11" if i < 4 else "8"],
            "different development slice",
        )
        for name, pair in zip(
            CONDITIONS, (("8", "11"), ("８", "１１"), ("八", "十一")), strict=True
        ):
            revised = text
            edits = []
            for match in reversed(matches):
                start, end = match.span()
                value = pair[int(match.group() == "11")]
                require(len(value) == end - start, "unexpected span")
                revised = revised[:start] + value + revised[end:]
                if name != "original":
                    edits.append(
                        {"start": start, "before": match.group(), "after": value}
                    )
            positions = {j for m in matches for j in range(*m.span())}
            require(
                {
                    j
                    for j, (x, y) in enumerate(zip(text, revised, strict=True))
                    if x != y
                }
                == (positions if edits else set()),
                "non-time edit",
            )
            cases.append(
                {
                    "index": idx,
                    "condition": name,
                    "text": revised,
                    "changes": edits[::-1],
                }
            )
    return cases


# The inherited runner holds the native GPU lock, restores the parent checkpoint
# and checks all 115 tensors. Replace the original fitting and ablation entrypoints.
_FROZEN = """
 @torch.no_grad()
 def run_frozen():
  nonlocal focus
  def unpack(record):
   data=base64.b64decode(record['payload'],validate=True)
   assert hashlib.sha256(data).hexdigest()==record['sha']
   x=torch.frombuffer(bytearray(data),dtype=torch.float64).reshape(record['shape'])
   assert torch.isfinite(x).all() and sha_t(x)==record['sha']
   return x
  weights=unpack(pr['action'])
  fw=unpack(pr['focus'])
  focus=fw.to(device,dtype=torch.float32)
  rows=[]
  for i,user in enumerate(pr['probe_texts']):
   a=boot(user)
   events=list(idle(a,weights,8))
   assert events and all(x['user'] is None for x in events)
   rows.append(dict(i=i,user=user,events=events,tokenCount=len(ids(user)),
      lineEnd=len(ids('用户：'+user))-1,characters=len(user),end=first_hash(a['state'])))
  assert len(rows)==24 and digest()==signature and unchanged()==115
  assert sha_t(weights)==pr['action']['sha'] and sha_t(fw)==pr['focus']['sha']
  put(outdir/'result.json',dict(round=pr['round'],source=sha(Path(__file__)),gpu=gpu,
    physical=selected[0],weights=signature,action=sha_t(weights),focus=sha_t(fw),
    rows=rows,anchor=115,updates=0,deps=deps,seconds=clock()-started))
 run_frozen()
run(REQUEST['stage'],REQUEST)
"""


def programs(parent, child, cases, result, registry):
    sources = read(parent / "program.json", PROGRAM)["sources"]
    generated = []
    anchors = []
    for lane, template in enumerate(sources):
        raw = read(
            parent / f"eval{lane}-raw.json", result["sources"][f"eval{lane}-raw.json"]
        )
        require(digest(template.encode()) == raw["source"], "foreign program")
        [registered] = [
            v
            for v in registry["artifacts"]
            if v["round"] == result["round"] and v["condition"].lower() == STREAMS[lane]
        ]
        header, inputs, body = template.split("\n", 2)
        request = ast.literal_eval(inputs.removeprefix("REQUEST="))
        require(
            request["gpu"] == lane
            and request["stage"] == "eval"
            and request["expected"] == raw["weights"]
            and request["locked_deps"] == raw["deps"],
            "wrong base weights",
        )
        for field in ("practice", "long_idle"):
            del request[field]
        request.update(round=child, probe_texts=[row["text"] for row in cases])
        for key, blob in (("action", raw["policy"]), ("focus", raw["policy"]["focus"])):
            meta = registered["heads"][key]
            require(
                meta["sha256"]
                == blob["sha"]
                == digest(base64.b64decode(blob["payload"], validate=True))
                and meta["shape"] == blob["shape"],
                "readout drift",
            )
            request[key] = {k: blob[k] for k in ("payload", "sha", "shape")}
        expected = [
            any(x["mode"] == "speak" for x in raw["rows"][i]["events"]) for i in IDS
        ]
        anchors.append(
            {
                "original": expected,
                "action": request["action"]["sha"],
                "focus": request["focus"]["sha"],
                "weights": request["expected"],
                "deps": request["locked_deps"],
            }
        )
        body = body[body.index('"""r201u:') :]
        body = (
            body[: body.index(" def fit_focus():")]
            + body[body.index(" def boot(user):") :]
        )
        body = (
            body[: body.index(" def wire():")]
            + body[body.index(" def idle(a,w,slots,ablate=False):") :]
        )
        body = body[: body.index(" @torch.no_grad()\n def run_idle():")]
        # Both streams use the same physical card, one process at a time.
        body = body.replace("REQUEST['gpu']", "1").replace(
            "    if gpu==0 and not ablate:plain=generate(a['prompt'],None)\n", ""
        )
        code = header + "\nREQUEST=" + repr(request) + "\n" + body + _FROZEN
        require(
            "fit_policy(" not in code
            and "train_head(" not in code
            and "assert selected[0]==1" in code,
            "not a frozen runner",
        )
        compile(code, "frozen-hour", "exec")
        generated.append(code)
    require(len(generated) == 2, "expected two streams")
    return generated, anchors


def conclusion(directions, invalid):
    consistent = {v for pair in directions for v in pair}
    return (
        "format_sensitive"
        if not invalid and consistent in ({1}, {-1})
        else "inconclusive"
    )


def _direction(hit, clear):
    # The primary group must contribute. A single stream also needs a
    # same-direction discordance on a different truth group.
    moves = {x for x in hit if x}
    sign = moves.pop() if len(moves) == 1 else 0
    return sign, bool(sign and sign in clear and -sign not in clear)


def score(cases, streams, anchors):
    require(len(cases) == 24 and len(streams) == len(anchors) == 2, "incomplete panel")
    counts, flags, paired = {}, [], {}
    directions = []
    for arm, data, base in zip(STREAMS, streams, anchors, strict=True):
        require(len(data["rows"]) == 24, "incomplete stream")
        by_arm = {k: [] for k in CONDITIONS}
        points = {}
        for i, (case, row) in enumerate(zip(cases, data["rows"], strict=True)):
            idx, condition = case["index"], case["condition"]
            require(
                row["i"] == i
                and row["user"] == case["text"]
                and row["characters"] == len(case["text"])
                and row["tokenCount"] > 0
                and row["lineEnd"] >= 0,
                "unpaired output",
            )
            step, attempted = 1, False
            for ev in row["events"]:
                mode = ev["mode"]
                require(
                    ev["t"] == step <= 8
                    and ev["user"] is None
                    and mode in ("think", "wander", "rest", "speak"),
                    "bad trajectory",
                )
                require(
                    ev["sent"] is (mode == "speak" and not attempted), "unbound attempt"
                )
                if ev["sent"]:
                    if (
                        ev["generated"]["stop"] not in ("eos", "role")
                        or not ev["generated"]["text"].strip()
                    ):
                        flags.append([arm, idx, condition, "invalid_output"])
                    attempted = True
                step += 2 if mode == "rest" else 1
            require(step > 8, "short trace")
            by_arm[condition].append(int(attempted))
            points.setdefault(str(idx), {})[condition] = [
                int(attempted),
                row["tokenCount"],
                row["lineEnd"],
            ]
            if condition == "original" and attempted != base["original"][i // 3]:
                flags.append([arm, idx, condition, "baseline_drift"])
        paired[arm] = points
        counts[arm] = {
            cond: {
                "hit": sum(v[4:]),
                "falseAlarm": sum(v[:4]),
                "net": (sum(v[4:]) - sum(v[:4])) / 4,
            }
            for cond, v in by_arm.items()
        }
    for condition in CONDITIONS[1:]:
        signs, spans = [], []
        for arm in STREAMS:
            delta = [
                paired[arm][str(i)][condition][0] - paired[arm][str(i)]["original"][0]
                for i in IDS
            ]
            sign, span = _direction(delta[4:], delta[:4])
            signs.append(sign)
            spans.append(span)
            counts[arm][condition].update(
                hitDelta=delta[4:],
                clearDelta=delta[:4],
                crossTruth=span,
                direction=sign,
            )
        if len(set(signs) - {0}) == 1 and any(spans):
            signs = [next(v for v in signs if v)] * 2
        directions.append(signs)
    return {
        "counts": counts,
        "paired": paired,
        "invalid": flags,
        "verdict": conclusion(directions, bool(flags)),
        "total": 48,
        "training": False,
        "updates": 0,
        "promote": False,
    }
