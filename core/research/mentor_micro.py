"""One preregistered, independently reviewed micro-Dawn study per immutable ID."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from core.infrastructure.file_lock import cross_process_file_lock
from core.infrastructure.owned_process import OwnedProcess

from .mentor_agenda import agenda, agenda_status, choices, outlook
from .mentor_bus import MentorBus
from .mentor_codex import structured_turn
from .mentor_ledger import MentorLedger
from .mentor_library import cards, sha, snapshot, sources_digest
from .mentor_local import _read
from .mentor_loop import _ROLES
from .workflow.contracts import sha256_hex

RULE = (
    "Exploratory screening only. Require >=4 additional correct delayed blind /64, "
    "no lower dev /32 and no lower immediate /64 vs equally trained linear. "
    "Also beat a single hidden tanh control of similar parameter count on delayed blind, "
    "no loss vs it on immediate. 16 blind groups. No production claims."
)
SCOPE = (
    "Exactly ONE prespecified delay and ONE seed per study. No tuning, "
    "development sweep, selection on outcomes or cross-seed confirmation. "
    "Limit question, prediction and falsifier to this executable single screen. "
    "Broader ideas in past records are future work only."
)
TASKS = {
    "first": "first marker is 2",
    "last": "last marker is 2",
    "equal": "both markers match",
}


def schema(**fields):
    properties = {}
    for key, values in fields.items():
        if not values:
            properties[key] = {"type": "string"}
        else:
            kind = "string" if isinstance(values[0], str) else "number"
            properties[key] = {"type": kind, "enum": values}
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


def compile_spec(answer):
    parts = answer["architecture"].split(",")
    if not 1 <= len(parts) <= 4:
        raise ValueError("expected 1-4 layers")
    graph = []
    for n, layer in enumerate(parts):
        match = re.fullmatch(
            r"(4|8|12|16|24|32):(relu|tanh|gelu|silu)(:skip)?", layer.strip()
        )
        if not match or (not n and match[3]):
            raise ValueError("invalid readout layer")
        graph.append(
            {"width": int(match[1]), "activation": match[2], "skip": bool(match[3])}
        )
    if (
        answer["task"] not in TASKS
        or answer["ticks"] not in [1, 2, 4, 8, 12, 16]
        or answer["rate"] not in [0.003, 0.01, 0.03]
        or answer["updates"] not in [40, 80, 120]
    ):
        raise ValueError("outside CPU experiment bounds")
    return {
        "task": answer["task"],
        "graph": graph,
        "ticks": int(answer["ticks"]),
        "updates": int(answer["updates"]),
        "rate": answer["rate"],
    }


def propose(context, data):
    link = data.get("commission", {})
    follow = link.get("parent")
    topic = structured_turn(
        "mentor-topic",
        "You are Dawn's research mentor. Pick an open scientific question from prior evidence. "
        "Choose one task and evidence card. Follow up the most recent micro-study when available. "
        "Select its memory ID, address the limitation and avoid the same design. "
        "Respect the supplied single-screen scope, adapting any broader commission. "
        "Explain how the source affects the design. Do not assume results of other models transfer.",
        schema(
            question=None,
            motivation=None,
            task=list(context["tasks"]),
            card=list(data["cards"]),
            memory=[follow + "/1"] if follow else [n["id"] for n in context["history"]],
        ),
        context,
    )
    selection = topic["answer"]
    reference = data["cards"][selection["card"]]
    if cards(Path(data["dawn"]))[selection["card"]] != reference:
        raise ValueError("selected source has changed")
    note = next(n for n in data["memory"]["notes"] if n["id"] == selection["memory"])
    if follow and note["evidence"] != link["evidence"]:
        raise ValueError("commission refers to stale research memory")
    design = structured_turn(
        "mentor-design",
        "Design an experiment for this topic, using the card with its applicability boundary. "
        "Choose the tick delay, AdamW rate and training steps. State a falsifiable prediction, "
        "a competing explanation and failure condition. Design a NEW graph for the readout. "
        "architecture is an ASCII comma-separated list of 1 to 4 dense blocks WIDTH:ACTIVATION. "
        "Allowed widths 4,8,12,16,24,32; activations relu,tanh,gelu,silu. "
        "Append :skip to any non-first block to concatenate raw input. No spaces or other syntax. "
        "Output projection is automatic. Use equal updates; an extra control is a size-matched tanh MLP.",
        schema(
            architecture=None,
            prediction=None,
            alternative=None,
            falsifier=None,
            sourceUse=None,
            ticks=choices(data)[selection["task"]] if link else [1, 2, 4, 8, 12, 16],
            updates=[40, 80, 120],
            rate=[0.003, 0.01, 0.03],
        ),
        {
            "topic": selection,
            "reference": reference,
            "prior": note,
            "protocol": context["protocol"],
        },
    )
    answer = {**selection, **design["answer"]}
    compile_spec(answer)
    return {
        **design,
        "answer": answer,
        "topicThread": topic["thread"],
        "topicUsage": topic["usage"],
        "cardHash": reference["sha"],
        "memoryEvidence": note["evidence"],
    }


def result_view(result):
    scores = {arm: result[arm]["scores"] for arm in ("linear", "candidate")}
    gains = {
        part: scores["candidate"][part]["correct"] - scores["linear"][part]["correct"]
        for part in ("blind", "dev", "immediate")
    }
    passed = gains["blind"] >= 4 and min(gains["immediate"], gains["dev"]) >= 0
    if "matched" in result:
        scores["matched"] = result["matched"]["scores"]
        passed = (
            passed
            and scores["candidate"]["blind"]["correct"]
            > scores["matched"]["blind"]["correct"]
            and scores["candidate"]["immediate"]["correct"]
            >= scores["matched"]["immediate"]["correct"]
        )
    return {
        "development": {k: v["dev"]["correct"] for k, v in scores.items()},
        "gains": gains,
        "gate": "screen_pass" if passed else "negative",
    }


def verify_result(home, rid, proposal, value):
    path = home / "studies" / rid
    result = json.loads((path / "result.json").read_bytes())
    binding = {
        "plan": sha256_hex(proposal),
        "report": sha(path / "result.json"),
        "checkpoint": sha(path / "candidate.json"),
        "source": value["source"],
        "run": rid,
    }
    if (
        json.loads((path / "binding.json").read_bytes()) != binding
        or value["evidence"] != sha256_hex(binding)
        or binding["checkpoint"] != result["checkpoint"]
        or result["spec"] != compile_spec(proposal)
        or not result["reloadExact"]
        or not result["bodyUnchanged"]
        or any(value[k] != v for k, v in result_view(result).items())
        or result["candidate"]["initial"] == result["candidate"]["final"]
    ):
        raise ValueError("stale micro-Dawn artifact or proposal")
    return result


def execute(home, rid, proposal, data):
    dawn = Path(data["dawn"])
    if sources_digest(dawn) != data["source"]:
        raise ValueError("Dawn code changed since preregistration")
    parent = home / "studies"
    parent.mkdir(exist_ok=True)
    path = parent / rid
    spec = compile_spec(proposal)
    binding = {"plan": sha256_hex(proposal), "source": data["source"], "run": rid}
    if not path.exists():
        tmp = Path(tempfile.mkdtemp(prefix=rid + "-", dir=parent))
        cmd = [
            str(dawn / ".venv-dawn/Scripts/python.exe"),
            "-E",
            "-X",
            "utf8",
            "-m",
            "dawn_core.micro_research",
            str(tmp),
        ]
        env = dict(
            os.environ,
            CUDA_VISIBLE_DEVICES="",
            OMP_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
        )
        proc = OwnedProcess.spawn(
            cmd,
            cwd=dawn,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            request = {
                "spec": spec,
                "seed": int(sha256_hex(rid)[:7], 16),
                "excluded": data["memory"]["excluded"],
            }
            _, err = proc.process.communicate(json.dumps(request).encode(), timeout=160)
            if proc.process.returncode:
                (tmp / "failure.log").write_bytes(err[-1800:])
                raise RuntimeError("micro executor failed")
        finally:
            proc.close()
        if sources_digest(dawn) != data["source"]:
            raise ValueError("Dawn changed during experiment")
        binding.update(
            report=sha(tmp / "result.json"), checkpoint=sha(tmp / "candidate.json")
        )
        (tmp / "binding.json").write_text(json.dumps(binding, indent=2), "utf8")
        tmp.rename(path)
    stored = json.loads((path / "binding.json").read_bytes())
    if any(stored[k] != v for k, v in binding.items()):
        raise ValueError("stale study folder")
    result = json.loads((path / "result.json").read_bytes())
    value = dict(
        result_view(result), evidence=sha256_hex(stored), source=data["source"]
    )
    verify_result(home, rid, proposal, value)
    return value


def on_message(home, rid, role, payload, data):
    if role == "mentor":
        return propose(payload, data)
    if role == "executor":
        return execute(home, rid, payload["proposal"], data)
    if role == "reviewer":
        prompt = (
            "Independently assess the measured hypothesis, integrity, controls and limitations. "
            "Accept a valid negative as a finding. Veto invalid evidence. Never infer language "
            "ability or full-model gains. Give a useful follow-up without blind counts."
        )
        options = ["accept", "veto"]
    else:
        prompt = (
            "Close this study. Respect vetoes and the fixed screen. Propose one next independent "
            "question that addresses the strongest limitation. No production promotion."
        )
        options = ["archive"]
        if (
            payload["review"]["decision"] == "accept"
            and payload["gate"] == "screen_pass"
        ):
            options.append("replicate")
    extra = {}
    if role == "director" and "outlook" in payload:
        prompt += (
            " Separately decide whether to commission a new micro study. If there is an "
            "informative untested alternative, select an eligible next_task and give a specific "
            "next_question for that task. Accepted negatives are useful. Avoid ceiling effects. "
            "Stop if blocked, redundant or out of budget. Do not quote blind results. " + SCOPE
        )
        extra["next_task"] = ["stop", *payload["outlook"]["eligible"]]
    response = structured_turn(
        role,
        prompt,
        schema(decision=options, reason=None, next_question=None, **extra),
        payload,
        options,
    )
    response["evidence"] = payload["evidence"]
    return response


def assignment(home, rid, role, state, data):
    if role == "mentor":
        memory = data["memory"]
        link = data.get("commission", {})
        tasks = list(choices(data)) if link else list(TASKS)
        if link.get("parent"):
            tasks = [link["task"]]
        history = memory["notes"][-3:] if link else memory["notes"][-5:]
        return {
            **({"commission": link} if link else {}),
            "protocol": RULE + " " + SCOPE
            + " Real CTM with tiny random 24-layer CPU operator fixture; "
            "learn only decision graph over six normalized synchrony values, frozen stream. "
            "6 tokens with markers 1 or 2 at positions 1 and 4, rest nuisance. "
            "96 train /32 dev /64 blind grouped. Delayed score after silent ticks, immediate guard.",
            "tasks": {t: TASKS[t] for t in tasks},
            "catalog": {k: v["title"] for k, v in data["cards"].items()},
            "history": [
                {k: n[k] for k in ("id", "topic", "ruling", "development", "next")}
                for n in history
            ],
            "avoid": memory["negativeIds"][-5:],
        }
    proposal = state["1.mentor"]["answer"]
    if role == "executor":
        return {"proposal": proposal}
    obs = state["1.executor"]
    result = verify_result(home, rid, proposal, obs)
    base = {
        "evidence": obs["evidence"],
        "gate": obs["gate"],
        "rule": RULE,
        "question": proposal["question"],
        "development": obs["development"],
    }
    if role == "director":
        review = state["1.reviewer"]["answer"]
        if "commission" in data:
            base.update(outlook=outlook(data, proposal, review), currentTask=proposal["task"])
        return dict(base, review=review)
    return dict(
        base,
        design=proposal,
        linear=result["linear"],
        candidate=result["candidate"],
        matched=result.get("matched"),
        reload=result["reloadExact"],
        frozen=result["bodyUnchanged"],
        scope="micro CTM decision branch, frozen random tiny native-shaped Ling, synthetic tokens. " + SCOPE,
    )


def study(home, dawn, rid, *, commission=None):
    if commission is None:
        if rid.lower().startswith("micro-auto-"):
            raise ValueError("resume this study through its agenda")
        with cross_process_file_lock(home / "state" / "micro-admission", timeout=2):
            return _study(home, dawn, rid, None)
    return _study(home, dawn, rid, commission)


def _study(home, dawn, rid, commission):
    if not re.fullmatch(r"micro-[a-zA-Z0-9_-]{1,32}", rid):
        raise ValueError("invalid micro study id")
    root = home / "state"
    with cross_process_file_lock(root / rid, timeout=2):
        ledger = MentorLedger(root, rid)
        try:
            state = {e["key"]: e["data"] for e in ledger.events()}

            def save(key, kind, value):
                ledger.append(key, kind, value, expected=len(state))
                state[key] = value

            if "scope" not in state:
                data = snapshot(home, dawn)
                if commission:
                    data["commission"] = commission
                    available = choices(data)
                    if not available or ("task" in commission and commission["task"] not in available):
                        raise ValueError("research space exhausted")
                    if len(data["memory"]["excluded"]) + 48 > 6**4:
                        raise ValueError("sample space exhausted")
                if not data["memory"]["notes"]:
                    raise ValueError("prior research evidence missing")
                save(
                    "scope",
                    "scope_frozen",
                    {
                        "mode": "micro",
                        "rounds": 1,
                        "data": sha256_hex(data),
                        "snapshot": data,
                    },
                )
            data = state["scope"]["snapshot"]
            if sha256_hex(data) != state["scope"]["data"] or Path(data["dawn"]) != dawn:
                raise ValueError("scope mismatch")
            if data.get("commission") != commission:
                raise ValueError("study belongs to another agenda")
            bus = MentorBus(root / "mailbox")
            for i, role in enumerate(_ROLES):
                key = "1." + role
                if key + ".ack" in state:
                    continue
                payload = assignment(home, rid, role, state, data)
                task = {
                    "message_id": rid + "-" + key,
                    "sender": _ROLES[i - 1],
                    "recipient": role,
                    "intent": "decision_request"
                    if role == "director"
                    else "task_assignment",
                    "payload": payload,
                }
                if key + ".request" not in state:
                    save(key + ".request", "assignment_pending", task)
                if state[key + ".request"] != task:
                    raise ValueError("assignment changed")
                if key not in state:
                    value = bus.dispatch(
                        task,
                        run_id=rid,
                        number=1,
                        data=data,
                        parent=None,
                        offline=False,
                    )
                    if (
                        not value["kernelEventId"]
                        or value["wake"]["inbox"] != value["kernelEventId"]
                    ):
                        raise ValueError("missing wake")
                    save(key, "work_completed", value)
                ack = bus.ack(message_id=task["message_id"], recipient=role)
                if (
                    ack["status"] != "consumed"
                    or ack["inboxMessageId"] != state[key]["kernelEventId"]
                ):
                    raise RuntimeError("pending acknowledgment")
                save(key + ".ack", "message_consumed", {"inbox": ack["inboxMessageId"]})

            mentor, obs, review, director = [state["1." + r] for r in _ROLES]
            verify_result(home, rid, mentor["answer"], obs)
            if (
                len(
                    {
                        mentor["topicThread"],
                        mentor["thread"],
                        review["thread"],
                        director["thread"],
                    }
                )
                != 4
                or not obs["evidence"] == review["evidence"] == director["evidence"]
            ):
                raise ValueError("review not independent or evidence mismatch")
            ruling = "veto" if review["answer"]["decision"] != "accept" else obs["gate"]
            action = director["answer"]["decision"]
            if ruling != "screen_pass" and action != "archive":
                raise ValueError("director overrode gate")
            decision = {"ruling": ruling, "action": action, "evidence": obs["evidence"]}
            if "1.decision" not in state:
                save("1.decision", "decision_committed", decision)
            if decision != state["1.decision"]:
                raise ValueError("stale decision")
            if "finished" not in state:
                save(
                    "finished",
                    "research_finished",
                    dict(run=rid, **decision, productionPromotion=False),
                )
        finally:
            ledger.close()
    return status(home, rid)


def status(home, rid):
    s = _read(home / "state", rid)
    if "1.executor" in s:
        verify_result(home, rid, s["1.mentor"]["answer"], s["1.executor"])
    return {
        "run": rid,
        "events": len(s),
        "acks": sum(k.endswith(".ack") for k in s),
        "last": list(s)[-1],
        "question": s.get("1.mentor", {}).get("answer", {}).get("question"),
        "result": s.get("finished"),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["run", "status", "library", "agenda", "agenda-status"])
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--dawn", type=Path, required=True)
    parser.add_argument("--run", default="micro-dawn-001")
    parser.add_argument("--agenda", default="dawn-001")
    parser.add_argument("--limit", type=int, default=2)
    args = parser.parse_args()
    home, dawn = args.home.resolve(), args.dawn.resolve()
    if args.action == "agenda":
        info = agenda(home, dawn, args.agenda, args.limit)
    elif args.action == "agenda-status":
        info = agenda_status(home, args.agenda)
    elif args.action == "library":
        data = snapshot(home, dawn)
        info = {
            "cards": len(data["cards"]),
            "source": data["source"],
            "memory": {k: v for k, v in data["memory"].items() if k != "excluded"},
            "excludedGroups": len(data["memory"]["excluded"]),
        }
    elif args.action == "run":
        info = study(home, dawn, args.run)
    else:
        info = status(home, args.run)
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
