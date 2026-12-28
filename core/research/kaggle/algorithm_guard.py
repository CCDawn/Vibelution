"""Static admission for I3 algorithms destined for the isolated CPU runner."""

from __future__ import annotations

import ast
import builtins
import warnings

_MAX_BYTES = 24 * 1024
_MAX_NODES = 4000
_MAX_DEPTH = 48

RULES = """solver 字段或代码块必须是纯 Python 源码，并定义 def solve(layout, seed)，返回改动布局的字典。
导入仅允许写在顶层。顶层其余代码只能定义普通函数或给单个名称赋字面量。可导入 math、random、itertools、
collections、heapq、bisect、statistics、functools 的常用算法成员。
可用循环、推导式、切片、局部辅助函数和常见容器方法。random 只允许 random.Random(seed)。
函数参数可用字面量默认值，省略类型注解、装饰器和可变参数。
只直接调用内置算法函数、命名辅助函数或白名单方法。禁止文件、网络、反射、动态调用和双下划线名称。
协议限制源码最多 10000 UTF-8 字节，保持结构简短。"""

_MODULE_MEMBERS = {
    "math": frozenset(
        [
            "acos",
            "asin",
            "atan",
            "atan2",
            "ceil",
            "copysign",
            "cos",
            "degrees",
            "dist",
            "exp",
            "expm1",
            "fabs",
            "floor",
            "fmod",
            "fsum",
            "gcd",
            "hypot",
            "isclose",
            "isfinite",
            "isinf",
            "isnan",
            "isqrt",
            "lcm",
            "log",
            "log1p",
            "log2",
            "log10",
            "prod",
            "radians",
            "remainder",
            "sin",
            "sqrt",
            "tan",
            "trunc",
        ]
    ),
    "random": frozenset({"Random"}),
    "itertools": frozenset(
        [
            "accumulate",
            "batched",
            "chain",
            "combinations",
            "combinations_with_replacement",
            "compress",
            "count",
            "cycle",
            "dropwhile",
            "filterfalse",
            "groupby",
            "islice",
            "pairwise",
            "permutations",
            "product",
            "repeat",
            "starmap",
            "takewhile",
            "zip_longest",
        ]
    ),
    "collections": frozenset(["Counter", "defaultdict", "deque"]),
    "heapq": frozenset(
        [
            "heapify",
            "heappop",
            "heappush",
            "heappushpop",
            "heapreplace",
            "merge",
            "nlargest",
            "nsmallest",
        ]
    ),
    "bisect": frozenset(
        [
            "bisect",
            "bisect_left",
            "bisect_right",
            "insort",
            "insort_left",
            "insort_right",
        ]
    ),
    "statistics": frozenset(
        [
            "fmean",
            "mean",
            "median",
            "median_high",
            "median_low",
            "pstdev",
            "pvariance",
            "quantiles",
            "stdev",
            "variance",
        ]
    ),
    "functools": frozenset({"reduce"}),
}
_MODULE_CONSTANTS = {"math": frozenset({"e", "inf", "nan", "pi", "tau"})}
_BUILTIN_CALLS = frozenset(
    [
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "divmod",
        "enumerate",
        "filter",
        "float",
        "frozenset",
        "int",
        "iter",
        "len",
        "list",
        "map",
        "max",
        "min",
        "next",
        "pow",
        "range",
        "reversed",
        "round",
        "set",
        "sorted",
        "str",
        "sum",
        "tuple",
        "zip",
    ]
)
_METHODS = frozenset(
    [
        "add",
        "append",
        "appendleft",
        "choice",
        "choices",
        "clear",
        "copy",
        "count",
        "difference",
        "discard",
        "extend",
        "extendleft",
        "gauss",
        "get",
        "index",
        "insert",
        "intersection",
        "isdisjoint",
        "issubset",
        "issuperset",
        "items",
        "keys",
        "most_common",
        "pop",
        "popleft",
        "popitem",
        "randint",
        "random",
        "randrange",
        "remove",
        "reverse",
        "rotate",
        "sample",
        "setdefault",
        "shuffle",
        "sort",
        "subtract",
        "symmetric_difference",
        "uniform",
        "union",
        "update",
        "values",
    ]
)
# The trusted driver is appended in the same module, so these bindings are reserved.
_RESERVED = frozenset(vars(builtins)) | {
    "csv",
    "json",
    "_run_solver",
    "_sys",
    "_proposal",
    "_lines",
    "_targets",
}
_NODES = frozenset(
    {
        ast.Module,
        ast.Import,
        ast.ImportFrom,
        ast.alias,
        ast.FunctionDef,
        ast.arguments,
        ast.arg,
        ast.Return,
        ast.Assign,
        ast.AugAssign,
        ast.Expr,
        ast.If,
        ast.For,
        ast.While,
        ast.Break,
        ast.Continue,
        ast.Pass,
        ast.Assert,
        ast.Delete,
        ast.Name,
        ast.Load,
        ast.Store,
        ast.Del,
        ast.Constant,
        ast.List,
        ast.Tuple,
        ast.Set,
        ast.Dict,
        ast.Subscript,
        ast.Slice,
        ast.Starred,
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
        ast.comprehension,
        ast.Call,
        ast.keyword,
        ast.Attribute,
        ast.Lambda,
        ast.IfExp,
        ast.Compare,
        ast.BinOp,
        ast.UnaryOp,
        ast.BoolOp,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.FloorDiv,
        ast.Mod,
        ast.Pow,
        ast.BitAnd,
        ast.BitOr,
        ast.BitXor,
        ast.LShift,
        ast.RShift,
        ast.UAdd,
        ast.USub,
        ast.Invert,
        ast.And,
        ast.Or,
        ast.Not,
        ast.Eq,
        ast.NotEq,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.In,
        ast.NotIn,
        ast.Is,
        ast.IsNot,
    }
)
_LITERAL_TYPES = {type(None), bool, int, float, str}


def _check_name(name: str, *, binding: bool = False) -> None:
    if "__" in name or (binding and name in _RESERVED):
        raise ValueError("名称受限，请避开保留名和双下划线名称")


def _literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return type(node.value) in _LITERAL_TYPES
    if isinstance(node, ast.UnaryOp):
        return (
            isinstance(node.op, (ast.UAdd, ast.USub))
            and isinstance(node.operand, ast.Constant)
            and type(node.operand.value) in {int, float}
        )
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_literal(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(key is not None and _literal(key) for key in node.keys) and all(
            _literal(value) for value in node.values
        )
    return False


def _bounded_nodes(tree: ast.Module) -> list[ast.AST]:
    nodes = []
    pending: list[tuple[ast.AST, int]] = [(tree, 0)]
    while pending:
        node, depth = pending.pop()
        if len(nodes) >= _MAX_NODES or depth > _MAX_DEPTH:
            raise ValueError("算法结构过于复杂，请缩短代码或减少嵌套")
        if type(node) not in _NODES:
            raise ValueError("使用了受限语法，请改用普通函数、赋值和循环")
        nodes.append(node)
        pending.extend((child, depth + 1) for child in ast.iter_child_nodes(node))
    return nodes


def _imports(tree: ast.Module) -> tuple[dict[str, str], set[str], set[str]]:
    modules: dict[str, str] = {}
    members: set[str] = set()
    constants: set[str] = set()
    for index, statement in enumerate(tree.body):
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            for entry in statement.names:
                binding = entry.asname or entry.name
                _check_name(binding, binding=True)
                if binding in modules or binding in members or binding in constants:
                    raise ValueError("导入名称重复")
                if isinstance(statement, ast.Import):
                    if entry.name not in _MODULE_MEMBERS:
                        raise ValueError("只可导入白名单标准库")
                    modules[binding] = entry.name
                else:
                    module = statement.module or ""
                    if statement.level:
                        raise ValueError("只可导入白名单标准库成员")
                    if entry.name in _MODULE_MEMBERS.get(module, ()):
                        members.add(binding)
                    elif entry.name in _MODULE_CONSTANTS.get(module, ()):
                        constants.add(binding)
                    else:
                        raise ValueError("只可导入白名单标准库成员")
        elif isinstance(statement, ast.Assign):
            if (
                len(statement.targets) != 1
                or not isinstance(statement.targets[0], ast.Name)
                or not _literal(statement.value)
            ):
                raise ValueError("顶层赋值只允许单个名称和字面量")
        elif not (
            isinstance(statement, ast.FunctionDef)
            or (
                index == 0
                and isinstance(statement, ast.Expr)
                and isinstance(statement.value, ast.Constant)
                and isinstance(statement.value.value, str)
            )
        ):
            raise ValueError("顶层只允许导入、函数定义和字面量赋值")
    return modules, members, constants


def _check_functions(tree: ast.Module, functions: list[ast.FunctionDef]) -> None:
    entries = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "solve"
    ]
    signature = "必须定义唯一的 def solve(layout, seed)"
    if len(entries) != 1:
        raise ValueError(signature)
    args = entries[0].args
    if (
        [arg.arg for arg in args.args] != ["layout", "seed"]
        or args.posonlyargs
        or args.kwonlyargs
        or args.vararg
        or args.kwarg
        or args.defaults
    ):
        raise ValueError(signature)
    for function in functions:
        _check_name(function.name, binding=True)
        if function.decorator_list or function.returns:
            raise ValueError("函数请省略装饰器和类型注解")


def _check_attribute(
    node: ast.Attribute, *, called: bool, modules: dict[str, str]
) -> None:
    _check_name(node.attr)
    if isinstance(node.value, ast.Name) and modules.get(node.value.id):
        module = modules[node.value.id]
        allowed = (
            _MODULE_MEMBERS[module] if called else _MODULE_CONSTANTS.get(module, ())
        )
    else:
        allowed = _METHODS if called else ()
    if not isinstance(node.ctx, ast.Load) or node.attr not in allowed:
        raise ValueError("只允许直接调用白名单方法或读取数学常量")


def validate(source: str) -> str:
    """Return canonical Python after static checks. Execution still requires cpu.py."""
    if not isinstance(source, str) or len(source) > _MAX_BYTES:
        raise ValueError("算法源码必须是最多 24 KiB 的文本")
    try:
        if len(source.encode("utf-8")) > _MAX_BYTES:
            raise ValueError("算法源码必须是最多 24 KiB 的文本")
    except UnicodeEncodeError:
        raise ValueError("算法源码必须是有效的 UTF-8 文本") from None

    try:
        # Parser warnings and exceptions can contain text from the model.
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            warnings.simplefilter("error", DeprecationWarning)
            tree = ast.parse(source, feature_version=(3, 12))
    except (SyntaxError, ValueError, SyntaxWarning, DeprecationWarning, RecursionError):
        raise ValueError("Python 源码语法无效或嵌套过深") from None

    nodes = _bounded_nodes(tree)
    modules, members, constants = _imports(tree)
    functions = [node for node in nodes if isinstance(node, ast.FunctionDef)]
    _check_functions(tree, functions)
    function_names = {node.name for node in functions}
    import_names = modules.keys() | members | constants
    if function_names & import_names:
        raise ValueError("函数名称不能覆盖导入名称")
    call_names = _BUILTIN_CALLS | members | function_names
    protected = call_names | import_names
    bindings = [
        node.arg if isinstance(node, ast.arg) else node.id
        for node in nodes
        if isinstance(node, ast.arg)
        or isinstance(node, ast.Name)
        and not isinstance(node.ctx, ast.Load)
    ]
    for binding in bindings:
        _check_name(binding, binding=True)
        if binding in protected:
            raise ValueError("变量不能覆盖函数或导入名称")

    names = protected | set(bindings)
    call_attributes = {
        node.func
        for node in nodes
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    module_receivers = {
        node.value
        for node in nodes
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
    }
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)) and node not in tree.body:
            raise ValueError("导入只能写在顶层")
        if isinstance(node, ast.arguments) and (
            node.vararg
            or node.kwarg
            or any(
                default is not None and not _literal(default)
                for default in (*node.defaults, *node.kw_defaults)
            )
        ):
            raise ValueError("请使用普通参数和字面量默认值")
        if isinstance(node, ast.arg) and node.annotation:
            raise ValueError("函数参数请省略类型注解")
        if isinstance(node, ast.Constant) and type(node.value) not in _LITERAL_TYPES:
            raise ValueError("只允许常用数字、布尔、文本和空值字面量")
        if isinstance(node, ast.Name) and (
            node.id not in names or node.id in modules and node not in module_receivers
        ):
            raise ValueError("使用了受限或未定义的名称")
        if isinstance(node, ast.Call) and not (
            isinstance(node.func, ast.Attribute)
            or isinstance(node.func, ast.Name)
            and node.func.id in call_names
        ):
            raise ValueError("只允许直接调用白名单函数、命名辅助函数或容器方法")
        if isinstance(node, ast.Attribute):
            _check_attribute(node, called=node in call_attributes, modules=modules)
        if isinstance(node, ast.keyword) and node.arg is not None:
            _check_name(node.arg)

    try:
        normalized = ast.unparse(tree) + "\n"
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            # Compilation checks scope/syntax without executing any model code.
            compile(normalized, "<kaggle-algorithm>", "exec", dont_inherit=True)
    except (SyntaxError, ValueError, SyntaxWarning, RecursionError):
        raise ValueError("Python 源码结构无效") from None
    if len(normalized.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("规范化后的算法源码超过 24 KiB")
    return normalized
