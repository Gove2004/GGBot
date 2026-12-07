import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
CASES = Path(__file__).resolve().parent / "regression"
CASE_TIMEOUT_SEC = 120


def main() -> int:
    tests = sorted(CASES.glob("test_*.py"))
    if not tests:
        print(f"no tests under {CASES}")
        return 1
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    failed = 0
    for test in tests:
        try:
            result = subprocess.run(
                [sys.executable, str(test)],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=CASE_TIMEOUT_SEC,
            )
        except subprocess.TimeoutExpired:
            failed += 1
            print(f"FAIL {test.name} (timeout {CASE_TIMEOUT_SEC}s)")
            continue
        output = (result.stdout or "") + (result.stderr or "")
        # 只认退出码与显式 [FAIL]：预期的异常会被 logger.exception 打 Traceback 到 stderr，
        # 按子串判失败会误伤；卡死用例由 timeout 兜底。
        bad = result.returncode != 0 or "[FAIL]" in output
        if bad:
            failed += 1
            print(f"FAIL {test.name} (rc={result.returncode})")
            lines = output.rstrip().splitlines()
            for line in lines[-8:]:
                print(line)
        else:
            print(f"PASS {test.name}")
    print(f"PASS={len(tests) - failed} FAIL={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
