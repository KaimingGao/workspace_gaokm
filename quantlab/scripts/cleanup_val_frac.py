#!/usr/bin/env python3
"""扫描并清理存量已下线的 val_frac 字段。

背景：Arm·T 的 val 切分已下线（选权/早停统一看 train loss），`val_frac` 参数从代码中
移除。但历史落盘的 JSON 产物（fit_params / 权重 meta / cli 字符串等）里仍残留该字段，
本脚本负责把它们物理清除。

行为：
  * 默认 **dry-run**：只扫描 + 报告，不改写任何文件。
  * `--apply`：执行清理；每个被改写的文件先复制一份 `<file>.bak-valfrac` 备份。
  * `--include-logs`：额外清洗历史 `.log` 文本行里的 `val_frac=...` / `--val-frac ...`
    （默认关闭——历史日志是不可变审计记录，新日志已不会再打印该字段）。
  * `--restore`：把所有 `<file>.bak-valfrac` 还原回原文件并删除备份（回滚）。
  * `--root DIR`：追加扫描根目录（可重复）；默认扫 YHAT_L/T/R/HT 目录与 STORE_DIR，
    自动遵循 QUANTLAB_* 环境变量覆盖。

JSON 清理策略（保留项目序列化风格 ensure_ascii=False, indent=2）：
  1. 递归删除任意层级名为 `val_frac` 的字典键；
  2. 任意字符串值中 scrub 掉 `--val-frac <num>` / `--val-frac=<num>` token；
  3. 仅当确实有变更才写回（原子替换），无变更不动文件、不建备份。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from typing import Any, Dict, List, Tuple

# 确保能 import 项目 core（从任意工作目录运行）
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from core import paths as _paths  # noqa: E402

VAL_KEY = "val_frac"
BAK_SUFFIX = ".bak-valfrac"
TMP_SUFFIX = ".tmp"

# 匹配 CLI 字符串里的 `--val-frac 0.1` 或 `--val-frac=0.1`（含科学计数法）
_CLI_TOKEN_RE = re.compile(r"--val-frac(?:=|\s+)-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
# 匹配文本/字符串里的 `val_frac = 0.1` 形式
_EQ_TOKEN_RE = re.compile(r"val_frac\s*=\s*-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_SPACE_RE = re.compile(r" {2,}")

JSON_EXTS = {".json"}
LOG_EXTS = {".log"}
SKIP_SUFFIXES = (BAK_SUFFIX, TMP_SUFFIX, ".lock")
SKIP_NAMES = {".DS_Store"}
MAX_FILE_BYTES = 50 * 1024 * 1024  # 50MB 上限，跳过超大文件


def _default_roots() -> List[str]:
    roots = [
        getattr(_paths, "YHAT_L_DIR", None),
        getattr(_paths, "YHAT_T_DIR", None),
        getattr(_paths, "YHAT_R_DIR", None),
        getattr(_paths, "YHAT_HT_DIR", None),
        getattr(_paths, "STORE_DIR", None),
    ]
    return [r for r in roots if r and os.path.isdir(r)]


def _iter_files(roots: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if name in SKIP_NAMES:
                    continue
                if any(name.endswith(suf) for suf in SKIP_SUFFIXES):
                    continue
                full = os.path.join(dirpath, name)
                if full in seen:
                    continue
                seen.add(full)
                try:
                    if os.path.getsize(full) > MAX_FILE_BYTES:
                        continue
                except OSError:
                    continue
                out.append(full)
    return out


def _scrub_string(s: str) -> Tuple[str, int]:
    """从字符串中移除 val_frac token，返回 (新串, 移除次数)。"""
    n = 0
    s2, k = _CLI_TOKEN_RE.subn("", s)
    n += k
    s2, k = _EQ_TOKEN_RE.subn("", s2)
    n += k
    if n:
        s2 = _SPACE_RE.sub(" ", s2)
    return s2, n


def _clean_node(o: Any, stats: Dict[str, int]) -> None:
    """就地递归清理：删 val_frac 键 + scrub 字符串值。"""
    if isinstance(o, dict):
        for k in list(o.keys()):
            if k == VAL_KEY:
                del o[k]
                stats["keys"] += 1
                continue
            v = o[k]
            if isinstance(v, str):
                nv, n = _scrub_string(v)
                if n:
                    o[k] = nv
                    stats["str_tokens"] += n
            else:
                _clean_node(v, stats)
    elif isinstance(o, list):
        for i in range(len(o)):
            v = o[i]
            if isinstance(v, str):
                nv, n = _scrub_string(v)
                if n:
                    o[i] = nv
                    stats["str_tokens"] += n
            else:
                _clean_node(v, stats)


def _dump_json(path: str, payload: Any) -> None:
    """与项目 _write_json 保持一致的序列化风格。"""
    tmp = path + TMP_SUFFIX
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _backup(path: str) -> None:
    bak = path + BAK_SUFFIX
    if os.path.exists(bak):
        return  # 已存在原始备份，不覆盖
    shutil.copy2(path, bak)


def process_json(path: str, apply_: bool) -> Dict[str, int]:
    stats = {"keys": 0, "str_tokens": 0}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        print(f"  [skip] {path}: json 解析失败 ({e.__class__.__name__})")
        return stats
    if not isinstance(data, (dict, list)):
        return stats
    _clean_node(data, stats)
    if stats["keys"] == 0 and stats["str_tokens"] == 0:
        return stats
    if apply_:
        _backup(path)
        _dump_json(path, data)
    return stats


def process_text(path: str, apply_: bool) -> Dict[str, int]:
    stats = {"lines": 0, "tokens": 0}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError as e:
        print(f"  [skip] {path}: 读取失败 ({e.__class__.__name__})")
        return stats
    changed_idx: List[int] = []
    for i, line in enumerate(lines):
        if VAL_KEY not in line and "val-frac" not in line:
            continue
        new_line, n = _scrub_string(line)
        if n:
            lines[i] = new_line
            stats["tokens"] += n
            stats["lines"] += 1
            changed_idx.append(i)
    if not changed_idx:
        return stats
    if apply_:
        _backup(path)
        tmp = path + TMP_SUFFIX
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(lines)
        os.replace(tmp, path)
    return stats


def restore_baks(roots: List[str]) -> int:
    n = 0
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, _d, filenames in os.walk(root):
            for name in filenames:
                if not name.endswith(BAK_SUFFIX):
                    continue
                bak = os.path.join(dirpath, name)
                orig = bak[: -len(BAK_SUFFIX)]
                shutil.copy2(bak, orig)
                os.remove(bak)
                n += 1
                print(f"  [restore] {orig}")
    return n


def main() -> int:
    ap = argparse.ArgumentParser(
        description="扫描并清理存量 val_frac 字段（默认 dry-run）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--apply", action="store_true", help="实际执行清理（默认仅 dry-run 报告）")
    ap.add_argument(
        "--include-logs",
        action="store_true",
        help="同时清洗历史 .log 文本行（默认不碰日志）",
    )
    ap.add_argument("--restore", action="store_true", help="从 .bak-valfrac 还原并删除备份（回滚）")
    ap.add_argument("--root", action="append", default=[], help="追加扫描根目录（可重复）")
    args = ap.parse_args()

    roots = _default_roots()
    roots.extend(os.path.abspath(r) for r in args.root)
    roots = list(dict.fromkeys(r for r in roots if r))

    if args.restore:
        print(f"[restore] 回滚 {len(roots)} 个根目录下的 *{BAK_SUFFIX}")
        n = restore_baks(roots)
        print(f"[restore] 完成，共还原 {n} 个文件")
        return 0

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"[{mode}] 扫描根目录：")
    for r in roots:
        print(f"    - {r}")
    if not args.apply:
        print("[DRY-RUN] 未指定 --apply，不会改写任何文件。")
    if not args.include_logs:
        print("[info] .log 文件仅报告不清洗（加 --include-logs 才清洗）。")

    files = _iter_files(roots)
    print(f"[{mode}] 待检文件数：{len(files)}")

    json_touched = 0
    log_touched = 0
    total_keys = 0
    total_tokens = 0
    total_log_lines = 0
    log_files_reported = 0

    for path in sorted(files):
        ext = os.path.splitext(path)[1].lower()
        rel = os.path.relpath(path, _PROJECT_ROOT)
        if ext in JSON_EXTS:
            st = process_json(path, args.apply)
            if st["keys"] or st["str_tokens"]:
                json_touched += 1
                total_keys += st["keys"]
                total_tokens += st["str_tokens"]
                tag = "applied" if args.apply else "dry-run"
                print(f"  [{tag}] json  {rel}  删键={st['keys']}  scrub字符串={st['str_tokens']}")
        elif ext in LOG_EXTS:
            # 始终统计（含 dry-run），仅在 --include-logs 时改写
            st = process_text(path, args.apply and args.include_logs)
            if st["lines"]:
                log_files_reported += 1
                total_log_lines += st["lines"]
                if args.include_logs:
                    log_touched += 1
                    tag = "applied" if args.apply else "dry-run"
                    print(f"  [{tag}] log   {rel}  改行数={st['lines']}")
                else:
                    print(f"  [report] log   {rel}  命中行={st['lines']}（未改写，加 --include-logs 清洗）")

    print("=" * 60)
    print(f"[{mode}] 汇总：")
    print(f"    JSON 文件命中 : {json_touched}  （删除 val_frac 键 {total_keys} 处，scrub 字符串 token {total_tokens} 处）")
    if args.include_logs:
        print(f"    LOG  文件清洗 : {log_touched}  （改动 {total_log_lines} 行）")
    else:
        print(f"    LOG  文件命中 : {log_files_reported}  （共 {total_log_lines} 行，未改写）")
    if args.apply:
        print(f"    备份文件      : 每个改写文件已生成 *{BAK_SUFFIX}（可用 --restore 回滚）")
    else:
        print("    提示          : 确认无误后加 --apply 执行；日志另加 --include-logs。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
