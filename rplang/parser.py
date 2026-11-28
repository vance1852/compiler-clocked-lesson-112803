"""递归下降语法分析。

语法摘要（详见 README）::

    program   := (clock_decl | input_decl | signal_decl
                 | segment_decl | freeze_decl)*
    clock_decl := 'clock' IDENT 'every' NUMBER ('ms'|'s') 'phase' NUMBER time_unit?
    expr      := fby
    fby       := or_expr ('->' or_expr)?
    or_expr   := and_expr ('or' and_expr)*
    and_expr  := not_expr ('and' not_expr)*
    not_expr  := 'not' not_expr | compare
    compare   := add (('=='|'!='|'<'|'<='|'>'|'>=') add)*
    add       := mul (('+'|'-') mul)*
    mul       := postfix (('*'|'/'|'%') postfix)*
    postfix   := primary ('when' IDENT | ('hold' ...))?
    primary   := NUMBER | 'true'|'false'|'unknown' | IDENT
               | IDENT '(' args ')' | '(' expr ')'
               | 'if' expr 'then' expr 'else' expr
               | 'hold' primary | 'delay' '(' expr ',' expr ')'
               | 'window' '(' expr ',' NUMBER ')'
"""

from . import astnodes as ast
from .errors import CompileError
from .lexer import Lexer, Token

_TIME_MS = {"ms": 1, "s": 1000}


class Parser:
    def __init__(self, text, source_path=None):
        self.tokens = Lexer(text).tokenize()
        self.i = 0
        self.text = text
        self.source_path = source_path
        self._signal_names = set()

    # ---------- 记号辅助 ----------

    @property
    def cur(self) -> Token:
        return self.tokens[self.i]

    def _line_text(self, line):
        lines = self.text.splitlines()
        return lines[line - 1] if 1 <= line <= len(lines) else None

    def advance(self):
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def check(self, kind):
        return self.cur.kind == kind

    def accept(self, kind):
        if self.check(kind):
            return self.advance()
        return None

    def _expect_word(self, word, what):
        tok = self.cur
        if tok.kind == "IDENT" and tok.value == word:
            return self.advance()
        if tok.kind == word.upper():
            return self.advance()
        shown = tok.value if tok.value is not None else tok.kind
        raise CompileError(f"期望 {what}，但遇到 {shown!r}",
                           tok.line, tok.column, self._line_text(tok.line))

    def expect(self, kind, what=None):
        if not self.check(kind):
            tok = self.cur
            label = what or kind
            shown = tok.value if tok.value is not None else tok.kind
            raise CompileError(f"期望 {label}，但遇到 {shown!r}",
                               tok.line, tok.column, self._line_text(tok.line))
        return self.advance()

    # ---------- 入口 ----------

    def parse_program(self):
        prog = ast.Program(source_text=self.text, source_path=self.source_path)
        while not self.check("EOF"):
            if self.check("CLOCK"):
                prog.clocks.append(self._parse_clock())
            elif self.check("SIGNAL"):
                prog.signals.append(self._parse_signal())
            elif self.check("ON"):
                prog.freezes.append(self._parse_freeze())
            elif self.check("SEGMENT"):
                prog.segments.append(self._parse_segment())
            elif self.check("SCORE"):
                prog.scores.append(self._parse_score())
            else:
                # 顶层 input 声明：signal x on c = input series
                tok = self.cur
                raise CompileError(f"期望 clock/signal/segment/on 声明，遇到 {tok.value!r}",
                                   tok.line, tok.column, self._line_text(tok.line))
        return prog

    def _parse_time_ms(self):
        num_tok = self.expect("NUMBER", "时间数值")
        unit_tok = self.cur
        if unit_tok.kind == "MS" or (unit_tok.kind == "IDENT"
                                     and unit_tok.value in ("ms", "s")):
            self.advance()
            unit = unit_tok.value
        else:
            # 缺省按毫秒
            unit = "ms"
        value = float(num_tok.value)
        if value != int(value):
            raise CompileError("周期与相位须为整数毫秒", num_tok.line, num_tok.column,
                               self._line_text(num_tok.line))
        return int(value) * _TIME_MS[unit]

    def _parse_clock(self):
        kw = self.expect("CLOCK")
        name_tok = self.expect("IDENT", "时钟名")
        self.expect("EVERY")
        period = self._parse_time_ms()
        if period <= 0:
            raise CompileError("时钟周期必须为正", kw.line, kw.column,
                               self._line_text(kw.line))
        self.expect("PHASE")
        phase = self._parse_time_ms()
        return ast.ClockDecl(line=kw.line, column=kw.column,
                             name=name_tok.value, period=period, phase=phase)

    def _parse_signal_tail(self, kw_line, kw_col):
        name_tok = self.expect("IDENT", "信号名")
        self.expect("ON")
        clock_tok = self.expect("IDENT", "时钟名")
        self.expect("ASSIGN")
        expr = self.parse_expr()
        return ast.SignalDecl(line=kw_line, column=kw_col, name=name_tok.value,
                              clock=clock_tok.value, expr=expr)

    def _parse_signal(self):
        kw = self.expect("SIGNAL")
        return self._parse_signal_tail(kw.line, kw.column)

    def _parse_freeze(self):
        kw = self.expect("ON")
        self.expect("PAUSE")
        self.expect("FREEZE")
        clock_tok = self.expect("IDENT", "时钟名")
        return ast.FreezeDecl(line=kw.line, column=kw.column, clock=clock_tok.value)

    def _parse_segment(self):
        kw = self.expect("SEGMENT")
        name_tok = self.expect("IDENT", "课段名")
        self.expect("ON")
        clock_tok = self.expect("IDENT", "时钟名")
        self.expect("ACTIVE")
        start = self._parse_time_ms()
        end = None
        if self.accept("COLON"):
            end = self._parse_time_ms()
        seg = ast.SegmentDecl(line=kw.line, column=kw.column,
                              name=name_tok.value,
                              clock=clock_tok.value, start=start, end=end)
        while self.check("SIGNAL") or self.check("SCORE"):
            if self.check("SIGNAL"):
                self.advance()
                seg.signals.append(self._parse_signal_tail(kw.line, kw.column))
            else:
                seg.score = self._parse_score()
        return seg

    def _parse_score(self):
        kw = self.expect("SCORE")
        kind_tok = self.cur
        if kind_tok.kind == "DWELL":
            self.advance()
            rule = ast.ScoreRule(line=kw.line, column=kw.column, kind="dwell")
            rule.cue = self.expect("IDENT", "示范信号名").value
            if self.check("ON"):
                self.advance()
                rule.clock = self.expect("IDENT", "时钟名").value
            # 可选：with response、over 阈值、for N ticks
            if self.check("IDENT") and self.cur.value == "with":
                self.advance()
                rule.response = self.expect("IDENT", "响应信号名").value
            if self.check("IDENT") and self.cur.value == "over":
                self.advance()
                rule.threshold = float(self.expect("NUMBER", "阈值").value)
            self._maybe_ticks(rule)
            return rule
        if kind_tok.kind == "MATCH":
            self.advance()
            rule = ast.ScoreRule(line=kw.line, column=kw.column, kind="match")
            rule.cue = self.expect("IDENT", "示范信号名").value
            self._expect_word("with", "WITH")
            rule.response = self.expect("IDENT", "响应信号名").value
            if self.check("ON"):
                self.advance()
                rule.clock = self.expect("IDENT", "时钟名").value
            if self.check("WITHIN"):
                self.advance()
                rule.within = self._parse_time_ms()
            return rule
        raise CompileError("score 后须为 dwell 或 match", kind_tok.line,
                           kind_tok.column, self._line_text(kind_tok.line))

    def _maybe_ticks(self, rule):
        if self.check("IDENT") and self.cur.value == "for":
            self.advance()
            tok = self.expect("NUMBER", "拍数")
            rule.min_ticks = int(float(tok.value))
            nxt = self.cur
            if nxt.kind == "IDENT" and nxt.value in ("tick", "ticks"):
                self.advance()

    # ---------- 表达式（优先级爬升） ----------

    def parse_expr(self):
        return self._parse_fby()

    def _parse_fby(self):
        left = self._parse_or()
        if self.accept("FBY"):
            right = self._parse_or()
            return ast.Fby(line=left.line, column=left.column, init=left, rest=right)
        return left

    def _parse_or(self):
        left = self._parse_and()
        while self.check("OR"):
            tok = self.advance()
            right = self._parse_and()
            left = ast.BinOp(line=tok.line, column=tok.column, op="or",
                             left=left, right=right)
        return left

    def _parse_and(self):
        left = self._parse_not()
        while self.check("AND"):
            tok = self.advance()
            right = self._parse_not()
            left = ast.BinOp(line=tok.line, column=tok.column, op="and",
                             left=left, right=right)
        return left

    def _parse_not(self):
        if self.check("NOT"):
            tok = self.advance()
            return ast.UnaryOp(line=tok.line, column=tok.column, op="not",
                               operand=self._parse_not())
        return self._parse_compare()

    _CMP = {"EQ": "==", "NE": "!=", "LT": "<", "LE": "<=", "GT": ">", "GE": ">="}

    def _parse_compare(self):
        left = self._parse_add()
        while self.cur.kind in self._CMP:
            tok = self.advance()
            right = self._parse_add()
            left = ast.BinOp(line=tok.line, column=tok.column,
                             op=self._CMP[tok.kind], left=left, right=right)
        return left

    def _parse_add(self):
        left = self._parse_mul()
        while self.cur.kind in ("PLUS", "MINUS"):
            tok = self.advance()
            right = self._parse_mul()
            left = ast.BinOp(line=tok.line, column=tok.column,
                             op=tok.value, left=left, right=right)
        return left

    def _parse_mul(self):
        left = self._parse_postfix()
        while self.cur.kind in ("STAR", "SLASH", "PERCENT"):
            tok = self.advance()
            right = self._parse_postfix()
            left = ast.BinOp(line=tok.line, column=tok.column,
                             op=tok.value, left=left, right=right)
        return left

    def _parse_postfix(self):
        node = self._parse_primary()
        while self.check("WHEN"):
            tok = self.advance()
            clock_tok = self.expect("IDENT", "目标时钟名")
            node = ast.SampleWhen(line=tok.line, column=tok.column,
                                  expr=node, target_clock=clock_tok.value)
        return node

    def _parse_primary(self):
        tok = self.cur
        if tok.kind == "NUMBER":
            self.advance()
            return ast.NumberLit(line=tok.line, column=tok.column,
                                 value=float(tok.value))
        if tok.kind in ("TRUE", "FALSE"):
            self.advance()
            return ast.BoolLit(line=tok.line, column=tok.column,
                               value=(tok.kind == "TRUE"))
        if tok.kind == "UNKNOWN":
            self.advance()
            return ast.UnknownLit(line=tok.line, column=tok.column)
        if tok.kind == "LPAREN":
            self.advance()
            node = self.parse_expr()
            self.expect("RPAREN")
            return node
        if tok.kind == "IF":
            self.advance()
            cond = self.parse_expr()
            self.expect("THEN")
            then_e = self.parse_expr()
            self.expect("ELSE")
            else_e = self.parse_expr()
            return ast.IfExpr(line=tok.line, column=tok.column,
                              cond=cond, then_expr=then_e, else_expr=else_e)
        if tok.kind == "HOLD" or tok.kind == "SAMPLE":
            self.advance()
            # sample hold x：sample 后再跟 hold
            if tok.kind == "SAMPLE" and self.accept("HOLD") is None:
                # 单独的 sample 视为下采样前缀，需配合 when，这里不单独支持
                raise CompileError("sample 须与 hold 连用或使用 when 子句",
                                   tok.line, tok.column, self._line_text(tok.line))
            inner = self._parse_postfix()
            return ast.HoldExpr(line=tok.line, column=tok.column, expr=inner)
        if tok.kind == "DELAY":
            self.advance()
            return self._parse_delay(tok)
        if tok.kind == "WINDOW":
            self.advance()
            return self._parse_window(tok)
        if tok.kind == "INPUT":
            self.advance()
            series_tok = self.expect("IDENT", "输入序列名")
            return ast.Call(line=tok.line, column=tok.column, name="input",
                            args=[ast.VarRef(line=series_tok.line,
                                             column=series_tok.column,
                                             name=series_tok.value)])
        if tok.kind == "IDENT":
            self.advance()
            if self.check("LPAREN"):
                return self._parse_call(tok)
            return ast.VarRef(line=tok.line, column=tok.column, name=tok.value)
        shown = tok.value if tok.value is not None else tok.kind
        raise CompileError(f"无法解析的表达式记号 {shown!r}",
                           tok.line, tok.column, self._line_text(tok.line))

    def _parse_delay(self, tok):
        self.expect("LPAREN")
        expr = self.parse_expr()
        self.expect("COMMA")
        init = self.parse_expr()
        self.expect("RPAREN")
        return ast.Delay(line=tok.line, column=tok.column, expr=expr, init=init)

    def _parse_window(self, tok):
        self.expect("LPAREN")
        expr = self.parse_expr()
        self.expect("COMMA")
        size_tok = self.expect("NUMBER", "窗口容量")
        size = int(float(size_tok.value))
        if size < 1:
            raise CompileError("window 容量至少为 1", size_tok.line, size_tok.column,
                               self._line_text(size_tok.line))
        self.expect("RPAREN")
        return ast.WindowExpr(line=tok.line, column=tok.column, expr=expr, size=size)

    def _parse_call(self, name_tok):
        self.expect("LPAREN")
        args = []
        if not self.check("RPAREN"):
            args.append(self.parse_expr())
            while self.accept("COMMA"):
                args.append(self.parse_expr())
        self.expect("RPAREN")
        return ast.Call(line=name_tok.line, column=name_tok.column,
                        name=name_tok.value, args=args)


def parse_source(text, source_path=None):
    """解析源码；input 声明在语义分析阶段识别。"""
    parser = Parser(text, source_path)
    prog = parser.parse_program()
    # 把 input 形态的信号挪到 inputs 列表
    moved = []
    for sig in prog.signals:
        inner = sig.expr
        if isinstance(inner, ast.Call) and inner.name == "input":
            if not inner.args or not isinstance(inner.args[0], ast.VarRef):
                raise CompileError("input 须指定一个输入序列名",
                                   inner.line, inner.column,
                                   parser._line_text(inner.line))
            series = inner.args[0].name
            moved.append(ast.InputDecl(line=sig.line, column=sig.column,
                                       name=sig.name, clock=sig.clock,
                                       series=series))
    if moved:
        prog.inputs.extend(moved)
        prog.signals = [s for s in prog.signals
                        if not (isinstance(s.expr, ast.Call)
                                and s.expr.name == "input")]
    return prog
