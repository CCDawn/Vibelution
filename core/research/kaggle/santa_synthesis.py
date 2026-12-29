"""Compile model-authored trees to bounded joins on live calculator values."""

from core.research.autonomy.exploration import compile_tree


def compile_rules(rules):
    if not isinstance(rules, list) or not 1 <= len(rules) <= 4:
        raise ValueError("需要 1 至 4 条不同的规则")
    trees = tuple(
        compile_tree(r, leaves="x", operators="+-*/", size=3, commutative="+*")
        for r in rules
    )
    if len(set(trees)) != len(trees):
        raise ValueError("存在等价规则")
    return trees


def shape(tree):
    return "fork" if len(tree[1]) == len(tree[2]) == 3 else "chain"


def _inverse(op, n, a, left):
    # Solve a op b = n (left) or b op a = n. Zero denotes no integer solution.
    if op == "+":
        return n - a
    if op == "-":
        return a - n if left else n + a
    if op == "*":
        return n // a if n % a == 0 else 0
    if not left:
        return n * a
    return a // n if a % n == 0 else 0


def _pairs(op, values, limit):
    pairs = {}
    for a in values:
        for b in values:
            if op == "+":
                v = a + b
            elif op == "-":
                v = a - b
            elif op == "*":
                v = a * b
            else:
                if a % b:
                    continue
                v = a // b
            if 0 < v <= limit:
                pairs.setdefault(v, (op, a, b))
    return pairs


def _split(node):
    left = len(node[1]) == 1
    return node[0], left, node[2 if left else 1]


def _edge(op, a, b, left):
    return (op, a, b) if left else (op, b, a)


def search(n, known, limit, trees):
    """Join a tree from both ends. Only inputs outside the removed cut are live."""
    values = sorted(known)
    cache = {}

    def table(op):
        if op not in cache:
            cache[op] = _pairs(op, values, limit)
        return cache[op]

    for tree in trees:
        if shape(tree) == "fork":
            op, l, r = tree
            right = table(r[0])
            for a, edge in table(l[0]).items():
                b = _inverse(op, n, a, True)
                if a != n and b != n and b in right:
                    return {a: edge, b: right[b], n: (op, a, b)}
        else:
            op, left, child = _split(tree)
            mid, side, leaf = _split(child)
            pairs = table(leaf[0])
            for a in values:
                b = _inverse(op, n, a, left)
                if not 0 < b <= limit or b == n:
                    continue
                for c in values:
                    d = _inverse(mid, b, c, side)
                    if d != n and d != b and d in pairs:
                        return {
                            d: pairs[d],
                            b: _edge(mid, c, d, side),
                            n: _edge(op, a, b, left),
                        }
    return None
