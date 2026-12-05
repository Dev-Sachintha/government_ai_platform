import sympy as sp
import pytest

from advanced_calculator import matrix_from_text, matrix_operation, scientific_value, calculus_with_steps


def x_symbol():
    return sp.Symbol("x", real=True)


def test_scientific_calculator_exact_numeric_evaluation():
    assert scientific_value("sin(pi/6) + sqrt(25)") == sp.Float("5.5")


def test_scientific_degree_mode_converts_trigonometric_arguments():
    assert scientific_value("sin(30)", "Degrees") == sp.Float("0.5")


def test_matrix_operations_cover_determinant_inverse_and_rref():
    assert matrix_operation("Determinant", "1,2;3,4") == -2
    assert matrix_operation("Inverse", "1,2;3,4") == sp.Matrix([[-2, 1], [sp.Rational(3, 2), sp.Rational(-1, 2)]])
    assert matrix_operation("Row-reduced echelon form", "1,2;2,4") == sp.Matrix([[1, 2], [0, 0]])


def test_matrix_dimensions_are_validated():
    with pytest.raises(ValueError):
        matrix_operation("Add", "1,2;3,4", "1,2,3")


def test_matrix_eigenvalues():
    assert matrix_operation("Eigenvalues", "2,0;0,3") == {sp.Integer(2): 1, sp.Integer(3): 1}


def test_calculus_steps_return_exact_derivative_and_integration_working():
    derivative, dsteps = calculus_with_steps("Differentiate", "x^3 + 2*x")
    assert derivative == 3 * sp.Symbol("x", real=True)**2 + 2
    assert len(dsteps) >= 3
    product_derivative, product_steps = calculus_with_steps("Differentiate", "x^2*sin(x)")
    assert sp.simplify(product_derivative - (2*x_symbol()*sp.sin(x_symbol()) + x_symbol()**2*sp.cos(x_symbol()))) == 0
    assert any("Product rule" in step for step in product_steps)
    integral, isteps = calculus_with_steps("Integrate", "2*x")
    assert integral == sp.Symbol("x", real=True)**2
    assert " + C" in isteps[-1]
    definite, steps = calculus_with_steps("Definite integral", "x", lower="0", upper="2")
    assert definite == 2
