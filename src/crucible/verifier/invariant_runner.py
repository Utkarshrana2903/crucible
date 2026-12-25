from __future__ import annotations

import ast
import operator
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from crucible.core.graph_schema import (
    CandidateInvariant,
    DiscoveryLayer,
    InvariantScope,
    SourceProvenance,
)
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.verifier.schemas import (
    CheckSeverity,
    FindingCategory,
    VerificationFinding,
)


class UnsafeExpressionError(ValueError):
    """Raised when an invariant expression contains disallowed AST nodes or unsafe calls."""


SAFE_BUILTINS: dict[str, Any] = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "float": float,
    "int": int,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
}

SAFE_METHODS: frozenset[str] = frozenset(
    {
        "get",
        "keys",
        "values",
        "items",
        "startswith",
        "endswith",
        "lower",
        "upper",
        "strip",
        "count",
    }
)

BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.Not: operator.not_,
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

CMP_OPS: dict[type[ast.cmpop], Any] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}

MAX_COMP_ITEMS = 10_000
MAX_POW_EXPONENT = 100


class _AttrDict:
    """Safe read-only dot-access wrapper over JSON mappings (JSON keys beat dict methods like `.items`)."""

    __slots__ = ("_data",)

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = {str(k): _wrap_value(v) for k, v in data.items()}

    def __getitem__(self, key: Any) -> Any:
        return self._data[key]

    def __contains__(self, key: Any) -> bool:
        return key in self._data

    def __len__(self) -> int:
        return len(self._data)

    def __iter__(self):
        return iter(self._data)

    def __bool__(self) -> bool:
        return bool(self._data)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _AttrDict):
            return self._data == other._data
        if isinstance(other, dict):
            return self.to_dict() == other
        return False

    def __repr__(self) -> str:
        return repr(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def keys(self):
        return self._data.keys()

    def values(self):
        return self._data.values()

    def items(self):
        return self._data.items()

    def to_dict(self) -> dict[str, Any]:
        return {k: _unwrap_value(v) for k, v in self._data.items()}


def _wrap_value(value: Any) -> Any:
    if isinstance(value, _AttrDict):
        return value
    if isinstance(value, dict):
        return _AttrDict(value)
    if isinstance(value, list):
        return [_wrap_value(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_wrap_value(v) for v in value)
    return value


def _unwrap_value(value: Any) -> Any:
    if isinstance(value, _AttrDict):
        return value.to_dict()
    if isinstance(value, list):
        return [_unwrap_value(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_unwrap_value(v) for v in value)
    return value


def _validate_ast(tree: ast.AST) -> None:
    """Reject unsafe syntax, dunder names/attributes, and disallowed calls before evaluation."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise UnsafeExpressionError(f"Disallowed attribute access: '{node.attr}'")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise UnsafeExpressionError(f"Disallowed identifier: '{node.id}'")
        if isinstance(node, (ast.Lambda, ast.NamedExpr, ast.Await, ast.Yield, ast.YieldFrom)):
            raise UnsafeExpressionError(f"Disallowed expression construct: {type(node).__name__}")
        if isinstance(node, ast.Call):
            if node.keywords:
                raise UnsafeExpressionError("Keyword arguments are not allowed in invariant calls.")
            if isinstance(node.func, ast.Name):
                if node.func.id not in SAFE_BUILTINS:
                    raise UnsafeExpressionError(f"Disallowed function call: '{node.func.id}'")
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr not in SAFE_METHODS:
                    raise UnsafeExpressionError(f"Disallowed method call: '{node.func.attr}'")
            else:
                raise UnsafeExpressionError("Disallowed dynamic call expression.")


def _references_name(expression: str, target_name: str) -> bool:
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.Name) and node.id == target_name
        for node in ast.walk(tree)
    )


def _bind_target(target: ast.AST, value: Any, env: dict[str, Any]) -> None:
    if isinstance(target, ast.Name):
        if target.id.startswith("_"):
            raise UnsafeExpressionError(f"Disallowed loop variable: '{target.id}'")
        env[target.id] = value
        return
    if isinstance(target, (ast.Tuple, ast.List)):
        items = list(value)
        if len(items) != len(target.elts):
            raise ValueError("Unpacking mismatch in comprehension target.")
        for elt, item in zip(target.elts, items):
            _bind_target(elt, item, env)
        return
    raise UnsafeExpressionError(f"Unsupported comprehension target: {type(target).__name__}")


def _eval_comprehensions(
    generators: list[ast.comprehension],
    elt_fn,
    env: dict[str, Any],
) -> list[Any]:
    results: list[Any] = []

    def _recurse(idx: int, local_env: dict[str, Any]) -> None:
        if idx >= len(generators):
            results.append(elt_fn(local_env))
            return

        gen = generators[idx]
        if gen.is_async:
            raise UnsafeExpressionError("Async comprehensions are not allowed.")
        iterable = _eval_node(gen.iter, local_env)
        count = 0
        for item in iterable:
            count += 1
            if count > MAX_COMP_ITEMS:
                raise UnsafeExpressionError("Comprehension exceeded maximum iteration limit.")
            child_env = dict(local_env)
            _bind_target(gen.target, item, child_env)
            if all(bool(_eval_node(cond, child_env)) for cond in gen.ifs):
                _recurse(idx + 1, child_env)

    _recurse(0, env)
    return results


def _eval_node(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, env)

    if isinstance(node, ast.Constant):
        return node.value

    if isinstance(node, ast.Name):
        if node.id.startswith("_"):
            raise UnsafeExpressionError(f"Disallowed identifier: '{node.id}'")
        if node.id in env:
            return env[node.id]
        if node.id in SAFE_BUILTINS:
            return SAFE_BUILTINS[node.id]
        raise NameError(f"Unknown variable '{node.id}' in invariant expression.")

    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result: Any = True
            for val_node in node.values:
                result = _eval_node(val_node, env)
                if not result:
                    return result
            return result
        if isinstance(node.op, ast.Or):
            result = False
            for val_node in node.values:
                result = _eval_node(val_node, env)
                if result:
                    return result
            return result
        raise UnsafeExpressionError(f"Unsupported boolean op: {type(node.op).__name__}")

    if isinstance(node, ast.UnaryOp):
        op_fn = UNARY_OPS.get(type(node.op))
        if op_fn is None:
            raise UnsafeExpressionError(f"Unsupported unary op: {type(node.op).__name__}")
        return op_fn(_eval_node(node.operand, env))

    if isinstance(node, ast.BinOp):
        op_fn = BIN_OPS.get(type(node.op))
        if op_fn is None:
            raise UnsafeExpressionError(f"Unsupported binary op: {type(node.op).__name__}")
        left = _eval_node(node.left, env)
        right = _eval_node(node.right, env)
        if isinstance(node.op, ast.Pow) and isinstance(right, (int, float)) and abs(right) > MAX_POW_EXPONENT:
            raise UnsafeExpressionError("Exponent exceeds safe limit.")
        return op_fn(left, right)

    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, env)
        for op, comparator in zip(node.ops, node.comparators):
            op_fn = CMP_OPS.get(type(op))
            if op_fn is None:
                raise UnsafeExpressionError(f"Unsupported comparison op: {type(op).__name__}")
            right = _eval_node(comparator, env)
            if not op_fn(left, right):
                return False
            left = right
        return True

    if isinstance(node, ast.IfExp):
        cond = _eval_node(node.test, env)
        return _eval_node(node.body, env) if cond else _eval_node(node.orelse, env)

    if isinstance(node, ast.List):
        return [_eval_node(e, env) for e in node.elts]

    if isinstance(node, ast.Tuple):
        return tuple(_eval_node(e, env) for e in node.elts)

    if isinstance(node, ast.Set):
        return {_eval_node(e, env) for e in node.elts}

    if isinstance(node, ast.Dict):
        return {
            _eval_node(k, env): _eval_node(v, env)
            for k, v in zip(node.keys, node.values)
            if k is not None
        }

    if isinstance(node, ast.Subscript):
        target = _eval_node(node.value, env)
        if isinstance(node.slice, ast.Slice):
            lower = _eval_node(node.slice.lower, env) if node.slice.lower is not None else None
            upper = _eval_node(node.slice.upper, env) if node.slice.upper is not None else None
            step = _eval_node(node.slice.step, env) if node.slice.step is not None else None
            return target[slice(lower, upper, step)]
        key = _eval_node(node.slice, env)
        return target[key]

    if isinstance(node, ast.Attribute):
        attr = node.attr
        if attr.startswith("_"):
            raise UnsafeExpressionError(f"Disallowed attribute access: '{attr}'")
        obj = _eval_node(node.value, env)
        if isinstance(obj, _AttrDict):
            # Prefer JSON field name over container methods (e.g., body.items -> JSON "items")
            if attr in obj:
                return obj[attr]
            if attr in SAFE_METHODS and hasattr(obj, attr):
                return getattr(obj, attr)
            raise KeyError(f"Field '{attr}' not present in JSON object.")
        if isinstance(obj, (dict, list, str, tuple, set)) and attr in SAFE_METHODS:
            return getattr(obj, attr)
        raise UnsafeExpressionError(
            f"Attribute '{attr}' is not allowed on {type(obj).__name__}."
        )

    if isinstance(node, ast.Call):
        if node.keywords:
            raise UnsafeExpressionError("Keyword arguments are not allowed in invariant calls.")
        func = _eval_node(node.func, env)
        is_safe_builtin = func in SAFE_BUILTINS.values()
        is_safe_method = (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in SAFE_METHODS
            and callable(func)
        )
        if not (is_safe_builtin or is_safe_method):
            raise UnsafeExpressionError("Disallowed function call in invariant expression.")
        args = [_eval_node(a, env) for a in node.args]
        return func(*args)

    if isinstance(node, (ast.ListComp, ast.GeneratorExp)):
        return _eval_comprehensions(
            node.generators,
            lambda local_env: _eval_node(node.elt, local_env),
            env,
        )

    if isinstance(node, ast.SetComp):
        return set(
            _eval_comprehensions(
                node.generators,
                lambda local_env: _eval_node(node.elt, local_env),
                env,
            )
        )

    raise UnsafeExpressionError(f"Unsupported AST node: {type(node).__name__}")


def safe_eval_expression(expression: str, context: dict[str, Any]) -> Any:
    """Safely evaluate a side-effect-free boolean/arithmetic invariant expression via Python AST."""
    expr = expression.strip()
    if not expr:
        raise UnsafeExpressionError("Invariant expression cannot be empty.")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise UnsafeExpressionError(f"Invalid invariant syntax: {exc.msg}") from exc

    _validate_ast(tree)
    wrapped_env = {k: _wrap_value(v) for k, v in context.items()}
    return _eval_node(tree, wrapped_env)


def load_invariants_yaml(invariants_path: Path) -> list[CandidateInvariant]:
    """Load CandidateInvariants from `.crucible/invariants.yaml`."""
    if not invariants_path.is_file():
        return []
    raw = yaml.safe_load(invariants_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return []

    items = raw.get("invariants")
    if not isinstance(items, list):
        return []

    invariants: list[CandidateInvariant] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        payload = dict(entry)
        if "provenance" not in payload or payload["provenance"] is None:
            payload["provenance"] = SourceProvenance(
                layer=DiscoveryLayer.LLM_INFERRED,
                file_path=invariants_path.name,
            ).model_dump()
        invariants.append(CandidateInvariant.model_validate(payload))
    return invariants


@dataclass(slots=True)
class InvariantRunResult:
    """Summary of domain invariant evaluation across a run's traces."""

    evaluated_count: int = 0
    passed_count: int = 0
    failed_count: int = 0
    skipped_unapproved_count: int = 0
    skipped_no_data_count: int = 0
    findings: list[VerificationFinding] = field(default_factory=list)


def _event_to_context(ev: HTTPTraceEvent) -> dict[str, Any]:
    return {
        "status": ev.status_code,
        "body": ev.response_body,
        "request_body": ev.request_body,
        "headers": ev.response_headers,
        "request_headers": ev.request_headers,
        "latency_ms": ev.latency_ms,
        "method": ev.method.value,
        "endpoint_id": ev.endpoint_id,
        "url": ev.url,
        "step_index": ev.step_index,
        "agent_id": ev.agent_id,
    }


def _matching_events(
    events: list[HTTPTraceEvent],
    inv: CandidateInvariant,
) -> list[HTTPTraceEvent]:
    targets = set(inv.target_endpoint_ids)
    if inv.verification_endpoint_id:
        targets.add(inv.verification_endpoint_id)
    if not targets:
        return list(events)
    return [ev for ev in events if ev.endpoint_id in targets]


def run_domain_invariants(
    events: list[HTTPTraceEvent],
    invariants: list[CandidateInvariant],
    *,
    k6_summary: dict[str, Any] | None = None,
    include_unapproved: bool = False,
) -> InvariantRunResult:
    """Evaluate human-approved domain invariants across per-response, stateful, and aggregate scopes."""
    result = InvariantRunResult()

    for inv in invariants:
        if not inv.approved and not include_unapproved:
            result.skipped_unapproved_count += 1
            continue

        # Pre-check AST safety once per invariant
        try:
            tree = ast.parse(inv.expression.strip(), mode="eval")
            _validate_ast(tree)
        except (SyntaxError, UnsafeExpressionError) as exc:
            result.evaluated_count += 1
            result.failed_count += 1
            result.findings.append(
                VerificationFinding(
                    id=f"inv_err_{inv.id}",
                    category=FindingCategory.DOMAIN_INVARIANT,
                    severity=CheckSeverity.MEDIUM,
                    title=f"Invalid/Unsafe Invariant Expression: {inv.name}",
                    description=f"Invariant '{inv.id}' could not be safely evaluated: {exc}",
                    invariant_id=inv.id,
                    evidence={"expression": inv.expression, "error": str(exc)},
                )
            )
            continue

        matched = _matching_events(events, inv)

        if inv.scope == InvariantScope.PER_RESPONSE:
            _eval_per_response(inv, matched, result)
        elif inv.scope == InvariantScope.STATEFUL_SEQUENCE:
            _eval_stateful_sequence(inv, matched, result)
        elif inv.scope == InvariantScope.POST_RUN_AGGREGATE:
            _eval_post_run_aggregate(inv, matched, k6_summary, result)

    return result


def _eval_per_response(
    inv: CandidateInvariant,
    matched: list[HTTPTraceEvent],
    result: InvariantRunResult,
) -> None:
    checks_status = _references_name(inv.expression, "status")
    applicable = [
        ev
        for ev in matched
        if ev.status_code is not None and (checks_status or (200 <= ev.status_code < 300))
    ]
    if not applicable:
        result.skipped_no_data_count += 1
        return

    result.evaluated_count += 1
    violations_by_agent: dict[str, list[tuple[HTTPTraceEvent, str]]] = defaultdict(list)

    for ev in applicable:
        ctx = _event_to_context(ev)
        try:
            ok = bool(safe_eval_expression(inv.expression, ctx))
            if not ok:
                violations_by_agent[ev.agent_id].append((ev, "Expression evaluated to False"))
        except Exception as exc:
            violations_by_agent[ev.agent_id].append((ev, f"{type(exc).__name__}: {exc}"))

    if not violations_by_agent:
        result.passed_count += 1
        return

    result.failed_count += 1
    for agent_id, failures in sorted(violations_by_agent.items()):
        failures.sort(key=lambda pair: pair[0].step_index)
        first_ev, first_reason = failures[0]
        result.findings.append(
            VerificationFinding(
                id=f"inv_{inv.id}_{agent_id}",
                category=FindingCategory.DOMAIN_INVARIANT,
                severity=CheckSeverity.HIGH,
                title=f"Domain Invariant Failed: {inv.name}",
                description=(
                    f"Invariant '{inv.id}' (`{inv.expression}`) failed {len(failures)}x "
                    f"for agent {agent_id} on {first_ev.endpoint_id}: {first_reason}"
                ),
                endpoint_id=first_ev.endpoint_id,
                agent_id=agent_id,
                step_indices=[ev.step_index for ev, _ in failures],
                invariant_id=inv.id,
                evidence={
                    "expression": inv.expression,
                    "scope": inv.scope.value,
                    "failure_count": len(failures),
                    "reason": first_reason,
                    "sample_status": first_ev.status_code,
                    "sample_body": first_ev.response_body,
                },
            )
        )


def _eval_stateful_sequence(
    inv: CandidateInvariant,
    matched: list[HTTPTraceEvent],
    result: InvariantRunResult,
) -> None:
    by_agent: dict[str, list[HTTPTraceEvent]] = defaultdict(list)
    for ev in matched:
        if ev.status_code is not None and 200 <= ev.status_code < 300:
            by_agent[ev.agent_id].append(ev)

    pairs_found = 0
    violations_by_agent: dict[str, list[tuple[HTTPTraceEvent, HTTPTraceEvent, str]]] = defaultdict(list)

    for agent_id, agent_events in sorted(by_agent.items()):
        agent_events.sort(key=lambda e: e.step_index)
        if len(agent_events) < 2:
            continue
        history_contexts: list[dict[str, Any]] = [_event_to_context(agent_events[0])]

        for prev_ev, curr_ev in zip(agent_events, agent_events[1:]):
            pairs_found += 1
            curr_ctx = _event_to_context(curr_ev)
            history_contexts.append(curr_ctx)
            ctx = {
                **curr_ctx,
                "prev_body": prev_ev.response_body,
                "prev_status": prev_ev.status_code,
                "prev_latency_ms": prev_ev.latency_ms,
                "prev_step_index": prev_ev.step_index,
                "history": list(history_contexts),
            }
            try:
                ok = bool(safe_eval_expression(inv.expression, ctx))
                if not ok:
                    violations_by_agent[agent_id].append(
                        (prev_ev, curr_ev, "Stateful transition evaluated to False")
                    )
            except Exception as exc:
                violations_by_agent[agent_id].append(
                    (prev_ev, curr_ev, f"{type(exc).__name__}: {exc}")
                )

    if pairs_found == 0:
        result.skipped_no_data_count += 1
        return

    result.evaluated_count += 1
    if not violations_by_agent:
        result.passed_count += 1
        return

    result.failed_count += 1
    for agent_id, failures in sorted(violations_by_agent.items()):
        prev_ev, curr_ev, reason = failures[0]
        step_indices = sorted({s for p, c, _ in failures for s in (p.step_index, c.step_index)})
        result.findings.append(
            VerificationFinding(
                id=f"inv_{inv.id}_{agent_id}",
                category=FindingCategory.DOMAIN_INVARIANT,
                severity=CheckSeverity.HIGH,
                title=f"Stateful Invariant Failed: {inv.name}",
                description=(
                    f"Stateful invariant '{inv.id}' (`{inv.expression}`) failed {len(failures)}x "
                    f"for agent {agent_id} between steps {prev_ev.step_index} -> {curr_ev.step_index}: {reason}"
                ),
                endpoint_id=curr_ev.endpoint_id,
                agent_id=agent_id,
                step_indices=step_indices,
                invariant_id=inv.id,
                evidence={
                    "expression": inv.expression,
                    "scope": inv.scope.value,
                    "failure_count": len(failures),
                    "reason": reason,
                    "prev_body": prev_ev.response_body,
                    "curr_body": curr_ev.response_body,
                },
            )
        )


def _eval_post_run_aggregate(
    inv: CandidateInvariant,
    matched: list[HTTPTraceEvent],
    k6_summary: dict[str, Any] | None,
    result: InvariantRunResult,
) -> None:
    if not matched and not k6_summary:
        result.skipped_no_data_count += 1
        return

    result.evaluated_count += 1
    event_dicts = [_event_to_context(ev) for ev in matched]
    statuses = [ev.status_code for ev in matched if ev.status_code is not None]
    bodies = [
        ev.response_body
        for ev in matched
        if ev.status_code is not None and 200 <= ev.status_code < 300 and ev.response_body is not None
    ]
    ctx = {
        "events": event_dicts,
        "statuses": statuses,
        "bodies": bodies,
        "total_requests": len(matched),
        "success_count": sum(1 for s in statuses if 200 <= s < 300),
        "error_4xx_count": sum(1 for s in statuses if 400 <= s < 500),
        "error_5xx_count": sum(1 for s in statuses if s >= 500),
        "k6_summary": k6_summary or {},
    }

    try:
        ok = bool(safe_eval_expression(inv.expression, ctx))
        reason = None if ok else "Post-run aggregate expression evaluated to False"
    except Exception as exc:
        ok = False
        reason = f"{type(exc).__name__}: {exc}"

    if ok:
        result.passed_count += 1
        return

    result.failed_count += 1
    result.findings.append(
        VerificationFinding(
            id=f"inv_{inv.id}_aggregate",
            category=FindingCategory.DOMAIN_INVARIANT,
            severity=CheckSeverity.HIGH,
            title=f"Aggregate Invariant Failed: {inv.name}",
            description=(
                f"Post-run aggregate invariant '{inv.id}' (`{inv.expression}`) failed "
                f"across {len(matched)} events: {reason}"
            ),
            endpoint_id=inv.target_endpoint_ids[0] if inv.target_endpoint_ids else None,
            invariant_id=inv.id,
            evidence={
                "expression": inv.expression,
                "scope": inv.scope.value,
                "reason": reason,
                "total_requests": len(matched),
                "success_count": ctx["success_count"],
                "error_5xx_count": ctx["error_5xx_count"],
            },
        )
    )