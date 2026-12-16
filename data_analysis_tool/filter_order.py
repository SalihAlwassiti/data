from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class FilterLogic:
    operator: str
    operands: tuple[FilterOrder, ...]

    def __post_init__(self):
        if self.operator not in ("AND", "OR"):
            raise ValueError("Filter operators must be AND or OR.")


FilterOrder = int | FilterLogic


def combine(operator, operands):
    terms = []
    for operand in operands:
        if isinstance(operand, FilterLogic) and operand.operator == operator:
            terms.extend(operand.operands)
        elif operand is not None:
            terms.append(operand)
    if not terms:
        return None
    if len(terms) == 1:
        return terms[0]
    return FilterLogic(operator, tuple(terms))


def parse_filter_order(text, numbers):
    """Parse a filter expression without evaluating user-supplied code or SQL."""
    tokens = deque(re.findall(r"[0-9]+|AND\b|OR\b|[()]|\S", text.upper()))
    known = {str(number): number for number in numbers}

    def parse_operand(depth):
        token = tokens.popleft() if tokens else ""
        if token == "(":
            if depth >= 64:
                raise ValueError("The filter expression has too many nested parentheses.")
            result = parse_or(depth + 1)
            if not tokens or tokens.popleft() != ")":
                raise ValueError("Expected a closing parenthesis.")
            return result
        if token in known:
            return known[token]
        if token.isascii() and token.isdigit():
            raise ValueError(f"Filter #{token[:32]} does not exist.")
        raise ValueError("Expected a pill number or an opening parenthesis.")

    def parse_chain(operator, parse_term, depth):
        terms = [parse_term(depth)]
        while tokens and tokens[0] == operator:
            tokens.popleft()
            terms.append(parse_term(depth))
        return combine(operator, terms)

    def parse_and(depth):
        return parse_chain("AND", parse_operand, depth)

    def parse_or(depth):
        return parse_chain("OR", parse_and, depth)

    if not tokens:
        return None
    result = parse_or(0)
    if tokens:
        raise ValueError("Expected AND or OR between filters. Check the parentheses.")
    return result


def map_filter_order(order, numbers):
    """Drop unavailable pills and remap the remaining numbers."""
    if isinstance(order, FilterLogic):
        return combine(order.operator, (map_filter_order(term, numbers) for term in order.operands))
    return numbers.get(order)


def filter_numbers(order):
    if isinstance(order, FilterLogic):
        for term in order.operands:
            yield from filter_numbers(term)
    elif order is not None:
        yield order


def render_filter_order(order, label=str):
    def render(term):
        if isinstance(term, FilterLogic):
            separator = f" {term.operator} "
            return f"({separator.join(map(render, term.operands))})"
        return label(term)

    if order is None:
        return ""
    result = render(order)
    return result[1:-1] if isinstance(order, FilterLogic) else result
