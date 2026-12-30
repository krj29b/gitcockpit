import asyncio
import sys
from pathlib import Path

from conftest import wait_until
from gitcockpit.runner import (
    ProcessCoordinator,
    check_runner_available,
    read_file_preview,
    truncate_preview_text,
)


def test_truncate_preview_text_caps_lines_and_single_line_width() -> None:
    wide = "a" * 5000
    text, truncated = truncate_preview_text(wide, max_lines=10, max_line_chars=100)
    assert truncated
    assert len(text) < 200
    assert "line truncated" in text

    many = "\n".join(f"line {i}" for i in range(20))
    capped, was_capped = truncate_preview_text(many, max_lines=5, max_line_chars=100)
    assert was_capped
    assert "Truncated 15 lines" in capped


def test_read_file_preview_skips_binary_and_bounds_reads(tmp_path: Path) -> None:
    bin_file = tmp_path / "img.bin"
    bin_file.write_bytes(b"\x89PNG\x00\x01\x02")
    bin_preview = read_file_preview(bin_file)
    assert bin_preview.is_binary
    assert "Binary file preview skipped" in bin_preview.text

    huge_line = tmp_path / "huge.txt"
    huge_line.write_text("z" * 400_000, encoding="utf-8")
    bounded = read_file_preview(huge_line, max_bytes=16 * 1024, max_lines=50)
    assert not bounded.is_binary
    assert bounded.truncated
    assert "Truncated at 16 KiB" in bounded.text


def test_process_coordinator_cancel_replace_and_shutdown(tmp_path: Path) -> None:
    async def scenario() -> None:
        coord = ProcessCoordinator()
        assert check_runner_available(["nonexistent-binary-xyz-123"]) is not None

        missing = await coord.run(["nonexistent-binary-xyz-123"], tmp_path)
        assert missing.error
        assert not coord.is_running

        # Start a long-running sleeper and cancel it cleanly
        lines: list[str] = []
        run_task = asyncio.create_task(
            coord.run(
                [
                    sys.executable,
                    "-c",
                    "import time, sys; print('started', flush=True); time.sleep(30)",
                ],
                tmp_path,
                on_line=lines.append,
            )
        )
        await wait_until("child ready", lambda: coord.is_running and lines)
        assert coord.is_running
        assert await coord.cancel()
        res = await run_task
        assert res.cancelled
        assert not coord.is_running

        # Replacing an active child kills the first and completes the second
        first_task = asyncio.create_task(
            coord.run([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path)
        )
        await wait_until("child ready", lambda: coord.is_running)
        second = await coord.run(
            [sys.executable, "-c", "print('second-done')"],
            tmp_path,
        )
        first = await first_task
        assert first.cancelled
        assert second.returncode == 0
        assert "second-done" in second.output

        # Shutdown cleans up any active process
        third_task = asyncio.create_task(
            coord.run([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path)
        )
        await wait_until("child ready", lambda: coord.is_running)
        await coord.shutdown()
        third = await third_task
        assert third.cancelled
        assert not coord.is_running

    asyncio.run(scenario())


def test_long_task_lines_and_output_overflow(tmp_path: Path) -> None:
    async def scenario() -> None:
        coord = ProcessCoordinator()
        lines: list[str] = []
        async with asyncio.timeout(15):
            result = await coord.run(
                [sys.executable, "-c", "print('x'*90000)"], tmp_path, on_line=lines.append
            )
            assert result.returncode == 0 and not result.truncated
            assert lines == [result.output] == ["x" * 90_000]
            large = await coord.run(
                [sys.executable, "-c", "print('x'*2000000)"], tmp_path, max_bytes=1024
            )
            assert large.truncated and "Output truncated" in large.output
            assert not coord.is_running

    asyncio.run(scenario())


def test_split_command_line_windows_and_posix() -> None:
    from gitcockpit.runner import split_command_line

    assert split_command_line(r"C:\Tools\editor.exe --wait", windows=True) == [
        r"C:\Tools\editor.exe",
        "--wait",
    ]
    assert split_command_line(r'"C:\Program Files\app.exe" -c "print(\'hi\')"', windows=True) == [
        r"C:\Program Files\app.exe",
        "-c",
        r"print(\'hi\')",
    ]
    assert split_command_line("/usr/bin/vim '+10' 'my file.py'", windows=False) == [
        "/usr/bin/vim",
        "+10",
        "my file.py",
    ]
