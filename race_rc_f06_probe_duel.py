#!/usr/bin/env python3
"""根目录入口：resincast-06 并发双请求决斗脚本。

完整实现位于 scripts/race_rc_f06_probe_duel.py，本文件仅为题面裸文件名
`race_rc_f06_probe_duel.py` 提供等价入口，便于在仓库根目录直接运行：

    python race_rc_f06_probe_duel.py --mode inproc
    python race_rc_f06_probe_duel.py --mode http --base-url http://127.0.0.1:13711
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))

from race_rc_f06_probe_duel import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
