#!/usr/bin/env python3
"""Model trial for AC5: give instruction.md (+ starter stub) to a model, grade its code.

The prompt contains only the task's own original instruction text and starter stub
(no credentials, no personal data, no reference solution, no grading tests).

The free anonymous endpoint caps a single reply at ~1500 output tokens, so the prompt
asks for a compact implementation (<=130 lines, no comments) that fits one reply.
If a reply still ends at finish_reason='length', the script asks the model to continue
and stitches the parts, summing the usage of every round.

Writes docs/model_trial/{model_output.py,raw_response.txt,trial_result.json} and
prints a one-line JSON summary.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "https://text.pollinations.ai/openai"
MODEL = "openai"
MAX_ROUNDS = 4


def _module_name() -> str:
    files = [p.stem for p in (ROOT / "solution" / "app").glob("*.py") if p.stem != "__init__"]
    return files[0]


def _build_messages(module: str) -> list[dict[str, str]]:
    instruction = (ROOT / "instruction.md").read_text(encoding="utf-8")
    starter = (ROOT / "starter" / "app" / f"{module}.py").read_text(encoding="utf-8")
    system = (
        "你是一名资深 Python 工程师。下面是一个 Harbor 评测任务的说明与起始空桩。"
        "请只依据任务说明写出完整实现。\n"
        "输出要求：只输出一个 ```python 代码块，内容是可直接替换 "
        f"app/{module}.py 的完整模块源码（仅标准库，Python 3.12）。"
        "硬性预算（必须遵守，超过即不合格）：整个模块不超过 140 行（含空行），"
        "不得写 docstring 和多行注释，不用装饰器以外的空行，每个函数尽量一行逻辑；"
        "所有类、常量、异常、函数都必须实现（可以简短单行）。不要输出其它文件，"
        "不要在代码块之外写解释。"
    )
    user = (
        instruction
        + f"\n\n## 起始空桩 starter/app/{module}.py\n```python\n"
        + starter.rstrip() + "\n```\n"
        + "\n现在写出完整实现（硬性要求 ≤140 行、删掉所有注释与 docstring，只输出一个 ```python 代码块）。\n"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _call(messages: list[dict[str, str]]) -> tuple[dict, float]:
    payload = json.dumps({
        "model": MODEL,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": 8000,
    }).encode("utf-8")
    last_error = ""
    for _attempt in range(5):
        request = urllib.request.Request(
            ENDPOINT, data=payload, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        )
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                body = response.read().decode("utf-8", errors="replace")
            return json.loads(body), time.monotonic() - t0
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:400]
            last_error = f"HTTP {error.code}: {detail}"
            match = re.search(r"Retry after (\d+)\s*s", detail)
            wait = min(int(match.group(1)) + 5, 120) if match else 50
            if error.code in (402, 429):
                time.sleep(wait)
                continue
            raise SystemExit(f"model endpoint error: {last_error}") from error
    raise SystemExit(f"model endpoint kept rate-limiting: {last_error}")


def _fence_count(text: str) -> int:
    return len(re.findall(r"```", text))


def _assemble(parts: list[str]) -> str:
    text = "".join(parts).strip()
    if text.startswith("```"):
        newline = text.find("\n")
        text = text[newline + 1:] if newline >= 0 else ""
    stripped = text.rstrip()
    if stripped.endswith("```"):
        stripped = stripped[:-3].rstrip()
    return stripped.strip() + "\n"


def main() -> int:
    module = _module_name()
    task_id = str(yaml.safe_load((ROOT / "task.yaml").read_text(encoding="utf-8"))["id"])
    messages = _build_messages(module)
    parts: list[str] = []
    tokens_in = tokens_out = 0
    seconds = 0.0
    model_name = MODEL
    finish_reason = ""
    rounds = 0
    for _round in range(MAX_ROUNDS):
        response, elapsed = _call(messages)
        rounds += 1
        seconds += elapsed
        choice = (response.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content") or ""
        usage = response.get("usage") or {}
        tokens_in += int(usage.get("prompt_tokens") or 0)
        tokens_out += int(usage.get("completion_tokens") or 0)
        model_name = str(response.get("model") or model_name)
        finish_reason = str(choice.get("finish_reason") or "")
        parts.append(content)
        joined = "".join(parts)
        if finish_reason != "length" or _fence_count(joined) >= 2:
            break
        hint_msg = {
            "role": "user",
            "content": "请从中断处继续输出剩余的 Python 代码，直接接着写，不要重复已输出的内容，也不要再写代码块开头标记。",
        }
        asst_msg = {"role": "assistant", "content": content}
        candidate = [*messages, asst_msg, hint_msg]
        if sum(len(m["content"]) for m in candidate) > 15000:
            # free tier caps the whole prompt at 16,000 characters: keep the instruction
            # and only the tail of the latest partial answer so the next round fits.
            asst_msg["content"] = "...(此前输出省略)...\n" + content[-3000:]
            candidate = [*messages, asst_msg, hint_msg]
            if sum(len(m["content"]) for m in candidate) > 15000:
                candidate = [messages[0], messages[1], asst_msg, hint_msg]
        messages = candidate

    code = _assemble(parts)
    out_dir = ROOT / "docs" / "model_trial"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "raw_response.txt").write_text("\n\n=== ROUND ===\n\n".join(parts), encoding="utf-8")
    (out_dir / "model_output.py").write_text(code, encoding="utf-8")

    tmp = Path(tempfile.mkdtemp(prefix="harbor-trial-"))
    try:
        (tmp / "app").mkdir(parents=True)
        shutil.copy(ROOT / "starter" / "app" / "__init__.py", tmp / "app" / "__init__.py")
        (tmp / "app" / f"{module}.py").write_text(code, encoding="utf-8")
        env = dict(os.environ)
        env["HARBOR_WORKDIR"] = str(tmp)
        def _run_pytest(extra: list[str]) -> tuple[int, str]:
            found = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-q", "--tb=no", "-p", "no:cacheprovider", *extra],
                cwd=ROOT, env=env, capture_output=True, text=True,
            )
            return found.returncode, found.stdout + found.stderr

        proc_rc, output = _run_pytest([])
        lines = [line for line in output.strip().splitlines() if line.strip()]
        summary_line = lines[-1] if lines else ""
        tail_lines = lines[-4:]
        progress = "".join(
            m.group(1) for m in (re.match(r"^([.FEsxX]+)\s*\[\s*\d+%\]", line.strip()) for line in lines) if m
        )

        def _count(word: str) -> int:
            match = re.search(rf"(\d+) {word}", output)
            if match:
                return int(match.group(1))
            if word == "passed":
                return progress.count(".") + progress.count("s") + progress.count("x")
            if word == "failed":
                return progress.count("F")
            if word == "error":
                return progress.count("E")
            return 0

        meta_filter = (
            "not (task_yaml or milestones_dag or telemetry or mutation_report or audit_record "
            "or sources_license or environment_reproducible or docs_have_no_absolute)"
        )
        beh_rc, beh_output = _run_pytest(["-k", meta_filter])
        beh_progress = "".join(
            m.group(1) for m in (re.match(r"^([.FEsxX]+)\s*\[\s*\d+%\]", line.strip())
                                 for line in beh_output.strip().splitlines()) if m
        )

        def _beh_count(word: str) -> int:
            match = re.search(rf"(\d+) {word}", beh_output)
            if match:
                return int(match.group(1))
            if word == "passed":
                return beh_progress.count(".") + beh_progress.count("s") + beh_progress.count("x")
            if word == "failed":
                return beh_progress.count("F")
            if word == "error":
                return beh_progress.count("E")
            return 0

        result = {
            "task_id": task_id,
            "provider": "pollinations.ai (OpenAI-compatible endpoint)",
            "endpoint": ENDPOINT,
            "requested_model": MODEL,
            "model": model_name,
            "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "duration_seconds": round(seconds, 1),
            "rounds": rounds,
            "protocol": "single-shot compact prompt (<=130 lines), continuation rounds if capped",
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "finish_reason": finish_reason,
            "code_chars": len(code),
            "code_lines": code.count("\n"),
            "test_returncode": proc_rc,
            "tests_passed": _count("passed"),
            "tests_failed": _count("failed"),
            "tests_errors": _count("error"),
            "behavior_returncode": beh_rc,
            "behavior_tests_passed": _beh_count("passed"),
            "behavior_tests_failed": _beh_count("failed"),
            "behavior_tests_errors": _beh_count("error"),
            "summary_line": summary_line[:300],
            "tail": tail_lines,
            "prompt_chars": len(messages[1]["content"]),
            "artifacts": ["docs/model_trial/model_output.py", "docs/model_trial/raw_response.txt"],
        }
        (out_dir / "trial_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
