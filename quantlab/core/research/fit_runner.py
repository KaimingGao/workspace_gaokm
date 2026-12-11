"""拟合 / 滚动验证子进程：父进程只轮询，训练在独立进程跑。

LightGBM 4.7 的 ``LGBM_DEFAULT_NUM_THREADS`` 是进程级全局量，同进程多线程
以不同 ``num_threads`` 调 train/predict 会改写它，触发 ``PushDataToMultiValBin``
越界（SIGSEGV）。把训练挪出 Web 进程后，Web 只做推理，崩溃也只影响任务槽。

父侧协议（``--spec`` JSON）::

    {
      "kind": "tau_lgb" | "roll-gate" | ...,
      "task": "method" | "roll_gate",
      "method": "run_tau_lgb_experiment",   # task=method
      "service": "pkg.module:Factory",      # task=method：由调用方注入的服务入口
      "commit_service": "pkg.module:commit_fn",  # 可选：研究落槽入口
      "params": {...},
      "commit": "oo_rank" | "tc_rank" | null,
      "note": "",
      "job_id": "abc123",
      "progress_path": ".../progress.json",
      "result_path": ".../result.json",
      "cancel_path": ".../cancel.flag",
      "log_path": ".../child.log"
    }

子进程入口：``python -m core.research.fit_runner --spec <spec.json>``。
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import subprocess
import sys
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

FIT_SUBPROCESS_ENV = "QUANTLAB_FIT_SUBPROCESS"
FIT_LGB_THREADS_ENV = "QUANTLAB_FIT_LGB_THREADS"
DEFAULT_FIT_LGB_THREADS = 4
_MAX_FIT_LGB_THREADS = 8

_TRUE = ("1", "true", "yes", "on")


def fit_subprocess_enabled() -> bool:
    """Web 启动时置 1；单测 / CLI 默认走线程路径。"""
    return str(os.environ.get(FIT_SUBPROCESS_ENV, "0")).strip().lower() in _TRUE


def fit_lgb_threads() -> int:
    """训练子进程的 LightGBM 线程数（进程内恒定）。"""
    raw = str(os.environ.get(FIT_LGB_THREADS_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_FIT_LGB_THREADS
    try:
        return max(1, min(_MAX_FIT_LGB_THREADS, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_FIT_LGB_THREADS


def _atomic_write(path: str, payload: Any) -> None:
    from core.io_atomic import atomic_write_json

    atomic_write_json(path, payload)


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        if not path or not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def fit_job_dir(kind: str, job_id: str) -> str:
    from core.paths import JOBS_DIR

    safe_kind = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(kind or "fit"))
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(job_id or "job"))
    return os.path.join(JOBS_DIR, "fit_jobs", f"{safe_kind}_{safe_id}")


def prepare_fit_job(
    kind: str,
    job_id: str,
    *,
    task: str = "method",
    method: Optional[str] = None,
    service: Optional[str] = None,
    commit_service: Optional[str] = None,
    params: Optional[Dict[str, Any]] = None,
    commit: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    """写 ``spec.json`` 并返回 spec；参数不可 JSON 序列化时抛 ``TypeError``。"""
    folder = fit_job_dir(kind, job_id)
    os.makedirs(folder, exist_ok=True)
    clean_params = dict(params or {})
    # 先验证可序列化；不可序列化由调用方回退到线程路径（勿用 default=str 掩盖）
    json.dumps(clean_params, ensure_ascii=False)
    spec: Dict[str, Any] = {
        "kind": str(kind or ""),
        "task": str(task or "method"),
        "method": str(method or ""),
        "service": str(service or ""),
        "commit_service": str(commit_service or ""),
        "params": clean_params,
        "commit": str(commit or ""),
        "note": str(note or ""),
        "job_id": str(job_id or ""),
        "progress_path": os.path.join(folder, "progress.json"),
        "result_path": os.path.join(folder, "result.json"),
        "cancel_path": os.path.join(folder, "cancel.flag"),
        "log_path": os.path.join(folder, "child.log"),
    }
    _atomic_write(os.path.join(folder, "spec.json"), spec)
    return spec


def child_env() -> Dict[str, str]:
    """训练子进程环境：LightGBM / BLAS / OpenMP 全部同一线程数。"""
    n = str(fit_lgb_threads())
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["KMP_DUPLICATE_LIB_OK"] = "TRUE"
    for key in (
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "HORIZON_LGB_NUM_THREADS",
    ):
        env[key] = n
    env[FIT_SUBPROCESS_ENV] = "0"
    return env


def spawn_fit_job(spec: Dict[str, Any]) -> subprocess.Popen:
    """拉起子进程；stdout/stderr 写 ``child.log``。"""
    from core.paths import ROOT_DIR

    folder = os.path.dirname(str(spec.get("result_path") or ""))
    spec_path = os.path.join(folder, "spec.json")
    log_path = str(spec.get("log_path") or os.path.join(folder, "child.log"))
    log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        banner = (
            f"==== fit child start {time.strftime('%Y-%m-%dT%H:%M:%S')} "
            f"kind={spec.get('kind')} job={spec.get('job_id')} "
            f"threads={fit_lgb_threads()} ====\n"
        )
        os.write(log_fd, banner.encode("utf-8", errors="replace"))
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "core.research.fit_runner", "--spec", spec_path],
            cwd=ROOT_DIR,
            stdout=log_fd,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=child_env(),
        )
    finally:
        try:
            os.close(log_fd)
        except OSError:
            pass
    return proc


def read_progress(spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return _read_json(str(spec.get("progress_path") or ""))


def read_result(spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return _read_json(str(spec.get("result_path") or ""))


def log_tail(spec: Dict[str, Any], *, limit: int = 4000) -> str:
    path = str(spec.get("log_path") or "")
    try:
        if not path or not os.path.isfile(path):
            return ""
        with open(path, "rb") as f:
            try:
                f.seek(-limit, os.SEEK_END)
            except OSError:
                pass
            data = f.read()
        return data.decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def request_cancel(spec: Dict[str, Any]) -> None:
    try:
        path = str(spec.get("cancel_path") or "")
        if path:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("cancel\n")
    except OSError:
        logger.debug("write cancel flag failed", exc_info=True)


def terminate_fit_job(proc: subprocess.Popen, *, grace: float = 5.0) -> None:
    """先 TERM，超时 KILL；子进程已在独立 session，不会带走父进程。"""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        pass
    deadline = time.time() + max(0.0, float(grace))
    while time.time() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def exit_error_text(spec: Dict[str, Any], returncode: Optional[int]) -> str:
    rc = int(returncode if returncode is not None else -1)
    if rc == -11:
        return (
            "拟合子进程发生段错误(SIGSEGV)，已隔离，Web 进程未受影响。"
            "请重试；若反复出现，检查 LightGBM/OpenMP 版本。"
        )
    tail = log_tail(spec, limit=1200)
    base = f"拟合子进程异常退出 code={rc}"
    return f"{base}\n{tail}" if tail else base


def cleanup_fit_job(spec: Dict[str, Any], *, keep_log: bool = False) -> None:
    """清理 spec/进度/结果；失败时默认保留 ``child.log``。"""
    paths = [
        str(spec.get("progress_path") or ""),
        str(spec.get("result_path") or ""),
        str(spec.get("cancel_path") or ""),
    ]
    if not keep_log:
        paths.append(str(spec.get("log_path") or ""))
    for path in paths:
        if not path:
            continue
        try:
            os.unlink(path)
        except OSError:
            pass
    folder = os.path.dirname(str(spec.get("result_path") or ""))
    if folder:
        try:
            os.unlink(os.path.join(folder, "spec.json"))
        except OSError:
            pass
        try:
            if not keep_log:
                os.rmdir(folder)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 子进程侧
# ---------------------------------------------------------------------------


def _json_safe(payload: Any) -> Any:
    try:
        from core.signal.score_display import json_safe

        return json_safe(payload)
    except Exception:  # noqa: BLE001
        return payload


def run_child(spec: Dict[str, Any]) -> int:
    os.environ[FIT_SUBPROCESS_ENV] = "0"
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    os.environ.setdefault("OMP_NUM_THREADS", str(fit_lgb_threads()))
    try:
        from core.paths import ROOT_DIR

        if ROOT_DIR not in sys.path:
            sys.path.insert(0, ROOT_DIR)
        from core.libomp_pin import pin_lightgbm_libomp

        pin_lightgbm_libomp(ROOT_DIR)
    except Exception:  # noqa: BLE001
        logger.debug("child libomp pin failed", exc_info=True)

    progress_path = str(spec.get("progress_path") or "")
    cancel_path = str(spec.get("cancel_path") or "")
    result_path = str(spec.get("result_path") or "")
    state = {"last_write": 0.0, "last_msg": ""}

    def progress_cb(cur: int = 0, tot: int = 0, msg: str = "") -> None:
        now = time.time()
        text = str(msg or "")
        if now - state["last_write"] < 0.5 and text == state["last_msg"]:
            return
        state["last_write"] = now
        state["last_msg"] = text
        try:
            _atomic_write(
                progress_path,
                {
                    "current": int(cur or 0),
                    "total": max(1, int(tot or 0)),
                    "message": text,
                    "updated_at": now,
                },
            )
        except OSError:
            logger.debug("write progress failed", exc_info=True)

    def job_alive() -> bool:
        return not (cancel_path and os.path.exists(cancel_path))

    try:
        result = _dispatch(spec, progress_cb=progress_cb, job_alive_cb=job_alive)
        if not isinstance(result, dict):
            result = {"success": False, "error": "拟合无返回"}
    except Exception as exc:  # noqa: BLE001
        logger.exception("fit child failed kind=%s", spec.get("kind"))
        result = {"success": False, "error": str(exc).strip() or "拟合失败"}
    try:
        _atomic_write(result_path, _json_safe(result))
    except Exception:  # noqa: BLE001
        logger.exception("write fit result failed path=%s", result_path)
        return 1
    return 0


def _resolve_entry(entry: str) -> Any:
    """解析 ``pkg.module:attr`` 形式的入口；由调用方通过 spec 注入。"""
    mod_path, _, attr = str(entry or "").partition(":")
    if not mod_path or not attr:
        raise ValueError(f"无效入口: {entry!r}（应为 pkg.module:attr）")
    target = getattr(importlib.import_module(mod_path), attr, None)
    if target is None:
        raise AttributeError(f"入口不存在: {entry}")
    return target


def _dispatch(spec: Dict[str, Any], *, progress_cb, job_alive_cb) -> Dict[str, Any]:
    task = str(spec.get("task") or "method").strip().lower()
    params = spec.get("params") if isinstance(spec.get("params"), dict) else {}
    job_id = str(spec.get("job_id") or "")
    if task == "roll_gate":
        from core.research.roll_gate import run_roll_gate

        return run_roll_gate(
            **params,
            progress_cb=progress_cb,
            persist=True,
            job_id=job_id or None,
        )
    method = str(spec.get("method") or "").strip()
    if not method:
        return {"success": False, "error": "spec.method 为空"}
    service = str(spec.get("service") or "").strip()
    if not service:
        return {"success": False, "error": "spec.service 为空"}
    svc = _resolve_entry(service)()
    fn = getattr(svc, method, None)
    if not callable(fn):
        return {"success": False, "error": f"未知拟合方法: {method}"}
    call_kw: Dict[str, Any] = {}
    try:
        import inspect

        sig = inspect.signature(fn).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.values())
        if "progress_cb" in sig or has_varkw:
            call_kw["progress_cb"] = progress_cb
        if "job_alive_cb" in sig or has_varkw:
            call_kw["job_alive_cb"] = job_alive_cb
    except (TypeError, ValueError):
        call_kw = {"progress_cb": progress_cb, "job_alive_cb": job_alive_cb}
    result = fn(**params, **call_kw)
    commit = str(spec.get("commit") or "").strip().lower()
    if commit and isinstance(result, dict) and result.get("success"):
        result = _commit_research(
            result,
            commit,
            note=str(spec.get("note") or ""),
            alive=job_alive_cb(),
            entry=str(spec.get("commit_service") or ""),
        )
    return result if isinstance(result, dict) else {"success": False, "error": "拟合无返回"}


def _commit_research(
    report: Dict[str, Any], commit: str, *, note: str, alive: bool, entry: str
) -> Dict[str, Any]:
    if commit == "oo_rank":
        from core.research.oo_rank_lambdarank import persist_oo_rank_model as persist_fn
    elif commit == "tc_rank":
        from core.research.tc_rank import persist_tc_rank_model as persist_fn
    else:
        return report
    commit_fn = _resolve_entry(entry)
    return commit_fn(report, persist_fn, note=note, alive=alive)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="QuantLab fit subprocess")
    parser.add_argument("--spec", required=True, help="spec.json 路径")
    args = parser.parse_args(argv)
    try:
        with open(args.spec, encoding="utf-8") as f:
            spec = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"read spec failed: {exc}", file=sys.stderr)
        return 2
    if not isinstance(spec, dict):
        print("spec must be a JSON object", file=sys.stderr)
        return 2
    return run_child(spec)


if __name__ == "__main__":
    raise SystemExit(main())
