#!/usr/bin/env python3
"""Static checks for the Azure Pipelines templates in this repository.

Azure DevOps only compiles templates when a pipeline runs, so a typo in a
parameter name, a missing template file or a wrong value is normally found
late, in somebody else's pipeline. This script catches those mistakes on
every pull request, offline, in about a second:

  1. Every YAML file parses, with no duplicate keys.
  2. Every `${{ parameters.X }}` used in a template is declared in it.
  3. Every `template:` reference points at a file that exists.
  4. Every call passes only parameters the target declares, supplies all
     of its required ones, and respects `values:` and boolean types.

With --extract-scripts DIR it also writes every inline Bash and PowerShell
script to DIR (template expressions and $(macros) replaced by placeholders)
so CI can run ShellCheck and PSScriptAnalyzer on them.

Usage:
  python tests/validate_templates.py
  python tests/validate_templates.py --extract-scripts build/scripts
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_GLOBS = ("templates/**/*.yml", "examples/**/azure-pipelines*.yml")

EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.S)
PARAM_REF = re.compile(
    r"\bparameters(?:\.([A-Za-z_][A-Za-z0-9_]*)|\[\s*'([A-Za-z_][A-Za-z0-9_]*)'\s*\])"
)
MACRO = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_.]*)\)")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
class DuplicateKeyError(yaml.YAMLError):
    """Raised when a mapping defines the same key twice."""


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys instead of silently keeping the last."""

    def construct_mapping(self, node, deep=False):  # type: ignore[override]
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise DuplicateKeyError(
                    f"duplicate key {key!r} at line {key_node.start_mark.line + 1}"
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return yaml.load(handle, Loader=UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
@dataclass
class Report:
    errors: list[str] = field(default_factory=list)

    def error(self, path: Path, message: str) -> None:
        self.errors.append(f"{relative(path)}: {message}")


def relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def walk(node: Any) -> Iterator[Any]:
    """Yield every dict, list and scalar in a parsed YAML tree (keys included)."""
    yield node
    if isinstance(node, dict):
        for key, value in node.items():
            yield from walk(key)
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def is_expression(value: Any) -> bool:
    return isinstance(value, str) and ("${{" in value or "$(" in value or "$[" in value)


def declared_parameters(doc: Any) -> dict[str, dict[str, Any]] | None:
    """Return {name: declaration} for a template, or None if it declares none."""
    if not isinstance(doc, dict) or not isinstance(doc.get("parameters"), list):
        return None
    declared: dict[str, dict[str, Any]] = {}
    for item in doc["parameters"]:
        if isinstance(item, dict) and "name" in item:
            declared[str(item["name"])] = item
    return declared


def template_calls(doc: Any) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield (reference, parameters) for every `template:` use, including `extends`."""
    for node in walk(doc):
        if isinstance(node, dict) and isinstance(node.get("template"), str):
            params = node.get("parameters") or {}
            yield node["template"], params if isinstance(params, dict) else {}


def resolve_template(reference: str, caller: Path) -> Path:
    path, _, alias = reference.partition("@")
    if alias:  # e.g. templates/ci-cloud-workflow.yml@templates -> this repo's root
        return (REPO_ROOT / path).resolve()
    return (caller.parent / path).resolve()


def pipeline_files(root: Path = REPO_ROOT) -> list[Path]:
    files: set[Path] = set()
    for pattern in PIPELINE_GLOBS:
        files.update(root.glob(pattern))
    return sorted(files)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def check_parameter_references(path: Path, doc: Any, report: Report) -> None:
    declared = declared_parameters(doc)
    if declared is None:
        return
    body = {key: value for key, value in doc.items() if key != "parameters"}
    for node in walk(body):
        if not isinstance(node, str):
            continue
        for expression in EXPRESSION.findall(node):
            for match in PARAM_REF.finditer(expression):
                name = match.group(1) or match.group(2)
                if name not in declared:
                    report.error(path, f"uses undeclared parameter '{name}' in {expression!r}")


def check_value(path: Path, target: Path, name: str, value: Any,
                declaration: dict[str, Any], report: Report) -> None:
    if is_expression(value):
        return  # resolved at compile time; cannot be checked statically
    allowed = declaration.get("values")
    if allowed is not None and value not in allowed:
        report.error(path, f"passes {name}={value!r} to {relative(target)}; allowed: {allowed}")
    expected_type = declaration.get("type", "string")
    if expected_type == "boolean" and not isinstance(value, bool):
        report.error(path, f"passes non-boolean {name}={value!r} to {relative(target)}")
    if expected_type == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        report.error(path, f"passes non-number {name}={value!r} to {relative(target)}")
    if expected_type == "object" and isinstance(value, str):
        report.error(path, f"passes a string to object parameter {name} of {relative(target)}")


def check_template_calls(path: Path, doc: Any, report: Report) -> None:
    for reference, passed in template_calls(doc):
        if is_expression(reference):
            continue
        target = resolve_template(reference, path)
        if not target.is_file():
            report.error(path, f"references missing template '{reference}'")
            continue
        try:
            target_params = declared_parameters(load_yaml(target)) or {}
        except yaml.YAMLError as exc:
            report.error(target, f"invalid YAML: {exc}")
            continue

        conditional = any(isinstance(key, str) and key.startswith("${{") for key in passed)
        for name, value in passed.items():
            if isinstance(name, str) and name.startswith("${{"):
                continue
            if name not in target_params:
                report.error(path, f"passes unknown parameter '{name}' to {relative(target)}")
                continue
            check_value(path, target, name, value, target_params[name], report)

        if conditional:
            continue  # keys inside ${{ if }} blocks may supply required values
        for name, declaration in target_params.items():
            if "default" not in declaration and name not in passed:
                report.error(path, f"does not pass required parameter '{name}' to {relative(target)}")


def check_defaults(path: Path, doc: Any, report: Report) -> None:
    for name, declaration in (declared_parameters(doc) or {}).items():
        if "default" in declaration and "values" in declaration:
            if not is_expression(declaration["default"]) and declaration["default"] not in declaration["values"]:
                report.error(path, f"default of '{name}' is not one of its allowed values")


def validate(files: list[Path]) -> Report:
    report = Report()
    for path in files:
        try:
            doc = load_yaml(path)
        except yaml.YAMLError as exc:
            report.error(path, f"invalid YAML: {exc}")
            continue
        check_parameter_references(path, doc, report)
        check_template_calls(path, doc, report)
        check_defaults(path, doc, report)
    return report


# ---------------------------------------------------------------------------
# Script extraction (for ShellCheck / PSScriptAnalyzer)
# ---------------------------------------------------------------------------
def sanitise(script: str) -> str:
    script = EXPRESSION.sub("TEMPLATE_EXPR", script)
    return MACRO.sub("AZDO_MACRO", script)


def inline_scripts(doc: Any) -> Iterator[tuple[str, str, str]]:
    """Yield (language, display name, script) for every inline script."""
    for node in walk(doc):
        if not isinstance(node, dict):
            continue
        label = EXPRESSION.sub("", str(node.get("displayName", "unnamed")))
        for key in ("bash", "script"):
            # A PowerShell@2 `inputs` mapping also has a `script` key; skip it here.
            if isinstance(node.get(key), str) and "targetType" not in node:
                yield "bash", label, node[key]
        for key in ("pwsh", "powershell"):
            if isinstance(node.get(key), str):
                yield "powershell", label, node[key]
        task = str(node.get("task", ""))
        inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
        if task.startswith("AzureCLI@") and inputs.get("scriptType") == "bash" and isinstance(inputs.get("inlineScript"), str):
            yield "bash", label, inputs["inlineScript"]
        if task.startswith("PowerShell@") and isinstance(inputs.get("script"), str):
            yield "powershell", label, inputs["script"]


def extract_scripts(files: list[Path], out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for path in files:
        for language, label, script in inline_scripts(load_yaml(path)):
            count += 1
            slug = re.sub(r"[^A-Za-z0-9]+", "-", f"{path.stem}-{label}").strip("-").lower()
            if language == "bash":
                target = out_dir / f"{count:03d}-{slug}.sh"
                target.write_text("#!/usr/bin/env bash\n" + sanitise(script), encoding="utf-8")
            else:
                target = out_dir / f"{count:03d}-{slug}.ps1"
                target.write_text(sanitise(script), encoding="utf-8")
    return count


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--extract-scripts", type=Path, metavar="DIR",
                        help="also write inline scripts to DIR for linting")
    args = parser.parse_args(argv)

    files = pipeline_files()
    report = validate(files)
    if report.errors:
        print(f"FAILED: {len(report.errors)} problem(s) in {len(files)} file(s):")
        for line in report.errors:
            print(f"  - {line}")
        return 1
    print(f"OK: {len(files)} pipeline file(s) validated.")

    if args.extract_scripts:
        count = extract_scripts(files, args.extract_scripts)
        print(f"Extracted {count} inline script(s) to {args.extract_scripts}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
