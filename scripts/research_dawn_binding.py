"""A bounded frozen diagnosis. Draft, independent review, and issue on distinct wakes."""

import re
from contextlib import ExitStack
from datetime import UTC, datetime

from core.research.workflow import dawn_diagnostic as audit
from core.research.workflow.dawn_continuation import canonical, digest, read, require
from core.web.services.research_ledger_service import Actor, ResearchLedgerService, Role
from scripts import research_dawn_frozen as worker

AUTHOR = Actor("dawn-binding-design", Role.RESEARCH_MENTOR)
EXECUTOR = Actor("dawn-binding-frozen", Role.EXECUTOR)
TITLE = "冻结首拍诊断 · 关键与无关交接"
METHOD = (
    "诊断题面绑定，不复跑加拍训练。冻结4B和C4，单张现有空闲卡，零更新，禁止租卡、晋级。"
    "以已复核的计数和测量摘要确定种子，排除上轮训练和盲测的换名等价结构。新生成24簇各2个换名版本，颜色均衡。"
    "每题原型及同一步仅改一人的两个等长干预，关键干预翻转真值，无关干预保持真值。"
    "示例补足初始状态。模型不见金标。原模型与首拍按相同最终答案前缀读取甲乙丙丁四项分数，另保存首拍状态摘要。"
    "预注册主判据为首拍相对原模型的净增答对数，在关键干预减无关干预后为正，关键干预自身净增也须为正，"
    "按24簇双侧精确符号翻转检验p<0.05。否则不支持差异化绑定收益。仅检验强制选择下的输入敏感性，"
    "不能推出自由生成改善或内部因果机制，结果必须重新审查。"
)


def eligible(route):
    return (
        route.get("action") == "diagnose"
        and route.get("review_verdict") == "accept"
        and route.get("branch") == "step-binding"
        and route.get("assessment", {}).get("classification") == "diagnose"
        and all(
            route.get(k)
            and route.get("review_" + k)
            and route[k] != route["review_" + k]
            for k in ("session", "agent")
        )
    )


def next_batch(name):
    match = re.fullmatch(r"r([0-9]+)([a-z]?)-([0-9]{8})", name)
    require(match is not None, "unknown batch")
    n, letter, day = match.groups()
    if letter == "z":
        return f"r{int(n) + 1}a-{day}"
    return f"r{n}{chr(ord(letter) + 1) if letter else 'a'}-{day}"


def package(cycle, batch, child, parent, evaluation, facts, cases, source):
    c = facts["counts"]["keep"]
    method = (
        METHOD
        + f"以交叉复算为准，旧摘要误读作废。加3拍可解析{c['parsed']}，初始错误{c['wrong']}，其中末行仍正确{c['wrongButCorrect']}。"
    )
    files = {
        "protocol.json": {
            "round": child,
            "previous": parent["evidence"],
            "training": False,
            "rental": False,
            "promote": False,
            "autoLaunch": False,
            "title": TITLE,
        },
        "plan.json": {
            "task": child,
            "parent": parent["evidence"],
            "method": method,
            "training": False,
        },
        "direction.json": {
            "binding": {"method": method},
            "review": facts["review"],
            "branch": evaluation["route"]["branch"],
        },
        "cross-check.json": facts,
        "questions.json": {"cases": cases},
        "run-source.json": source,
    }
    require(not batch.is_symlink() and batch.parent.is_dir(), "unsafe batch")
    batch.mkdir(mode=0o700, exist_ok=True)
    hashes = {}
    for name, obj in files.items():
        p = batch / name
        require(not p.is_symlink(), "indirect input")
        cycle.publish(p, obj)
        hashes[name] = digest(canonical(obj))
    manifest = {"round": child, "files": hashes}
    require(not (batch / "release.json").is_symlink(), "indirect release")
    cycle.publish(batch / "release.json", manifest)
    return digest(canonical(manifest))


def authorize(ledger, child, admission, spec, check, *, title, executor):
    """Only register the exact reviewed spec. No generic auto-approval."""
    rid = {"team_id": "dawn", "round_id": child}
    lead = Actor(admission["agent"], Role.RESEARCH_LEAD)
    require(lead.actor_id not in (AUTHOR.actor_id, executor.actor_id), "invalid role")
    current = ledger.get_round(**rid)
    require(
        current["title"] == title and current["status"] in ("draft", "ready"),
        "unexpected round",
    )
    items = ledger.list_experiments(**rid)
    if items:
        require(
            len(items) == 1
            and items[0]["proposedBy"] == AUTHOR.actor_id
            and items[0]["spec"] == spec,
            "foreign experiment",
        )
    if current["status"] == "draft":
        check()
        ledger.approve_round(
            **rid,
            actor=lead,
            idempotency_key="binding-ready-" + child,
            expected_revision=current["revision"],
        )
    check()
    eid = ledger.propose_experiment(
        **rid,
        actor=AUTHOR,
        idempotency_key="binding-spec-" + child,
        title=title,
        spec=spec,
    )["aggregateId"]
    ids = {"team_id": "dawn", "experiment_id": eid}
    item = ledger.get_experiment(**ids)
    if item["status"] == "proposed":
        check()
        ledger.approve_experiment(
            **ids,
            actor=lead,
            idempotency_key="binding-approve-" + child,
            expected_revision=item["revision"],
        )
    [exp] = ledger.list_experiments(**rid)
    require(
        exp["experimentId"] == eid
        and exp["spec"] == spec
        and exp["approvedBy"] == lead.actor_id
        and exp["status"] == "approved",
        "approval drift",
    )
    return exp


def step(
    cycle,
    folder,
    path,
    project,
    proposal,
    evaluation,
    ticket,
    control,
    state,
    check,
    pin,
    adapter_pin,
):
    revision = evaluation["revision"]
    require(
        ticket["kind"] == "completed_training"
        and ticket["revision"] + 1 == revision
        and evaluation["proposal"] == digest(canonical(proposal))
        and eligible(evaluation["route"]),
        "ineligible diagnosis",
    )

    def prepare():
        facts, excluded = audit.verify(folder, ticket, evaluation)
        return facts, audit.design(facts, excluded)

    return schedule(
        cycle,
        folder,
        path,
        project,
        proposal,
        evaluation,
        control,
        state,
        check,
        pin,
        adapter_pin,
        prepare=prepare,
    )


def schedule(
    cycle,
    folder,
    path,
    project,
    proposal,
    evaluation,
    control,
    state,
    check,
    pin,
    adapter_pin,
    *,
    prepare,
    priority=False,
):
    """One lease, one reviewed package, one irreversible dispatch."""
    title, method, executor, build, pack, recount = (
        TITLE,
        METHOD,
        EXECUTOR,
        worker.prepare,
        package,
        audit.summarize,
    )
    if priority:
        from scripts import research_dawn_decisive as study

        title, method, executor, build, pack, recount = (
            study.TITLE,
            study.METHOD,
            study.EXECUTOR,
            study.probe.prepare,
            study.package,
            study.audit.summarize,
        )
    root = folder.parent
    out = root / "dispatch/continuation"
    handoff = read(path)
    child = handoff["nextRoundId"]
    revision = evaluation["revision"]
    check()
    if child and (out / f"binding-issued-{child}.json").exists():
        return settled(
            cycle, out, child, path, control, state, check, recount, executor, priority
        )
    if state["active"] or state["revision"] != revision:
        return {"state": "superseded"}
    facts, cases = prepare()
    worker.installed(pin)
    ledger = ResearchLedgerService(path.parent / "ledger.sqlite3")

    def locked():
        stack = ExitStack()
        try:
            for p in [
                root / "dispatch/autonomy.lock",
                root / "dawn-p0/worker.lock",
                folder / "lease.lock",
            ]:
                stack.enter_context(cycle.exclusive(p))
            check()
            return stack
        except BaseException:
            stack.close()
            raise

    if not child:
        with locked():
            prior = ledger.get_round(team_id="dawn", round_id=proposal["parent"])
            other = [
                x
                for x in ledger.list_rounds(team_id="dawn", project_id=project)
                if x["status"] not in ("completed", "closed")
                and (x["status"] != "draft" or x["createdAt"] >= prior["createdAt"])
                and (x["title"] != title or x["createdBy"] != cycle.OWNER.actor_id)
            ]
            if other or (root / next_batch(folder.name)).exists():
                return {"state": "external_owner"}
            draft = dict(
                proposal,
                title=title,
                question=method,
                falsifier="预注册条件不满足即停。",
            )
            return cycle.bind(ledger, project, draft, handoff, path, check)
    require(re.fullmatch(r"rnd_[0-9a-f]{32}", child), "invalid binding child")
    batch = root / next_batch(folder.name)
    if batch.exists() and (
        not (batch / "protocol.json").is_file()
        or read(batch / "protocol.json")["round"] != child
    ):
        return {"state": "external_owner", "child": child}
    current = ledger.get_round(team_id="dawn", round_id=child)
    require(
        current["createdBy"] == cycle.OWNER.actor_id
        and current["title"] == title
        and current["projectId"] == project,
        "foreign child",
    )
    program, source = build(pin, child, cases)
    with locked():
        sha = pack(cycle, batch, child, proposal, evaluation, facts, cases, source)
    marker = out / f"preflight-{child}-{revision}-{sha}.json"
    fresh = not marker.exists()
    review = cycle.review_package(
        folder,
        batch,
        child,
        revision,
        adapter_pin,
        out,
        check,
        **({"sealed": True} if priority else {}),
    )
    if review["action"] not in (
        ("diagnose", "verify", "main") if priority else ("diagnose",)
    ):
        return {"state": "review_hold", "child": child}
    if fresh:
        return {"state": "release_reviewed", "child": child}
    if not worker.idle(pin):
        return {"state": "waiting_idle_gpu", "child": child}
    with locked():
        require(
            prepare() == (facts, cases),
            "evidence changed",
        )
        require(
            pack(cycle, batch, child, proposal, evaluation, facts, cases, source)
            == sha,
            "release changed",
        )
        admission = read(root / f"dispatch/control.db.reviews/{child}.{revision}.json")
        require(
            admission["action"] == review["action"]
            and admission["verdict"] == "accept"
            and admission["release"] == sha
            and admission["round"] == child
            and admission["revision"] == revision
            and admission["classification"] == review["action"]
            and admission["agent"] != admission["review_agent"]
            and admission["session"] != admission["review_session"],
            "missing independent release review",
        )
        spec = {
            "operation": "dawn-decisive-v1" if priority else "dawn-binding-frozen-v1",
            "parent": proposal["parent"],
            "release": sha,
            "source": source["program"],
            "review": admission["review"],
            "training": priority,
            "promote": False,
            "rental": False,
        }
        exp = authorize(
            ledger, child, admission, spec, check, title=title, executor=executor
        )
        record = {
            "child": child,
            "release": sha,
            "revision": revision,
            "experiment": exp["experimentId"],
            "specDigest": exp["specDigest"],
            "source": source["program"],
            "batch": batch.name,
        }
        check()
        require(control.claim(child, revision, release_digest=sha), "lost admission")
        state.update(active=child, revision=revision + 1)
        check()
        cycle.publish(out / f"binding-issued-{child}.json", record)
        rid = {"team_id": "dawn", "round_id": child}
        ids = {"team_id": "dawn", "experiment_id": exp["experimentId"]}
        require(ledger.get_experiment(**ids) == exp, "experiment changed")
        ledger.start_round(
            **rid,
            actor=executor,
            idempotency_key="binding-start-" + child,
            expected_revision=ledger.get_round(**rid)["revision"],
        )
        check()
        ledger.start_experiment(
            **ids,
            actor=executor,
            idempotency_key="binding-run-" + child,
            expected_revision=exp["revision"],
        )
        check()
    result = worker.execute(pin, child, program, source["program"])
    cycle.publish(batch / "result.json", result)
    summary = recount(cases, result)
    cycle.publish(
        out / f"binding-result-{child}.json",
        {"record": record, "summary": summary, "result": digest(canonical(result))},
    )
    return settled(
        cycle, out, child, path, control, state, check, recount, executor, priority
    )


def settled(
    cycle, out, child, path, control, state, check, recount, executor, priority
):
    """Ambiguous issue never sends again. Finish only after durable result + ledger receipt."""
    marker = read(out / f"binding-issued-{child}.json")
    receipt = out / f"binding-result-{child}.json"
    if not receipt.exists():
        return {"state": "reconcile", "child": child}
    completed = read(receipt)
    require(
        marker == completed["record"]
        and marker["child"] == child
        and re.fullmatch(r"r\d+[a-z]-\d{8}", marker["batch"]),
        "mismatched delivery",
    )
    batch = out.parent.parent / marker["batch"]
    require(not batch.is_symlink(), "unsafe result")
    result = read(batch / "result.json", completed["result"])
    manifest = read(batch / "release.json", marker["release"])
    require(
        manifest["round"] == child
        and result["round"] == child
        and result["source"] == marker["source"],
        "result not from issued worker",
    )
    questions = read(batch / "questions.json", manifest["files"]["questions.json"])[
        "cases"
    ]
    require(recount(questions, result) == completed["summary"], "summary drift")
    ledger = ResearchLedgerService(path.parent / "ledger.sqlite3")
    ids = {"team_id": "dawn", "experiment_id": marker["experiment"]}
    item = ledger.get_experiment(**ids)
    require(
        item["roundId"] == child
        and item["specDigest"] == marker["specDigest"]
        and item["executedBy"] == executor.actor_id,
        "wrong executor",
    )
    if item["status"] == "running":
        require(
            state["active"] == child and state["revision"] == marker["revision"] + 1,
            "orphan result",
        )
        check()
        ledger.submit_experiment_for_review(
            **ids,
            actor=executor,
            idempotency_key="binding-submit-" + child,
            expected_revision=item["revision"],
        )
    elif item["status"] != "awaiting_review":
        return {"state": "external_review", "child": child}
    if state["active"] == child:
        check()
        require(
            state["revision"] == marker["revision"] + 1 and control.finish(child),
            "cannot release",
        )
        state.update(active=None, revision=state["revision"] + 1)
    require(
        state["active"] is None and state["revision"] == marker["revision"] + 2,
        "handoff superseded",
    )
    with (
        cycle.exclusive(out.parent / "autonomy.lock"),
        cycle.exclusive(out.parent.parent / "dawn-p0/worker.lock"),
    ):
        check()
        handoff = read(path)
        require(
            handoff["nextRoundId"] == child
            and handoff["stage"] == "drafted"
            and item["spec"]["parent"] == handoff["roundId"],
            "ownership changed",
        )
        require(
            ledger.get_experiment(**ids)["status"] == "awaiting_review",
            "already reviewed",
        )
        publish_package(
            cycle, path.parent, batch, marker, manifest, completed, priority
        )
        check()
        cycle.publish(
            path,
            {
                "teamId": "dawn",
                "roundId": child,
                "stage": "review_ready",
                "nextRoundId": "",
                "knowledgeId": "",
                "completedLanes": 1,
                "totalLanes": 1,
                "updatedAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
            replace=True,
        )
    return {"state": "awaiting_review", "child": child, "result": completed["result"]}


def publish_package(cycle, team, batch, marker, manifest, completed, priority):
    """Expose only named evidence; private locations stay outside the public index."""
    child = marker["child"]
    eid = marker["experiment"]
    hashes = {
        **manifest["files"],
        "release.json": marker["release"],
        "result.json": completed["result"],
    }
    if priority:
        cycle.publish(batch / "measurement.json", completed["summary"])
        hashes["measurement.json"] = digest(canonical(completed["summary"]))
    kinds = {
        "questions.json": "data",
        "result.json": "metrics",
        "plan.json": "config",
        "protocol.json": "config",
    }
    locations = {}
    entries = []
    for name, sha in sorted(hashes.items()):
        require(re.fullmatch(r"[a-z-]+[.]json", name), "unsafe artifact")
        artifact = batch / name
        read(artifact, sha)
        entries.append(
            {
                "kind": kinds.get(name, "receipt"),
                "name": name,
                "sha256": sha,
                "bytes": artifact.stat().st_size,
                "storage": "local",
            }
        )
        locations[eid + "/" + name] = batch.name + "/" + name
    private = batch.parent / "dawn-p0/package-locations"
    public = team / "iteration-packages"
    for directory in (private, public):
        require(
            not directory.is_symlink()
            and not (directory / f"{child}.json").is_symlink(),
            "indirect package index",
        )
        directory.mkdir(mode=0o700, exist_ok=True)
    cycle.publish(
        private / f"{child}.json", {"seal": completed["result"], "locations": locations}
    )
    cycle.publish(
        public / f"{child}.json",
        {
            "teamId": "dawn",
            "roundId": child,
            "experiments": [
                {
                    "experimentId": eid,
                    "mode": "training" if priority else "evaluation",
                    "entries": entries,
                }
            ],
        },
    )
    cycle.publish(batch / "package-verified.json", hashes)
