"""Advanced scientific, symbolic, matrix, and graphing calculator for AI Workspace."""
from __future__ import annotations

import numpy as np
import plotly.graph_objects as go
import streamlit as st
import sympy as sp

from math_tools import parse_expression, _symbol


def matrix_from_text(raw: str) -> sp.Matrix:
    """Parse a matrix from semicolon-separated rows and comma-separated entries."""
    rows = [row.strip() for row in str(raw).strip().split(";") if row.strip()]
    if not rows:
        raise ValueError("Enter matrix rows, e.g. 1,2;3,4")
    parsed = [[parse_expression(item.strip()) for item in row.split(",")] for row in rows]
    if not parsed or any(len(row) != len(parsed[0]) for row in parsed):
        raise ValueError("Every matrix row must contain the same number of entries.")
    if len(parsed) > 10 or len(parsed[0]) > 10:
        raise ValueError("Matrices are limited to 10 × 10 for interactive calculations.")
    return sp.Matrix(parsed)


def matrix_operation(operation: str, first: str, second: str = ""):
    a = matrix_from_text(first)
    if operation == "Determinant":
        if a.rows != a.cols:
            raise ValueError("Determinant requires a square matrix.")
        return a.det()
    if operation == "Inverse":
        if a.rows != a.cols:
            raise ValueError("Inverse requires a square matrix.")
        return a.inv()
    if operation == "Transpose":
        return a.T
    if operation == "Rank":
        return a.rank()
    if operation == "Row-reduced echelon form":
        return a.rref()[0]
    if operation == "Eigenvalues":
        if a.rows != a.cols:
            raise ValueError("Eigenvalues require a square matrix.")
        return a.eigenvals()
    if operation in ("Add", "Subtract", "Multiply"):
        b = matrix_from_text(second)
        if operation in ("Add", "Subtract") and a.shape != b.shape:
            raise ValueError("Addition and subtraction require matrices of equal dimensions.")
        if operation == "Multiply" and a.cols != b.rows:
            raise ValueError("Matrix multiplication requires columns of A = rows of B.")
        return {"Add": lambda: a + b, "Subtract": lambda: a - b,
                "Multiply": lambda: a * b}[operation]()
    raise ValueError("Choose a supported matrix operation.")


def scientific_value(expression: str, angle_mode: str = "Radians"):
    expr = parse_expression(expression)
    if angle_mode == "Degrees":
        expr = expr.replace(
            lambda node: isinstance(node, sp.Function) and node.func in (sp.sin, sp.cos, sp.tan),
            lambda node: node.func(node.args[0] * sp.pi / 180),
        )
    if expr.free_symbols:
        raise ValueError("Scientific evaluation requires a numeric expression without variables.")
    return sp.N(expr, 15)


def calculus_with_steps(operation: str, expression: str, variable: str = "x",
                        lower: str = "", upper: str = ""):
    x = _symbol(variable)
    expr = parse_expression(expression)
    steps = [f"Given: f({variable}) = {sp.sstr(expr)}"]

    def explain_derivative(item):
        if isinstance(item, sp.Add):
            parts = []
            steps.append("Sum rule: differentiate each term separately.")
            for term in item.args:
                derivative = explain_derivative(term)
                parts.append(derivative)
                steps.append(f"d/d{variable} [{sp.sstr(term)}] = {sp.sstr(derivative)}")
            return sp.Add(*parts)
        if isinstance(item, sp.Mul) and len(item.args) > 1:
            steps.append("Product rule: (u·v)' = u'·v + u·v' (extended to all factors).")
            terms = []
            factors = list(item.args)
            for index, factor in enumerate(factors):
                differentiated = [sp.diff(value, x) if i == index else value
                                  for i, value in enumerate(factors)]
                terms.append(sp.Mul(*differentiated))
            result = sp.Add(*terms)
            steps.append(f"Product-rule expansion = {sp.sstr(result)}")
            return result
        if isinstance(item, sp.Pow) and item.exp.is_number:
            if item.base == x:
                result = item.exp * x ** (item.exp - 1)
                steps.append(f"Power rule: d/d{variable} [{sp.sstr(item)}] = {sp.sstr(result)}")
                return result
            inner_derivative = sp.diff(item.base, x)
            result = item.exp * item.base ** (item.exp - 1) * inner_derivative
            steps.append("Chain rule: differentiate the outer power, then multiply by the inner derivative.")
            steps.append(f"= {sp.sstr(result)}")
            return result
        if isinstance(item, sp.Function):
            result = sp.diff(item, x)
            steps.append(f"Apply the chain rule / standard function derivative: {sp.sstr(item)} → {sp.sstr(result)}")
            return result
        result = sp.diff(item, x)
        steps.append(f"d/d{variable} [{sp.sstr(item)}] = {sp.sstr(result)}")
        return result

    if operation == "Differentiate":
        result = explain_derivative(expr)
        steps.append(f"Therefore f'({variable}) = {sp.sstr(sp.simplify(result))}")
        return sp.simplify(result), steps

    if operation in ("Integrate", "Definite integral"):
        if operation == "Definite integral":
            if not lower.strip() or not upper.strip():
                raise ValueError("Enter both integration bounds.")
            lo, hi = parse_expression(lower), parse_expression(upper)
        steps.append("Use linearity: integrate each additive term separately.")
        terms = expr.args if isinstance(expr, sp.Add) else (expr,)
        for term in terms:
            anti_term = sp.integrate(term, x)
            if isinstance(term, sp.Pow) and term.base == x and term.exp != -1:
                steps.append(f"Power rule: ∫ {sp.sstr(term)} d{variable} = {sp.sstr(anti_term)}")
            elif term == x ** -1:
                steps.append(f"Log rule: ∫ 1/{variable} d{variable} = log|{variable}|")
            else:
                steps.append(f"Antiderivative of {sp.sstr(term)} = {sp.sstr(anti_term)}")
        anti = sp.integrate(expr, x)
        if operation == "Integrate":
            steps.append(f"Combine terms: F({variable}) = {sp.sstr(anti)} + C")
            return anti, steps
        result = sp.integrate(expr, (x, lo, hi))
        steps.extend([f"Antiderivative: F({variable}) = {sp.sstr(anti)}",
                      f"Fundamental Theorem of Calculus: F({sp.sstr(hi)}) − F({sp.sstr(lo)})",
                      f"Substitute the bounds: {sp.sstr(result)}"])
        return result, steps
    raise ValueError("Choose Differentiate, Integrate, or Definite integral.")


def render_advanced_calculator():
    """Single consolidated calculator panel for all mathematical workflows."""
    st.markdown("### 🧮 Advanced Scientific & Graphing Calculator")
    st.caption("Scientific evaluation · symbolic mathematics · calculus steps · matrices · interactive 2D/3D graphs")
    scientific_tab, symbolic_tab, calculus_tab, matrix_tab, graph_tab = st.tabs(
        ["Scientific", "Symbolic", "Calculus", "Matrices", "Graphing"]
    )

    with scientific_tab:
        st.markdown("**Scientific calculator**")
        angle_mode = st.radio("Angle mode", ["Radians", "Degrees"], horizontal=True, key="adv_sci_angle")
        sci_expr = st.text_input("Expression", placeholder="e.g. sin(pi/6) + sqrt(25) + log(100,10)", key="adv_sci_expr")
        st.caption("Functions: sin, cos, tan, asin, acos, atan, sinh, cosh, tanh, sqrt, log, ln, exp, factorial. Constants: pi, e, I.")
        if st.button("Evaluate", key="adv_sci_run", type="primary"):
            try:
                result = scientific_value(sci_expr, angle_mode)
                st.success(f"Result: {result}")
                st.latex(sp.latex(result))
                st.session_state["adv_calc_last"] = f"Evaluate {sci_expr} = {result}"
            except Exception as exc:
                st.error(str(exc))

    with symbolic_tab:
        st.markdown("**Symbolic mathematics**")
        operation = st.selectbox("Operation", ["Simplify", "Expand", "Factor", "Solve equation",
            "Solve inequality", "Polynomial roots", "Partial fractions", "Trigonometric identity simplification"], key="adv_sym_op")
        expr = st.text_input("Expression / equation", placeholder="e.g. x^2 - 5*x + 6 = 0", key="adv_sym_expr")
        variable = st.text_input("Variable", value="x", key="adv_sym_var")
        if st.button("Calculate symbolically", key="adv_sym_run", type="primary"):
            try:
                x = _symbol(variable)
                if operation == "Trigonometric identity simplification":
                    result = sp.trigsimp(parse_expression(expr))
                elif operation == "Solve equation":
                    from math_tools import parse_relation
                    rel = parse_relation(expr)
                    result = sp.solve(rel, x) if isinstance(rel, sp.Equality) else sp.solve(sp.Eq(rel, 0), x)
                elif operation == "Solve inequality":
                    from math_tools import parse_relation
                    result = sp.solve_univariate_inequality(parse_relation(expr), x, relational=False)
                else:
                    value = parse_expression(expr)
                    funcs = {"Simplify": sp.simplify, "Expand": sp.expand, "Factor": sp.factor,
                             "Polynomial roots": lambda q: sp.solve(q, x),
                             "Partial fractions": lambda q: sp.apart(q, x)}
                    result = funcs[operation](value)
                st.markdown("**Exact result**")
                st.latex(sp.latex(result))
                st.code(str(result))
                st.session_state["adv_calc_last"] = f"{operation}: {expr} = {result}"
            except Exception as exc:
                st.error(f"Calculation failed: {exc}")

    with calculus_tab:
        st.markdown("**Differentiation & integration with working**")
        calc_op = st.selectbox("Calculus operation", ["Differentiate", "Integrate", "Definite integral"], key="adv_calc_op")
        calc_expr = st.text_input("Function f(x)", placeholder="e.g. x^2*sin(x) + 3*x", key="adv_calc_expr")
        calc_var = st.text_input("Variable", value="x", key="adv_calc_var")
        c1, c2 = st.columns(2)
        lo = c1.text_input("Lower bound", placeholder="0", key="adv_calc_lo")
        hi = c2.text_input("Upper bound", placeholder="pi", key="adv_calc_hi")
        if st.button("Solve with steps", key="adv_calc_run", type="primary"):
            try:
                result, steps = calculus_with_steps(calc_op, calc_expr, calc_var, lo, hi)
                st.markdown("**Step-by-step working**")
                for index, step in enumerate(steps, 1):
                    st.markdown(f"{index}. {step}")
                st.markdown("**Final exact result**")
                st.latex(sp.latex(result))
                st.session_state["adv_calc_last"] = f"{calc_op} of {calc_expr} = {result}"
            except Exception as exc:
                st.error(f"Calculus failed: {exc}")

    with matrix_tab:
        st.markdown("**Matrix & linear algebra**")
        mat_op = st.selectbox("Matrix operation", ["Determinant", "Inverse", "Transpose", "Rank",
            "Row-reduced echelon form", "Eigenvalues", "Add", "Subtract", "Multiply"], key="adv_mat_op")
        first = st.text_area("Matrix A (rows separated by ;, entries by ,)", value="1,2;3,4", key="adv_mat_a")
        second = ""
        if mat_op in ("Add", "Subtract", "Multiply"):
            second = st.text_area("Matrix B", value="5,6;7,8", key="adv_mat_b")
        if st.button("Calculate matrix", key="adv_mat_run", type="primary"):
            try:
                result = matrix_operation(mat_op, first, second)
                st.markdown("**Result**")
                if isinstance(result, sp.MatrixBase):
                    st.dataframe(np.array(result.tolist(), dtype=object), hide_index=True)
                    st.latex(sp.latex(result))
                else:
                    st.write(result)
                    st.latex(sp.latex(result))
                st.session_state["adv_calc_last"] = f"Matrix {mat_op}: {result}"
            except Exception as exc:
                st.error(f"Matrix operation failed: {exc}")

    with graph_tab:
        graph_type = st.radio("Graph type", ["2D function", "3D surface f(x, y)"], horizontal=True, key="adv_graph_type")
        if graph_type == "2D function":
            graph_expr = st.text_input("f(x)", value="sin(x)", key="adv_graph_2d_expr")
            x_min, x_max = st.columns(2)
            xmin = x_min.number_input("x minimum", value=-10.0, key="adv_graph_xmin")
            xmax = x_max.number_input("x maximum", value=10.0, key="adv_graph_xmax")
            if st.button("Plot 2D graph", key="adv_graph_2d_run", type="primary"):
                try:
                    expr = parse_expression(graph_expr)
                    x = sp.Symbol("x", real=True)
                    if expr.free_symbols - {x}:
                        raise ValueError("Use x as the only graph variable.")
                    fn = sp.lambdify(x, expr, modules=["numpy"])
                    values = np.linspace(xmin, xmax, 600)
                    with np.errstate(all="ignore"):
                        y = np.asarray(fn(values), dtype=float)
                    y = np.array(np.broadcast_to(y, values.shape), dtype=float, copy=True)
                    y[~np.isfinite(y)] = np.nan
                    fig = go.Figure(go.Scatter(x=values, y=y, mode="lines", name=f"y = {graph_expr}"))
                    fig.update_layout(xaxis_title="x", yaxis_title="f(x)", template="plotly_white")
                    st.plotly_chart(fig, use_container_width=True)
                except Exception as exc:
                    st.error(f"Could not plot function: {exc}")
        else:
            surface_expr = st.text_input("f(x, y)", value="sin(sqrt(x^2 + y^2))", key="adv_graph_3d_expr")
            c1, c2 = st.columns(2)
            span = c1.slider("Plot range", min_value=2, max_value=20, value=6, key="adv_graph_3d_span")
            resolution = c2.slider("Resolution", min_value=20, max_value=100, value=45, step=5, key="adv_graph_3d_resolution")
            if st.button("Plot 3D surface", key="adv_graph_3d_run", type="primary"):
                try:
                    expr = parse_expression(surface_expr)
                    x, y = sp.symbols("x y", real=True)
                    if expr.free_symbols - {x, y}:
                        raise ValueError("Use x and y as the only surface variables.")
                    fn = sp.lambdify((x, y), expr, modules=["numpy"])
                    axis = np.linspace(-span, span, resolution)
                    xx, yy = np.meshgrid(axis, axis)
                    with np.errstate(all="ignore"):
                        zz = np.asarray(fn(xx, yy), dtype=float)
                    zz = np.array(np.broadcast_to(zz, xx.shape), dtype=float, copy=True)
                    zz[~np.isfinite(zz)] = np.nan
                    fig = go.Figure(data=[go.Surface(x=xx, y=yy, z=zz, colorscale="Viridis")])
                    fig.update_layout(scene={"xaxis_title": "x", "yaxis_title": "y", "zaxis_title": "f(x,y)"},
                                      template="plotly_white")
                    st.plotly_chart(fig, use_container_width=True)
                except Exception as exc:
                    st.error(f"Could not plot surface: {exc}")

    if st.session_state.get("adv_calc_last"):
        with st.container(border=True):
            st.caption("Latest calculator result")
            st.code(st.session_state["adv_calc_last"])
            if st.button("Send result to Message AI", key="adv_calc_send"):
                st.session_state["pending_prompt"] = (
                    "Explain and verify this advanced mathematics calculation step by step. "
                    + st.session_state["adv_calc_last"]
                )
                st.rerun()
