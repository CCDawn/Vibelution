"""The reuse policy has no solver, team registry, file system or model dependency."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from core.research.autonomy import novelty


def test_compare_mechanism_not_title_threshold_or_order():
    old = {
        "stage": "measured",
        "id": "abc",
        "subject": "文档候选集合",
        "transform": "倒排索引 聚合排序",
        "saved": 0,
    }
    idea = {
        **old,
        "nearest": "abc",
        "difference": "扩大到100篇文档",
        "transform": "聚合排序，倒排索引 100",
    }
    with pytest.raises(ValueError, match="重复"):
        novelty.check_idea(idea, [old])
    novelty.check_idea({**idea, "transform": "向量距离分层采样"}, [old])
    novelty.check_idea(idea, [{**old, "stage": "probe"}])
    with pytest.raises(ValueError, match="引用"):
        novelty.check_idea({**idea, "nearest": "not_real"}, [old])


def test_failure_window_retains_probe_without_crowding_out_measurements():
    failed = {"stage": "probe", "id": "a", "outcome": "failed test"}
    tested = [
        {"stage": "measured", "id": str(i), "outcome": "no proposals"} for i in range(5)
    ]
    assert novelty.lessons([failed, *tested, tested[3]], limit=3) == [
        failed,
        tested[4],
        tested[3],
    ]
    assert not novelty.lessons(tested, limit=0)


def test_parallel_cache_scope_and_failed_calls():
    cache = novelty.Evaluations()
    calls = []

    def score():
        calls.append(1)
        return 17

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda _: cache.once("dataset:v1", "features:a+b", score), range(12)
            )
        )
    assert len(calls) == 1 and results.count((17, True)) == 11
    assert cache.once("dataset:v2", "features:a+b", score) == (17, False)
    with pytest.raises(ZeroDivisionError):
        cache.once("dataset:v2", "bad", lambda: 1 / 0)
    assert cache.once("dataset:v2", "bad", score) == (17, False)
