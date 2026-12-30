"""Verify native adapters without downloading or redistributing solver sources."""

from types import SimpleNamespace

import pytest

from core.research.autonomy import native
from core.research.kaggle import santa_cpp as cpp
from core.research.kaggle import santa_portfolio as engines
from core.web.services.team_workflow.kaggle import santa_cpp_lab as lab
from tests.test_santa_authored import ISOLATED, synthetic

pytestmark = pytest.mark.serial


@ISOLATED
def test_last_use_under_pressure_respects_changed_producer():
    source = (
        cpp.HEADER
        + """
    int main(){
        Puzzle p{};p.limit=1000;
        slp::Rules r;
        for(int i=0;i<48;++i){
            p.start.push_back(100+i);p.targets.push_back(200+i);
            r[200+i]={'+',100,100+i};
            if(i)p.base.push_back({'+',0,i,i});
        }
        p.base.push_back({'+',0,0,0});
        // DFS needs register 49. The change must survive rescheduling.
        r[201]={'+',101,100};
        auto ops=slp::emit(p,r);
        if(ops.size()!=48 || ops[0].a!=1 || ops[0].b!=0)return 1;
        if(slp::decode(p,ops).size()!=48)return 2;
        r[201]={'+',100,100};
        if(!slp::emit(p,r).empty())return 3;
        cout<<"ok";
    }"""
    )
    binary, _ = native.compile_cpp(source, lambda: False)
    assert native.execute(binary, b"", lambda: False)[0] == b"ok"


def test_sparse_programs_and_value_sets():
    rows = {1: cpp.dataset(*synthetic())[1]}
    valid = b"V 1 2 2\n* 0 1 3\n+ 0 1 2\n"
    lines, hints = engines.normalize("rb_wrs", rows, valid)
    assert not hints
    assert (
        cpp.score_output(rows, lines[1], "A", lambda: False, {}, 0, pilot=True)[2][
            "ties"
        ]
        == 1
    )
    for raw in (valid + valid, valid.split(b"+")[0], b"R 2 2 1\n+ 0 1 2", b"U 1 2 1 2"):
        with pytest.raises(ValueError):
            engines.normalize("rb_wrs", rows, raw)
    for name, tag in [("hyperwalk", b"U"), ("mega_lns", b"V")]:
        assert engines.normalize(name, rows, tag + b" 1 2 1 2") == ({1: b"1 0"}, 1)
    with pytest.raises(ValueError, match="invalid register"):
        cpp.score_output(rows, b"1 1 + 0 1 48", "B", lambda: False, {}, 0, pilot=True)


def test_pinned_engine_requires_matching_reference_and_small_nonblind_focus():
    cfg = {
        "engine": "rb_wrs",
        "seedSha256": engines.SOURCES["rb_wrs"],
        "cpp": True,
        "focusRows": 8,
        "peer": {
            "dataset": engines.DATASET,
            "license": "Apache 2.0",
            "sha256": "3c1f766f7670946c00af8e9ea9484202c5f9940d179db9ce529839f2cdf7f033",
        },
    }
    assert engines.valid_policy(cfg)
    for change in (
        {"blind": {}},
        {"seedSha256": "0" * 64},
        {"focusRows": 9},
        {"engine": "mega_lns"},
        {"peer": {}},
    ):
        assert not engines.valid_policy({**cfg, **change})


def test_control_compiled_once_and_each_arm_scores_its_own_binary(
    tmp_path, monkeypatch
):
    puzzles, base = synthetic()
    rows = cpp.dataset(puzzles, base)
    original = b"// test\nint main(){}"
    sha = cpp.digest(original)
    (tmp_path / f"native-{sha}.cpp").write_bytes(original)
    run = SimpleNamespace(
        home=tmp_path,
        folder=tmp_path,
        check=lambda: None,
        stopped=lambda: False,
        view=SimpleNamespace(round=1, calls=1, callLimit=20),
        record={
            "artifacts": {},
            "history": [],
            "director": {"seedSha256": sha, "engine": "rb_wrs", "focusRows": 4},
        },
    )

    def store(run, key, raw):
        (tmp_path / key).write_bytes(raw)
        run.record["artifacts"][key] = cpp.digest(raw)

    def survey(*args):
        return {"engine": "rb_wrs", "pilotId": 1, "examples": [{"id": "1", "tie": []}]}

    def ask(run, contexts):
        return {"lead": {"source": f"@@ 2:2\n// updated {run.view.round}"}}

    builds = []

    def compile_cpp(src, stopped):
        builds.append(src)
        return src.encode(), {}

    def execute(binary, data, stopped, **kwargs):
        assert kwargs["slots"] == 4
        ids = [line.split()[1] for line in data.splitlines()]
        raw = b"".join(b"V " + i + b" 2 2\n* 0 1 3\n+ 0 1 2\n" for i in ids)
        return (b"" if binary == original else raw), {"cpuNs": 1, "peakBytes": 10}

    monkeypatch.setattr(lab, "_survey", survey)
    monkeypatch.setattr(native, "compile_cpp", compile_cpp)
    monkeypatch.setattr(native, "execute", execute)
    for n in (1, 2):
        run.view.calls = run.view.round = n
        design, binary = lab.design(run, {}, rows, base, ask, store)
        assert design["controlSha256"] == sha
        assert binary["A"] == original != binary["B"]
        results, _, stats = lab.evaluate(
            run, puzzles, base, binary, None, {"A": {}, "B": {}}, "both", store
        )
        assert len(cpp.programs(results["A"])) == 1000
        assert stats["A"]["ties"] == 0 and stats["B"]["ties"] == 4
        run.record["history"].append({"design": design, "native": stats})
    assert len(builds) == 3
