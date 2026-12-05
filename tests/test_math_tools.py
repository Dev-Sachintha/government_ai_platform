"""Regression tests for the AI Workspace symbolic mathematics tools."""
import sympy as sp
import pytest

from math_tools import (
    _calculate_algebra,
    _calculate_calculus,
    _calculate_trigonometry,
    parse_expression,
    parse_relation,
)


def test_algebra_simplifies_expands_and_factors_exactly():
    assert _calculate_algebra("Simplify", "(x^2 - 1)/(x - 1)") == sp.simplify((sp.Symbol("x", real=True)**2 - 1)/(sp.Symbol("x", real=True) - 1))
    assert _calculate_algebra("Expand", "(x + 2)^2") == sp.Symbol("x", real=True)**2 + 4*sp.Symbol("x", real=True) + 4
    assert _calculate_algebra("Factor", "x^2 - 5*x + 6") == (sp.Symbol("x", real=True) - 3)*(sp.Symbol("x", real=True) - 2)


def test_algebra_solves_equations_and_inequalities():
    assert _calculate_algebra("Solve equation", "x^2 - 5*x + 6 = 0") == [sp.Integer(2), sp.Integer(3)]
    solution = _calculate_algebra("Solve inequality", "x^2 - 4 > 0")
    assert solution == sp.Union(sp.Interval.open(-sp.oo, -2), sp.Interval.open(2, sp.oo))


def test_parser_rejects_python_execution_and_attribute_access():
    with pytest.raises(ValueError):
        parse_expression("__import__('os').system('echo unsafe')")
    with pytest.raises(ValueError):
        parse_expression("x.__class__")


def test_trigonometry_keeps_exact_values_and_solves_equations():
    assert _calculate_trigonometry("Exact trigonometric value", "sin(pi/6)") == sp.Rational(1, 2)
    assert _calculate_trigonometry("Degrees to radians", "", angle="180") == sp.pi
    assert _calculate_trigonometry("Radians to degrees", "", angle="pi/2") == 90
    solution = _calculate_trigonometry("Solve trigonometric equation", "sin(x) = 1/2")
    assert isinstance(solution, sp.Set)


def test_calculus_derivative_integrals_limits_and_series():
    assert _calculate_calculus("Differentiate", "x^3 + 2*x") == 3*sp.Symbol("x", real=True)**2 + 2
    assert _calculate_calculus("Integrate", "2*x") == sp.Symbol("x", real=True)**2
    assert _calculate_calculus("Definite integral", "x", lower="0", upper="2") == 2
    assert _calculate_calculus("Limit", "sin(x)/x", point="0") == 1
    series = _calculate_calculus("Taylor series", "exp(x)", point="0", order=3)
    assert str(series).startswith("1 + x + x**2/2 + x**3/6")


def test_relation_parser_supports_equality_and_inequality():
    x=sp.Symbol("x", real=True)
    assert parse_relation("x^2 = 4") == sp.Eq(x**2, 4)
    assert parse_relation("x > 2") == sp.Gt(x, 2)
