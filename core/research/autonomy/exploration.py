"""Pure exploration policies. Each domain owns its vocabulary and evaluator."""


def stalled(observations):
    """Two consecutive measured misses; missing measurements are not losses."""
    return len(observations) >= 2 and all(row["gain"] <= 0 for row in observations[-2:])


def compile_tree(text, *, leaves, operators, size, commutative=()):
    """Parse a bounded postfix expression, normalizing commutative subtrees."""
    if not isinstance(text, str) or len(text) != 2 * size + 1:
        raise ValueError("invalid expression size")
    stack = []
    for token in text:
        if token in leaves:
            stack.append((token,))
        elif token in operators and len(stack) >= 2:
            right, left = stack.pop(), stack.pop()
            if token in commutative and right < left:
                left, right = right, left
            stack.append((token, left, right))
        else:
            raise ValueError("invalid operator or stack")
    if len(stack) != 1:
        raise ValueError("incomplete tree")
    return stack[0]


def infix(tree):
    """Show a validated program for review without requiring mental stack execution."""
    if len(tree) == 1:
        return tree[0]
    op, left, right = tree
    return f"({infix(left)}{op}{infix(right)})"


def novel_rules(rules, trees, used, accepts):
    """Keep original proposals for review, filtering by canonical structure."""
    return [
        rule
        for rule, tree in zip(rules, trees, strict=True)
        if tree not in used and accepts(tree)
    ]


def independent(development, holdout):
    """Use content keys, not display row numbers, for split isolation."""
    known = set(development)
    unseen = set(holdout)
    if not known or not unseen or len(unseen) != len(holdout) or known & unseen:
        raise ValueError("empty, overlapping or duplicate validation samples")


def paired_savings(before, after):
    """For aligned exact costs where lower is better. Never hide regressions."""
    gains = [a - b for a, b in zip(before, after, strict=True)]
    if not gains:
        raise ValueError("no validation results")
    return {
        "rows": len(gains),
        "before": sum(before),
        "after": sum(after),
        "saved": sum(gains),
        "improved": sum(x > 0 for x in gains),
        "worse": sum(x < 0 for x in gains),
    }
