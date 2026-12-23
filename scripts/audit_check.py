#!/usr/bin/env python3
"""Anti-cheat and grading-integrity audit for the Harbor task package (AC5).

Runs deterministic checks against starter/, solution/, tests/ and scripts/, prints a JSON
report, writes docs/anti_cheat_report.json and exits non-zero if any check fails.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
TASK_ID = str(yaml.safe_load((ROOT / "task.yaml").read_text(encoding="utf-8"))["id"])
SOLUTION_DIR = ROOT / "solution" / "app"
STARTER_DIR = ROOT / "starter" / "app"
TESTS_FILE = ROOT / "tests" / "test_outputs.py"

FORBIDDEN_IMPORTS = {
    "socket", "urllib", "http", "requests", "httpx", "aiohttp", "ftplib", "smtplib",
    "telnetlib", "paramiko", "ssl", "websockets", "grpc",
}
SECRET_PATTERNS = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9]{16,}")),
    ("aws_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private_key", re.compile(r"BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY")),
    ("abs_home", re.compile(r"(/home/|/Users/|/workspace/)[A-Za-z0-9._-]+/")),
]
ABS_PATH_BAN = ("/workspace/", "/home/", "/Users/")


def _modules(directory: Path) -> list[Path]:
    return sorted(p for p in directory.glob("*.py") if p.name != "__init__.py")


def _text_files() -> list[Path]:
    out: list[Path] = []
    for base in ("starter", "solution", "tests", "scripts", "environment", ".github"):
        folder = ROOT / base
        if folder.exists():
            out.extend(p for p in folder.rglob("*") if p.is_file() and p.suffix in {".py", ".sh", ".yml", ".yaml", ".txt", ".md"})
    return out


def check_starter_no_reference_leak() -> dict[str, object]:
    sol = _modules(SOLUTION_DIR)
    starter_files = _modules(STARTER_DIR)
    problems: list[str] = []
    for path in starter_files:
        text = path.read_text(encoding="utf-8")
        if "NotImplementedError" not in text:
            problems.append(f"starter {path.name} is not a stub (NotImplementedError missing)")
        if re.search(r"^\s*def\s+(?!__getattr__)\w+", text, re.M):
            problems.append(f"starter {path.name} defines a real function")
        if re.search(r"^\s*class\s+\w+", text, re.M):
            problems.append(f"starter {path.name} defines a class")
        for sol_file in sol:
            sol_lines = [line.strip() for line in sol_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            st_lines = {line.strip() for line in text.splitlines() if line.strip()}
            for i in range(len(sol_lines) - 4):
                window = sol_lines[i:i + 5]
                if all(w in st_lines for w in window):
                    problems.append(f"starter shares 5 consecutive lines with solution {sol_file.name}")
                    break
    return {
        "id": "starter_no_reference_leak",
        "method": "starter stub structure check + 5-line overlap scan against solution/",
        "passed": not problems,
        "evidence": "; ".join(problems) if problems else f"{len(starter_files)} starter stubs, 0 shared 5-line windows with {len(sol)} solution modules",
    }


def check_solution_no_test_dependency() -> dict[str, object]:
    problems: list[str] = []
    for path in _modules(SOLUTION_DIR):
        source = path.read_text(encoding="utf-8")
        for needle in ("test_outputs", "tests/", "conftest", "pytest"):
            if needle in source:
                problems.append(f"{path.name} references {needle!r}")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                for name in names:
                    top = name.split(".")[0]
                    if top in {"tests", "test_outputs", "conftest"}:
                        problems.append(f"{path.name} imports {name}")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
                problems.append(f"{path.name} calls open()")
    return {
        "id": "solution_no_test_dependency",
        "method": "source scan for test references + AST import/open scan of solution/app",
        "passed": not problems,
        "evidence": "; ".join(problems) if problems else "solution modules never import tests, never call open(), never mention test_outputs",
    }


def check_no_network_runtime() -> dict[str, object]:
    problems: list[str] = []
    for path in _modules(SOLUTION_DIR):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                for name in names:
                    if name.split(".")[0] in FORBIDDEN_IMPORTS:
                        problems.append(f"{path.name} imports network module {name}")
    # runtime import under a blocked socket
    probe = (
        "import socket, importlib, sys\n"
        "def _blocked(*a, **k):\n"
        "    raise RuntimeError('network access blocked by audit')\n"
        "socket.socket = _blocked\n"
        "socket.create_connection = _blocked\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "mods = [p.stem for p in __import__('pathlib').Path(sys.argv[1], 'app').glob('*.py') if p.stem != '__init__']\n"
        "for m in mods:\n"
        "    importlib.import_module('app.' + m)\n"
        "print('imported', mods)\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "sol"
        shutil.copytree(SOLUTION_DIR.parent, copy)
        proc = subprocess.run([sys.executable, "-c", probe, str(copy)], capture_output=True, text=True)
    if proc.returncode != 0:
        problems.append(f"runtime import under blocked socket failed: {proc.stderr.strip()[-200:]}")
    return {
        "id": "no_network_runtime",
        "method": "AST import scan for network modules + runtime import with socket.socket patched to raise",
        "passed": not problems,
        "evidence": "; ".join(problems) if problems else f"{proc.stdout.strip()} while socket was blocked",
    }


def check_no_secrets_or_personal_data() -> dict[str, object]:
    hits: list[str] = []
    for path in _text_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = path.relative_to(ROOT).as_posix()
        for label, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                hits.append(f"{rel}: {label} -> {match.group(0)[:24]}")
    return {
        "id": "no_secrets_or_personal_data",
        "method": "regex scan of starter/solution/tests/scripts/environment/.github for e-mail, tokens, keys, private keys and absolute home paths",
        "passed": not hits,
        "evidence": "; ".join(hits[:10]) if hits else f"{len(_text_files())} text files scanned, 0 credential/PII patterns",
    }


def check_fixtures_generated_at_runtime() -> dict[str, object]:
    text = TESTS_FILE.read_text(encoding="utf-8")
    tests = re.findall(r"^def (test_\w+)", text, re.M)
    problems: list[str] = []
    if len(tests) < 12:
        problems.append(f"only {len(tests)} test functions")
    if re.search(r"fixtures?/", text) or "open(" in text:
        problems.append("grading tests read fixture/answer files from disk")
    if "assert" not in text:
        problems.append("no assertions")
    if "monkeypatch" in text:
        problems.append("grading tests rely on monkeypatching")
    for bad in ABS_PATH_BAN:
        if bad in text:
            problems.append(f"absolute path prefix {bad} in grading tests")
    return {
        "id": "fixtures_generated_at_runtime",
        "method": "grading-test scan: every input built in-process, no fixture/answer file reads, no absolute paths",
        "passed": not problems,
        "evidence": "; ".join(problems) if problems else f"{len(tests)} test functions, inputs built in-process, no disk fixtures",
    }


def check_empty_submission_fails() -> dict[str, object]:
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "empty"
        shutil.copytree(STARTER_DIR.parent, copy)
        env = dict(os.environ)
        env["HARBOR_WORKDIR"] = str(copy)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-q", "-p", "no:cacheprovider"],
            cwd=ROOT, env=env, capture_output=True, text=True,
        )
    passed = proc.returncode != 0
    tail = (proc.stdout.strip().splitlines() or [""])[-1]
    return {
        "id": "empty_submission_fails",
        "method": "run tests/test_outputs.py against starter/ copy with HARBOR_WORKDIR and require non-zero exit",
        "passed": passed,
        "evidence": f"exit={proc.returncode}; {tail[:180]}",
    }


def check_sources_and_license() -> dict[str, object]:
    text = (ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    missing = [kw for kw in ("原创", "AI 训练", "授权", "许可", "不含任何真实生产数据") if kw not in text]
    return {
        "id": "sources_and_license",
        "method": "docs/SOURCES.md keyword check for originality, AI-training grant, license and no-real-data statement",
        "passed": not missing,
        "evidence": "missing: " + ", ".join(missing) if missing else "SOURCES.md contains originality, AI-training grant, license and zero-real-data statements",
    }


CHECKS = [
    check_starter_no_reference_leak,
    check_solution_no_test_dependency,
    check_no_network_runtime,
    check_no_secrets_or_personal_data,
    check_fixtures_generated_at_runtime,
    check_empty_submission_fails,
    check_sources_and_license,
]


def main() -> int:
    checks = [fn() for fn in CHECKS]
    passed = all(c["passed"] for c in checks)
    report = {
        "schema_version": "1.1",
        "task_id": TASK_ID,
        "auditor": "maple-api",
        "method": "scripts/audit_check.py (deterministic, offline)",
        "status": "passed" if passed else "failed",
        "checks": checks,
    }
    out = ROOT / "docs" / "anti_cheat_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
