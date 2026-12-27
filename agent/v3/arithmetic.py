"""Bounded four-operation arithmetic for V3. No pricing rules or implicit rounding."""
from fractions import Fraction
import operator
import re


MAX_LENGTH = 512
MAX_DEPTH = 16
MAX_OPERATIONS = 64
INTEGER_DIGITS = 18
DECIMAL_PLACES = 12
_INTERMEDIATE_LIMIT = 10 ** 96
_ASCII = str.maketrans("０１２３４５６７８９．＋－＊／（）　×÷−", "0123456789.+-*/() */-")
# The second alternative retains *every* non-space character, including invalid
# input. In particular, "1 2" must never become the literal "12".
_TOKEN = re.compile(r"[0-9]+(?:\.[0-9]+)?|[^ ]")
_OPS = {"+": (1, operator.add), "-": (1, operator.sub),
        "*": (2, operator.mul), "/": (2, operator.truediv)}
_SYNTAX = "请使用十进制数字、四则运算符和成对括号，省略单位、分隔符和等号。"
_PRECISION = "小数不能在 12 位内精确表示，请先核对舍入规则。"


def normalize(expression: str) -> str:
    """Translate only supported full-width and mathematical equivalents."""
    if not isinstance(expression, str) or not 0 < len(expression) <= MAX_LENGTH:
        raise ValueError(f"算式须为 1 至 {MAX_LENGTH} 个字符的文本。")
    return expression.translate(_ASCII)


class _Parser:
    def __init__(self, text):
        self.tokens = iter(_TOKEN.findall(text))
        self.token = next(self.tokens, "")
        self.operations = 0

    def take(self):
        current = self.token
        self.token = next(self.tokens, "")
        if current in _OPS:
            self.operations += 1
            if self.operations > MAX_OPERATIONS:
                raise ValueError(f"每条算式最多包含 {MAX_OPERATIONS} 个运算符。")
        return current

    def operand(self, depth):
        negative = self.token == "-"
        if self.token in ("+", "-"):
            self.take()
        token = self.take()
        if token == "(":
            if depth >= MAX_DEPTH:
                raise ValueError(f"括号最多嵌套 {MAX_DEPTH} 层。")
            value = self.expression(depth + 1)
            if self.take() != ")":
                raise ValueError(_SYNTAX)
        elif token and "0" <= token[0] <= "9":
            integer, _, decimal = token.partition(".")
            if len(integer) > INTEGER_DIGITS:
                raise ValueError(f"每个数的整数部分最多 {INTEGER_DIGITS} 位。")
            if len(decimal) > DECIMAL_PLACES:
                raise ValueError(_PRECISION)
            value = Fraction(token)
        else:
            raise ValueError(_SYNTAX)
        return -value if negative else value

    def expression(self, depth=0, minimum=1):
        value = self.operand(depth)
        while self.token in _OPS:
            precedence, apply = _OPS[self.token]
            if precedence < minimum:
                break
            op = self.take()
            # Equal-precedence operators associate to the left.
            right = self.expression(depth, precedence + 1)
            if op == "/" and not right:
                raise ValueError("除数不能为零，请核对算式。")
            value = apply(value, right)
            if max(abs(value.numerator), value.denominator) >= _INTERMEDIATE_LIMIT:
                raise ValueError("算式中间值过大，请简化算式。")
        return value


def calculate(expression: str) -> str:
    """Return the exact decimal result or raise ValueError without echoing input."""
    parser = _Parser(normalize(expression))
    value = parser.expression()
    if parser.token:
        raise ValueError(_SYNTAX)
    integer, rest = divmod(abs(value.numerator), value.denominator)
    if integer >= 10 ** INTEGER_DIGITS:
        raise ValueError(f"结果的整数部分不能超过 {INTEGER_DIGITS} 位。")
    # Scale only the final fraction. Terms such as 1/3 * 3 stay exact.
    digits, remainder = divmod(rest * 10 ** DECIMAL_PLACES, value.denominator)
    if remainder:
        raise ValueError(_PRECISION)
    decimal = str(digits).zfill(DECIMAL_PLACES).rstrip("0").ljust(2, "0")
    return f"{'-' if value < 0 else ''}{integer}.{decimal}"
