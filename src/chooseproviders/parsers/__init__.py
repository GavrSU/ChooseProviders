from __future__ import annotations

from .base import BaseParser, ParsedModel, ParserError
from .routerai import RouterAIParser

PARSERS: list[BaseParser] = [RouterAIParser()]


def get_parser(url: str) -> BaseParser | None:
    for parser in PARSERS:
        if parser.matches(url):
            return parser
    return None


def parser_for_url(url: str) -> BaseParser:
    parser = get_parser(url)
    if parser is None:
        raise ParserError(f"Нет парсера для {url}. Поддерживаются: {', '.join(p.title for p in PARSERS)}")
    return parser


__all__ = ["BaseParser", "ParsedModel", "ParserError", "PARSERS", "get_parser", "parser_for_url"]
