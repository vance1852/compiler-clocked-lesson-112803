"""编译期与运行期错误类型。

所有错误都带可读的中文信息；编译错误额外携带源位置，便于指出
跨时钟引用等问题的源头。
"""


class RplError(Exception):
    """所有本包错误的基类。"""


class CompileError(RplError):
    """词法、语法或语义检查失败。

    location 为 ``(行号, 列号)``（均从 1 起），line_text 为出错源码行。
    """

    def __init__(self, message, line=None, column=None, line_text=None):
        self.message = message
        self.line = line
        self.column = column
        self.line_text = line_text
        super().__init__(self.format())

    def format(self):
        head = self.message
        if self.line is not None:
            head = f"{self.message}（源文件第 {self.line} 行第 {self.column} 列）"
        return head


class SemanticError(CompileError):
    """语义分析错误（时钟、代数环、容量等）。"""


class RuntimeRplError(RplError):
    """执行期错误（资料缺失、快照不兼容等）。"""
