"""离线教学回放语言（replay language）。

只依赖 Python 标准库，处理教学演练与合成轨迹：
多时钟确定性编译、代数环检查、有限历史终端、暂停/恢复与复课评分。
"""

__all__ = ["errors", "lexer", "astnodes", "parser", "clocks", "analyze",
           "engine", "terminal", "scoring", "records", "config", "cli"]
__version__ = "1.0.0"
