"""每一次真正执行的修改都追加一行日志。"""

from __future__ import annotations

import datetime
import json
from typing import Any

from . import config


def record(service: str, what: str, **details: Any) -> None:
    path = config.change_log_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = {
        "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "service": service,
        "what": what,
        **details,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
