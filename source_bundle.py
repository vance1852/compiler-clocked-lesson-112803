"""读取随课程资料交换的源码及原始事件。"""

import argparse
import hashlib
import json
from pathlib import Path


def read_bundle(folder):
    """返回已核对原始字节的源码和输入。"""
    root = Path(folder)
    index = json.loads((root / "bundle.json").read_text(encoding="utf-8"))
    content = {}
    for filename in ("lesson.txt", "records.json"):
        raw = (root / filename).read_bytes()
        if hashlib.sha256(raw).hexdigest() != index["sha256"][filename]:
            raise ValueError(f"交接校验不一致 {filename}")
        content[filename] = raw.decode("utf-8")
    return content["lesson.txt"], json.loads(content["records.json"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", default="samples")
    parser.add_argument("--source", action="store_true", help="显示原始文本")
    args = parser.parse_args()
    source, records = read_bundle(args.directory)
    if args.source:
        print(source, end="")
    else:
        print(json.dumps({"源码行数": len(source.splitlines()), "输入项": sorted(records)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
