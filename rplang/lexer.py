"""词法分析：把源文本切成带位置的记号。

时间字面量形如 ``250 ms`` / ``1 s``，由两个记号组成（数字 + 单位），
在语法层组合。注释以 ``#`` 起到行尾。
"""

from .errors import CompileError

KEYWORDS = {
    "clock", "every", "ms", "phase",
    "signal", "on", "input", "sample", "hold", "delay", "window",
    "when", "if", "then", "else", "true", "false", "unknown",
    "and", "or", "not",
    "segment", "active", "score", "dwell", "match", "within",
    "pause", "freeze",
    # 注：时间单位 "s" 不列为关键字，避免与名为 s 的输入序列冲突；
    # 时间单位在解析器里按记号文本识别。
}

# 双字符操作符必须排在单字符之前匹配
_OPERATORS = [
    ("==", "EQ"), ("!=", "NE"), (">=", "GE"), ("<=", "LE"),
    ("->", "FBY"),
    ("+", "PLUS"), ("-", "MINUS"), ("*", "STAR"), ("/", "SLASH"),
    ("%", "PERCENT"), ("(", "LPAREN"), (")", "RPAREN"),
    (",", "COMMA"), ("=", "ASSIGN"), ("<", "LT"), (">", "GT"),
    (":", "COLON"),
]


class Token:
    __slots__ = ("kind", "value", "line", "column")

    def __init__(self, kind, value, line, column):
        self.kind = kind
        self.value = value
        self.line = line
        self.column = column

    def __repr__(self):
        return f"Token({self.kind!r}, {self.value!r}, {self.line}:{self.column})"


class Lexer:
    def __init__(self, text):
        self.text = text
        self.n = len(text)
        self.pos = 0
        self.line = 1
        self.col = 1

    def _peek(self, offset=0):
        p = self.pos + offset
        return self.text[p] if p < self.n else ""

    def _advance(self):
        ch = self.text[self.pos]
        self.pos += 1
        if ch == "\n":
            self.line += 1
            self.col = 1
        else:
            self.col += 1
        return ch

    def tokenize(self):
        tokens = []
        text = self.text
        while self.pos < self.n:
            ch = text[self.pos]
            if ch in " \t\r\n":
                self._advance()
                continue
            if ch == "#":
                while self.pos < self.n and text[self.pos] != "\n":
                    self._advance()
                continue
            start_line, start_col = self.line, self.col
            if ch.isdigit():
                num = self._read_number()
                tokens.append(Token("NUMBER", num, start_line, start_col))
                continue
            if ch.isalpha() or ch == "_":
                word = self._read_identifier()
                kind = word.upper() if word in KEYWORDS else "IDENT"
                tokens.append(Token(kind, word, start_line, start_col))
                continue
            matched = False
            for lexeme, kind in _OPERATORS:
                if text.startswith(lexeme, self.pos):
                    for _ in lexeme:
                        self._advance()
                    tokens.append(Token(kind, lexeme, start_line, start_col))
                    matched = True
                    break
            if matched:
                continue
            raise CompileError(f"无法识别的字符 {ch!r}", start_line, start_col,
                               self._line_text(start_line))
        tokens.append(Token("EOF", None, self.line, self.col))
        return tokens

    def _read_number(self):
        start = self.pos
        seen_dot = False
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch.isdigit():
                self._advance()
            elif ch == "." and not seen_dot:
                seen_dot = True
                self._advance()
            else:
                break
        return self.text[start:self.pos]

    def _read_identifier(self):
        start = self.pos
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch.isalnum() or ch == "_":
                self._advance()
            else:
                break
        return self.text[start:self.pos]

    def _line_text(self, line_no):
        lines = self.text.splitlines()
        if 1 <= line_no <= len(lines):
            return lines[line_no - 1]
        return None
