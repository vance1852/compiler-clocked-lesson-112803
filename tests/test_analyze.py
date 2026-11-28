"""词法、语法与语义分析测试：跨时钟约定、代数环、不可达分支。"""

import unittest

from rplang.analyze import Analyzer
from rplang.errors import SemanticError
from rplang.parser import parse_source


def compile_text(text, horizon=4000):
    return Analyzer(parse_source(text), horizon).analyze()


class ParserTests(unittest.TestCase):
    def test_parses_clocks_and_signals(self):
        prog = parse_source(
            "clock a every 250 ms phase 0\n"
            "clock b every 1 s phase 250\n"
            "signal x on a = input mat\n"
            "signal y on b = sample hold x\n")
        self.assertEqual([c.name for c in prog.clocks], ["a", "b"])
        self.assertEqual(prog.inputs[0].series, "mat")
        self.assertEqual(len(prog.signals), 1)

    def test_fby_and_delay(self):
        prog = parse_source(
            "clock c every 100 ms phase 0\n"
            "signal x on c = input s\n"
            "signal acc on c = 0 -> acc + x\n"
            "signal d on c = delay(x, 0)\n")
        # x 是输入，归入 inputs；acc 与 d 是普通信号
        self.assertEqual(len(prog.inputs), 1)
        self.assertEqual(len(prog.signals), 2)


class SemanticTests(unittest.TestCase):
    def _base(self):
        return ("clock fast every 250 ms phase 0\n"
                "clock slow every 1000 ms phase 0\n"
                "signal raw on fast = input mat\n")

    def test_direct_cross_clock_ref_rejected_with_location(self):
        text = self._base() + "signal bad on slow = raw\n"
        with self.assertRaises(SemanticError) as ctx:
            compile_text(text)
        self.assertIn("跨时钟", ctx.exception.message)
        self.assertIsNotNone(ctx.exception.line)

    def test_hold_requires_integer_multiple(self):
        text = ("clock fast every 300 ms phase 0\n"
                "clock slow every 1000 ms phase 0\n"
                "signal raw on fast = input mat\n"
                "signal h on slow = hold raw\n")
        with self.assertRaisesRegex(SemanticError, "重采样约定"):
            compile_text(text)

    def test_when_meets_convention(self):
        text = self._base() + "signal s on slow = raw when slow\n"
        compiled = compile_text(text)
        self.assertIn("s", compiled.eval_order["slow"])

    def test_algebraic_loop_detected(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal a on c = b + 1\n"
                "signal b on c = a + 1\n")
        with self.assertRaisesRegex(SemanticError, "代数环"):
            compile_text(text)

    def test_delay_breaks_loop(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal x on c = input s\n"
                "signal a on c = delay(a, 0) + x\n")
        compiled = compile_text(text)
        self.assertEqual(compiled.eval_order["c"], ["a"])

    def test_fby_breaks_loop(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal x on c = input s\n"
                "signal a on c = 0 -> a + x\n")
        compiled = compile_text(text)
        self.assertEqual(compiled.eval_order["c"], ["a"])

    def test_loop_analysis_uses_meetable_ticks_only(self):
        # 两时钟周期比 2:1 但相位使它们在 horizon 内不相遇：
        # 跨时钟即时边不参与环判定，不报代数环（但直接引用会先被拦），
        # 这里改用 when 不相遇场景验证告警/错误路径。
        text = ("clock fast every 500 ms phase 0\n"
                "clock slow every 1000 ms phase 750\n"
                "signal raw on fast = input mat\n"
                "signal h on slow = hold raw\n")
        compiled = compile_text(text, horizon=3000)
        self.assertTrue(any("不相遇" in w for w in compiled.warnings))

    def test_unreachable_display_branch_warns_not_rejects(self):
        text = ("clock screen every 1000 ms phase 0\n"
                "signal x on screen = input mat\n"
                "segment late on screen active 5000:9000\n"
                "  signal y on screen = x + 1\n")
        compiled = compile_text(text, horizon=4000)
        self.assertTrue(any("不可达" in w for w in compiled.warnings))
        # 整课仍然编译成功
        self.assertIn("screen", compiled.clocks)

    def test_unknown_clock_rejected(self):
        text = "signal x on ghost = 1\n"
        with self.assertRaises(SemanticError):
            compile_text(text)

    def test_duplicate_signal_rejected(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal x on c = 1\n"
                "signal x on c = 2\n")
        with self.assertRaises(SemanticError):
            compile_text(text)


if __name__ == "__main__":
    unittest.main()
