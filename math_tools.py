"""Interactive symbolic mathematics tools embedded in the AI Workspace.

Expressions are parsed from a restricted Python AST; arbitrary Python evaluation is
never used. SymPy supplies exact symbolic algebra, trigonometry, and calculus.
"""
from __future__ import annotations

import ast
import re

import sympy as sp
import streamlit as st


_FUNCTIONS = {
    "sin": sp.sin, "cos": sp.cos, "tan": sp.tan,
    "asin": sp.asin, "acos": sp.acos, "atan": sp.atan,
    "sinh": sp.sinh, "cosh": sp.cosh, "tanh": sp.tanh,
    "sqrt": sp.sqrt, "log": sp.log, "ln": sp.log, "exp": sp.exp,
    "abs": sp.Abs, "Abs": sp.Abs, "factorial": sp.factorial,
}
_CONSTANTS = {"pi": sp.pi, "e": sp.E, "E": sp.E, "I": sp.I}


def _ast_to_sympy(node):
    if isinstance(node, ast.Expression):
        return _ast_to_sympy(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return sp.Integer(node.value) if isinstance(node.value, int) else sp.Rational(str(node.value))
    if isinstance(node, ast.Name):
        if node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        if node.id in _FUNCTIONS:
            raise ValueError("A function name must be called with parentheses.")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", node.id):
            raise ValueError("Invalid variable name.")
        return sp.Symbol(node.id, real=True)
    if isinstance(node, ast.BinOp):
        left, right = _ast_to_sympy(node.left), _ast_to_sympy(node.right)
        operations = {
            ast.Add: lambda: left + right,
            ast.Sub: lambda: left - right,
            ast.Mult: lambda: left * right,
            ast.Div: lambda: left / right,
            ast.Pow: lambda: left ** right,
            ast.Mod: lambda: sp.Mod(left, right),
        }
        operation = operations.get(type(node.op))
        if operation is None:
            raise ValueError("This operator is not supported.")
        return operation()
    if isinstance(node, ast.UnaryOp):
        value = _ast_to_sympy(node.operand)
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return value
        raise ValueError("This unary operator is not supported.")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        function = _FUNCTIONS.get(node.func.id)
        if function is None or node.keywords or not 1 <= len(node.args) <= 2:
            raise ValueError("Only supported mathematical functions may be used.")
        return function(*[_ast_to_sympy(arg) for arg in node.args])
    raise ValueError("Unsupported expression. Use numbers, variables, +, -, *, /, ^, and supported functions.")


def parse_expression(expression: str):
    """Parse a mathematical expression without eval/exec or attribute access."""
    expression = str(expression or "").strip().replace("^", "**")
    if not expression or len(expression) > 500:
        raise ValueError("Enter a mathematical expression (maximum 500 characters).")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError("Expression syntax is invalid. Example: x^2 + 3*x - 4") from exc
    return _ast_to_sympy(tree)


def parse_relation(relation: str):
    relation = str(relation or "").strip().replace("^", "**")
    match = re.search(r"(<=|>=|==|=|<|>)", relation)
    if not match:
        return parse_expression(relation)
    left = parse_expression(relation[:match.start()])
    right = parse_expression(relation[match.end():])
    operator = match.group(1)
    if operator in ("=", "=="):
        return sp.Eq(left, right)
    return {"<": sp.Lt, "<=": sp.Le, ">": sp.Gt, ">=": sp.Ge}[operator](left, right)


def _symbol(name: str):
    name = (name or "x").strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        raise ValueError("Variable must start with a letter and contain only letters, numbers, or underscores.")
    return sp.Symbol(name, real=True)


def _calculate_algebra(operation: str, expression: str, variable: str = "x", value: str = ""):
    symbol = _symbol(variable)
    if operation in ("Solve equation", "Solve inequality"):
        relation = parse_relation(expression)
        if operation == "Solve inequality":
            if not isinstance(relation, (sp.core.relational.StrictLessThan, sp.core.relational.LessThan,
                                         sp.core.relational.StrictGreaterThan, sp.core.relational.GreaterThan)):
                raise ValueError("Enter an inequality such as x^2 - 4 > 0.")
            return sp.solve_univariate_inequality(relation, symbol, relational=False)
        if isinstance(relation, sp.Equality):
            return sp.solve(relation, symbol)
        return sp.solve(sp.Eq(relation, 0), symbol)
    expr = parse_expression(expression)
    operations = {
        "Simplify": sp.simplify,
        "Expand": sp.expand,
        "Factor": sp.factor,
        "Collect terms": lambda item: sp.collect(sp.expand(item), symbol),
        "Partial fractions": lambda item: sp.apart(item, symbol),
        "Polynomial roots": lambda item: sp.solve(item, symbol),
    }
    if operation == "Evaluate at a value":
        if not value.strip():
            raise ValueError("Enter the value to substitute.")
        return sp.simplify(expr.subs(symbol, parse_expression(value)))
    function = operations.get(operation)
    if function is None:
        raise ValueError("Choose a supported algebra operation.")
    return function(expr)


def _calculate_trigonometry(operation: str, expression: str, variable: str = "x", angle: str = ""):
    symbol = _symbol(variable)
    if operation == "Degrees to radians":
        if not angle.strip():
            raise ValueError("Enter an angle in degrees.")
        return sp.simplify(parse_expression(angle) * sp.pi / 180)
    if operation == "Radians to degrees":
        if not angle.strip():
            raise ValueError("Enter an angle in radians.")
        return sp.simplify(parse_expression(angle) * 180 / sp.pi)
    if operation == "Solve trigonometric equation":
        relation = parse_relation(expression)
        if not isinstance(relation, sp.Equality):
            raise ValueError("Enter an equation such as sin(x) = 1/2.")
        return sp.solveset(relation, symbol, domain=sp.S.Reals)
    expr = parse_expression(expression)
    if operation == "Simplify trigonometric identity":
        return sp.trigsimp(expr)
    if operation == "Expand trigonometric expression":
        return sp.expand_trig(expr)
    if operation == "Exact trigonometric value":
        return sp.trigsimp(sp.simplify(expr))
    raise ValueError("Choose a supported trigonometry operation.")


def _calculate_calculus(operation: str, expression: str, variable: str = "x",
                        point: str = "0", lower: str = "", upper: str = "", order: int = 5):
    symbol = _symbol(variable)
    expr = parse_expression(expression)
    if operation == "Differentiate":
        return sp.diff(expr, symbol)
    if operation == "Integrate":
        return sp.integrate(expr, symbol)
    if operation == "Definite integral":
        if not lower.strip() or not upper.strip():
            raise ValueError("Enter both lower and upper integration limits.")
        return sp.integrate(expr, (symbol, parse_expression(lower), parse_expression(upper)))
    if operation == "Limit":
        if not point.strip():
            raise ValueError("Enter the point at which to evaluate the limit.")
        return sp.limit(expr, symbol, parse_expression(point))
    if operation == "Taylor series":
        if not point.strip():
            raise ValueError("Enter the expansion point.")
        if not 1 <= int(order) <= 12:
            raise ValueError("Series order must be between 1 and 12.")
        return sp.series(expr, symbol, parse_expression(point), int(order) + 1)
    raise ValueError("Choose a supported calculus operation.")


def _show_result(subject: str, operation: str, expression: str, result):
    st.markdown("**Result**")
    st.latex(sp.latex(result))
    st.code(str(result), language="text")
    st.session_state[f"math_tool_result_{subject}"] = {
        "operation": operation, "expression": expression, "result": str(result)
    }


def render_math_tools():
    """Render the Mathematics Tools panel immediately above the chat composer."""
    st.markdown("### 🧮 Mathematics Tools")
    st.caption("Exact symbolic calculations for Algebra, Trigonometry, and Calculus. Use ^ for powers; examples are shown in each tool.")
    algebra_tab, trig_tab, calculus_tab = st.tabs(["Algebra", "Trigonometry", "Calculus"])

    with algebra_tab:
        operation = st.selectbox(
            "Algebra tool",
            ["Simplify", "Expand", "Factor", "Solve equation", "Solve inequality",
             "Collect terms", "Partial fractions", "Polynomial roots", "Evaluate at a value"],
            key="math_alg_operation",
        )
        expression = st.text_input("Expression / equation", placeholder="e.g. x^2 - 5*x + 6 = 0", key="math_alg_expression")
        c1, c2 = st.columns(2)
        variable = c1.text_input("Variable", value="x", key="math_alg_variable")
        value = c2.text_input("Substitution value (if needed)", placeholder="e.g. 3", key="math_alg_value")
        if st.button("Calculate Algebra", type="primary", key="math_alg_run"):
            try:
                _show_result("algebra", operation, expression, _calculate_algebra(operation, expression, variable, value))
            except Exception as exc:
                st.error(f"Could not calculate: {exc}")
        result = st.session_state.get("math_tool_result_algebra")
        if result:
            st.markdown(f"**Last result — {result['operation']}**")
            st.latex(sp.latex(parse_expression(result["result"])) if not result["result"].startswith("ConditionSet") else r"\text{See textual result below}")
            st.code(result["result"], language="text")
            if st.button("Send to Message", key="math_alg_send"):
                st.session_state["pending_prompt"] = (
                    f"Please explain and verify this Algebra calculation step by step. "
                    f"Operation: {result['operation']}. Input: {result['expression']}. "
                    f"Computed result: {result['result']}. Reply in the language I used."
                )
                st.rerun()

    with trig_tab:
        operation = st.selectbox(
            "Trigonometry tool",
            ["Exact trigonometric value", "Simplify trigonometric identity",
             "Expand trigonometric expression", "Solve trigonometric equation",
             "Degrees to radians", "Radians to degrees"],
            key="math_trig_operation",
        )
        expression = st.text_input("Expression / equation", placeholder="e.g. sin(pi/6) or sin(x) = 1/2", key="math_trig_expression")
        c1, c2 = st.columns(2)
        variable = c1.text_input("Variable", value="x", key="math_trig_variable")
        angle = c2.text_input("Angle for conversion", placeholder="e.g. 180 or pi", key="math_trig_angle")
        if st.button("Calculate Trigonometry", type="primary", key="math_trig_run"):
            try:
                _show_result("trigonometry", operation, expression or angle, _calculate_trigonometry(operation, expression, variable, angle))
            except Exception as exc:
                st.error(f"Could not calculate: {exc}")
        result = st.session_state.get("math_tool_result_trigonometry")
        if result:
            st.markdown(f"**Last result — {result['operation']}**")
            st.code(result["result"], language="text")
            if st.button("Send to Message", key="math_trig_send"):
                st.session_state["pending_prompt"] = (
                    f"Please explain and verify this Trigonometry calculation step by step. "
                    f"Operation: {result['operation']}. Input: {result['expression']}. "
                    f"Computed result: {result['result']}. Reply in the language I used."
                )
                st.rerun()

    with calculus_tab:
        operation = st.selectbox(
            "Calculus tool",
            ["Differentiate", "Integrate", "Definite integral", "Limit", "Taylor series"],
            key="math_calc_operation",
        )
        expression = st.text_input("Function / expression", placeholder="e.g. x^3 + 2*x", key="math_calc_expression")
        c1, c2 = st.columns(2)
        variable = c1.text_input("Variable", value="x", key="math_calc_variable")
        point = c2.text_input("Point (limit / series)", value="0", key="math_calc_point")
        c3, c4 = st.columns(2)
        lower = c3.text_input("Lower bound (definite integral)", placeholder="e.g. 0", key="math_calc_lower")
        upper = c4.text_input("Upper bound (definite integral)", placeholder="e.g. pi", key="math_calc_upper")
        order = st.number_input("Taylor series order", min_value=1, max_value=12, value=5, key="math_calc_order")
        if st.button("Calculate Calculus", type="primary", key="math_calc_run"):
            try:
                _show_result("calculus", operation, expression, _calculate_calculus(
                    operation, expression, variable, point, lower, upper, int(order)
                ))
            except Exception as exc:
                st.error(f"Could not calculate: {exc}")
        result = st.session_state.get("math_tool_result_calculus")
        if result:
            st.markdown(f"**Last result — {result['operation']}**")
            st.code(result["result"], language="text")
            if st.button("Send to Message", key="math_calc_send"):
                st.session_state["pending_prompt"] = (
                    f"Please explain and verify this Calculus calculation step by step. "
                    f"Operation: {result['operation']}. Input: {result['expression']}. "
                    f"Computed result: {result['result']}. Reply in the language I used."
                )
                st.rerun()
