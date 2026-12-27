"""Frozen employee attrition protocol. Predictors access fit labels only."""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .competition import ATTRITION, Snapshot, parse_link

REFERENCE_V3 = "46f96a32f09160995ab8e48e990f0d4716b9a00591d8092d1eff42fa2cf7b293"
CATEGORIES = frozenset(
    [
        "gender",
        "marital_status",
        "education_level",
        "department",
        "job_role",
        "work_mode",
        "uses_ai_tools_at_work",
    ]
)
NUMBERS = frozenset(
    [
        "age",
        "job_level",
        "monthly_income",
        "stock_option_level",
        "salary_hike_pct",
        "years_at_company",
        "total_working_years",
        "years_since_promotion",
        "num_prior_companies",
        "commute_minutes",
        "overtime_hours_per_week",
        "business_travel_days_per_year",
        "training_hours",
        "manager_support_score",
        "burnout_score",
        "engagement_score",
        "work_life_balance_score",
        "performance_rating",
        "last_review_score",
        "perceived_ai_job_risk",
    ]
)
ROUTES = {
    "linear": ("linear", 0.002),
    "ridge": ("linear", 0.03),
    "weak": ("linear", 0.0001),
    "curves": ("curves", 0.01),
    "smooth": ("curves", 0.06),
    "tails": ("curves", 0.001),
    "bins": ("bins", 0.01),
    "coarse": ("bins", 0.04),
    "fine": ("bins", 0.001),
}


@dataclass(frozen=True)
class Frame:
    columns: tuple[str, ...]
    x: np.ndarray
    y: np.ndarray
    groups: np.ndarray
    digest: str


def load(path: Path, snapshot: Snapshot, source: str) -> Frame:
    if (
        snapshot.slug != ATTRITION
        or parse_link(snapshot.url) != ATTRITION
        or "id,attrition" not in snapshot.pages.get("evaluation", "")
        or "roc" not in snapshot.pages["evaluation"].lower()
        or not snapshot.pages.get("rules")
        or not snapshot.pages.get("data-description")
    ):
        raise ValueError("需要员工流失预测赛的规则、数据和 ROC AUC 依据")
    if path.stat().st_size > 200_000_000:
        raise ValueError("训练文件超限")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if source == "reference" and digest == REFERENCE_V3:
        key = "employee_id"
    elif (
        source == "official"
        and snapshot.userHasEntered is True
        and [f.size for f in snapshot.files if f.name == "train.csv"] == [len(raw)]
        and digest != REFERENCE_V3
    ):
        key = "id"
    else:
        raise ValueError("参赛状态或数据版本不符")
    reader = csv.reader(
        io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline=""), strict=True
    )
    names = next(reader, [])
    if (
        not {key, "attrition"}.issubset(names)
        or len(names) != len(set(names))
        or set(names) - NUMBERS - CATEGORIES - {key, "employee_id", "attrition"}
    ):
        raise ValueError("训练表字段或数据来源异常，需复核")
    columns = tuple(c for c in names if c in NUMBERS | CATEGORIES)
    if not NUMBERS.intersection(columns):
        raise ValueError("缺少数值特征")
    fields = [(names.index(c), {} if c in CATEGORIES else None) for c in columns]
    ix, iy = names.index(key), names.index("attrition")
    labels = {
        "0": 0,
        "1": 1,
        "no": 0,
        "yes": 1,
        "false": 0,
        "true": 1,
        "0.0": 0,
        "1.0": 1,
    }
    count = raw.count(b"\n") + 1
    if count > 1_000_001:
        raise ValueError("训练行数超限")
    x = np.empty((count, len(columns)), dtype=np.float32)
    y = np.empty(count, dtype=np.int8)
    ids = set()
    people = set()
    for i, row in enumerate(reader):
        if len(row) != len(names) or not row[ix] or row[ix] in ids:
            raise ValueError("行格式错误或重复 ID")
        ids.add(row[ix])
        if "employee_id" in names and key != "employee_id":
            person = row[names.index("employee_id")]
            if not person or person in people:
                raise ValueError("重复员工需单独设置分组协议")
            people.add(person)
        target = row[iy].lower()
        if target not in labels:
            raise ValueError("标签必须为二分类")
        y[i] = labels[target]
        for j, (idx, vocab) in enumerate(fields):
            value = row[idx].strip()
            if vocab is None:
                x[i, j] = (
                    float(value)
                    if value.lower() not in {"", "nan", "na", "null"}
                    else np.nan
                )
            else:
                x[i, j] = vocab.setdefault(value, len(vocab))
                if len(vocab) > 128:
                    raise ValueError("类别过多，需检查是否为标识列")
    n = len(ids)
    if n < 40 or np.isinf(x[:n]).any() or np.bincount(y[:n], minlength=2).min() < 10:
        raise ValueError("样本不足或存在无穷值")
    del ids, people
    x = x[:n]
    x[x == 0] = 0
    # Equal feature vectors cannot cross folds, even when their labels differ.
    _, groups = np.unique(
        x.view(np.dtype((np.void, x.strides[0]))).ravel(), return_inverse=True
    )
    return Frame(columns, x, y[:n], groups, digest)


def partition(frame: Frame, seed: int) -> np.ndarray:
    """0 is sealed for confirmation. 1..3 are the three development folds."""
    rng = np.random.default_rng(seed)
    sizes = np.bincount(frame.groups)
    majority = 2 * np.bincount(frame.groups, weights=frame.y) >= sizes
    split = np.zeros(len(sizes), dtype=np.int8)
    for label in (False, True):
        order = rng.permutation(np.flatnonzero(majority == label))
        weights = sizes[order]
        center = (np.cumsum(weights) - weights * 0.5) / max(1, weights.sum())
        split[order] = np.searchsorted([0.2, 0.2 + 0.8 / 3, 0.2 + 1.6 / 3], center)
    result = split[frame.groups]
    if any(len(np.unique(frame.y[result == fold])) != 2 for fold in range(4)):
        raise ValueError("分组后有单一标签，须冻结新评测版本")
    return result


def auc(y, p):
    """Tie-averaged rank AUC and an independent pair-count check."""
    if (
        p.shape != y.shape
        or p.ndim != 1
        or not np.isfinite(p).all()
        or (p < 0).any()
        or (p > 1).any()
        or not np.isin(y, [0, 1]).all()
    ):
        raise ValueError("无效的标签或概率")
    positive = p[y == 1]
    negative = np.sort(p[y == 0])
    a, b = len(positive), len(negative)
    if not a * b:
        raise ValueError("ROC AUC 需要两类")
    _, inverse, counts = np.unique(p, return_inverse=True, return_counts=True)
    ranks = np.cumsum(counts) - (counts - 1) * 0.5
    score = float((ranks[inverse[y == 1]].sum() - a * (a + 1) / 2) / (a * b))
    pairs = sum(
        np.searchsorted(negative, positive, side=side).sum()
        for side in ("left", "right")
    )
    if abs(score - pairs / (2 * a * b)) > 1e-12:
        raise ArithmeticError("两种 ROC AUC 复算不一致")
    return score


def _matrix(frame, train, valid, route):
    index = np.concatenate([train, valid])
    n = len(train)
    family, _ = ROUTES.get(route, ("base", 0))
    columns = []
    for j, name in enumerate(frame.columns):
        v = frame.x[index, j]
        if name in CATEGORIES:
            if family != "base":
                for level in np.unique(v[:n]):
                    columns.append(v == level)
            continue
        if np.isnan(v).any():
            observed = v[:n][~np.isnan(v[:n])]
            if not observed.size:
                continue
            if len(observed) < n:
                columns.append(np.isnan(v))
            v = np.where(np.isnan(v), np.median(observed), v)
        z = np.clip((v - v[:n].mean()) / max(1e-6, float(v[:n].std())), -5, 5)
        columns.append(z)
        if family == "curves":
            columns.append(np.minimum(z * z, 6))
        if family == "bins":
            for cut in np.unique(np.quantile(z[:n], [0.2, 0.4, 0.6, 0.8])):
                columns.append(z > cut)
    matrix = np.ascontiguousarray(np.column_stack(columns), dtype=np.float32)
    matrix -= matrix[:n].mean(axis=0)
    matrix /= np.maximum(0.25, matrix[:n].std(axis=0))
    return matrix[:n], matrix[n:]


def _fit(frame, train, valid, route):
    """L2 logistic regression with a training-only step size and intercept."""
    x, v = _matrix(frame, train, valid, route)
    y = frame.y[train].astype(np.float32)
    bias = float(np.log(y.mean() / (1 - y.mean())))
    penalty = ROUTES.get(route, ("base", 0.002))[1]
    w = np.zeros(x.shape[1], dtype=np.float32)
    lipschitz = float(np.linalg.eigvalsh(x.T @ x / len(y))[-1]) * 0.25 + penalty
    step = 0.95 / max(0.25, lipschitz)
    for _ in range(48):
        error = 1 / (1 + np.exp(-np.clip(x @ w + bias, -25, 25))) - y
        w -= step * ((error @ x) / len(y) + penalty * w)
        bias -= float(step * error.mean())
    return 1 / (1 + np.exp(-np.clip(v @ w + bias, -25, 25)))


def predict(frame, split, route, *, confirm):
    if route != "base" and route not in ROUTES:
        raise ValueError("未经审核的路线")
    result = np.full(len(frame.y), np.nan, dtype=np.float32)
    for fold in (0,) if confirm else (1, 2, 3):
        train = np.flatnonzero((split != 0) & (split != fold))
        valid = np.flatnonzero(split == fold)
        result[valid] = _fit(frame, train, valid, route)
    return result[(split == 0) if confirm else (split != 0)]
