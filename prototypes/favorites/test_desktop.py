"""Run the demo UI tests only on a private Windows desktop; never switch to it."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4


def isolated():
    if sys.platform != "win32":
        return False
    import win32api
    import win32service as ws

    expected = os.environ.get("SUIBILI_QA_DESKTOP", "")
    own = ws.GetThreadDesktop(win32api.GetCurrentThreadId())
    return (
        expected.startswith("SuiBiliTest_")
        and ws.GetUserObjectInformation(own, ws.UOI_NAME) == expected
    )


def main():
    import win32api
    import win32con
    import win32event
    import win32process
    import win32service as ws

    root = Path(__file__).resolve().parent
    if sys.argv[1:2] == ["--worker"]:
        if not isolated():
            raise RuntimeError("Incorrect desktop; no windows created")
        import pytest

        with Path(os.environ["SUIBILI_QA_LOG"]).open("w", encoding="utf8") as log:
            sys.stdout = sys.stderr = log
            print("Verified isolated desktop:", os.environ["SUIBILI_QA_DESKTOP"], flush=True)
            tests = [str(root / "test_window.py")]
            if "--preview-only" in sys.argv:
                tests = ["-s", str(root / "test_preview.py")]
            elif "--approval-only" in sys.argv:
                tests = ["-s", str(root / "test_approval.py") + "::test_local_only_approval"]
            elif "--folder-delete-only" in sys.argv:
                tests = ["-s", str(root / "test_approval.py") + "::test_folder_actions[delete]"]
            elif "--folder-rename-only" in sys.argv:
                tests = ["-s", str(root / "test_approval.py") + "::test_folder_actions[rename]"]
            elif "--tabs-only" in sys.argv:
                tests = ["-s", str(root / "test_approval.py") + "::test_folder_actions[tabs]"]
            elif "--mixed-only" in sys.argv:
                tests = ["-s", str(root / "test_approval.py") + "::test_mixed_drag_in_readonly"]
            elif "--shortcuts-only" in sys.argv:
                tests[0] += "::test_shortcut_entry"
            elif "--interaction-only" in sys.argv:
                tests[0] += "::test_real_reviewer_after_stdio_exit"
            else:
                tests.extend([str(root / "test_demo.py"), str(root / "test_review.py")])
            code = pytest.main(["-q", "--tb=short", *tests])
            print("EXIT", int(code))
            sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
            return int(code)
    name = "SuiBiliTest_" + uuid4().hex
    log = root.parents[1] / ".evidence" / (name + ".log")
    log.parent.mkdir(exist_ok=True)
    perms = (
        win32con.DESKTOP_READOBJECTS
        | win32con.DESKTOP_WRITEOBJECTS
        | win32con.DESKTOP_CREATEMENU
        | win32con.DESKTOP_CREATEWINDOW
        | win32con.DESKTOP_ENUMERATE
    )
    desk = ws.CreateDesktop(name, 0, perms, None)
    try:
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = name
        args = [sys.executable, "-B", str(Path(__file__).resolve()), "--worker"]
        for flag in (
            "--interaction-only",
            "--preview-only",
            "--approval-only",
            "--folder-delete-only",
            "--folder-rename-only",
            "--tabs-only",
            "--mixed-only",
            "--sampled",
            "--shortcuts-only",
        ):
            if flag in sys.argv:
                args.append(flag)
        cmd = subprocess.list2cmdline(args)
        process, thread, _, _ = win32process.CreateProcess(
            sys.executable,
            cmd,
            None,
            None,
            False,
            subprocess.CREATE_NO_WINDOW,
            dict(os.environ, SUIBILI_QA_DESKTOP=name, SUIBILI_QA_LOG=str(log)),
            str(root.parents[1]),
            startup,
        )
        thread.Close()
        try:
            if win32event.WaitForSingleObject(process, 65000) != win32event.WAIT_OBJECT_0:
                win32api.TerminateProcess(process, 1)
                raise TimeoutError("Desktop test timed out")
            code = win32process.GetExitCodeProcess(process)
            if log.exists():
                print(log.read_text("utf8"))
            return code
        finally:
            process.Close()
    finally:
        desk.CloseDesktop()


if __name__ == "__main__":
    raise SystemExit(main())
