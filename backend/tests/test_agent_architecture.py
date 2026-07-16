from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

SOURCE_ROOT = Path(__file__).parents[1] / "src" / "factory_rfq"
AGENT_ROOT = SOURCE_ROOT / "agent"


def _resolve_from_import(
    node: ast.ImportFrom,
    package: tuple[str, ...],
) -> tuple[str, ...]:
    if node.level == 0:
        base = () if node.module is None else tuple(node.module.split("."))
    else:
        parent_count = node.level - 1
        base = package[: len(package) - parent_count]
        if node.module:
            base = (*base, *node.module.split("."))
    if not base:
        return ()
    module = ".".join(base)
    return (module, *(f"{module}.{alias.name}" for alias in node.names))


def _imports(path: Path) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    relative = path.relative_to(SOURCE_ROOT.parent).with_suffix("")
    package = tuple(relative.parts[:-1])
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.extend(_resolve_from_import(node, package))
    return tuple(imports)


def _factory_imports(path: Path) -> tuple[str, ...]:
    return tuple(name for name in _imports(path) if name.startswith("factory_rfq"))


def _is_stdlib_import(name: str) -> bool:
    return name.split(".", 1)[0] in sys.stdlib_module_names | {"__future__"}


class AgentArchitectureTests(unittest.TestCase):
    def test_relative_imports_cannot_bypass_the_dependency_rules(self) -> None:
        node = ast.parse("from ..tools import inquiry_context").body[0]
        self.assertIsInstance(node, ast.ImportFrom)
        self.assertEqual(
            _resolve_from_import(node, ("factory_rfq", "agent", "skills")),
            (
                "factory_rfq.agent.tools",
                "factory_rfq.agent.tools.inquiry_context",
            ),
        )

    def test_imported_submodules_cannot_bypass_the_dependency_rules(self) -> None:
        from_root = ast.parse("from factory_rfq import agent").body[0]
        from_agent = ast.parse("from factory_rfq.agent import skills").body[0]
        self.assertIsInstance(from_root, ast.ImportFrom)
        self.assertIsInstance(from_agent, ast.ImportFrom)
        self.assertIn(
            "factory_rfq.agent",
            _resolve_from_import(from_root, ("test_package",)),
        )
        self.assertIn(
            "factory_rfq.agent.skills",
            _resolve_from_import(from_agent, ("test_package",)),
        )

    def test_agent_layers_have_no_reverse_or_concrete_cross_imports(self) -> None:
        expected = (
            AGENT_ROOT / "contracts.py",
            AGENT_ROOT / "main.py",
            AGENT_ROOT / "orchestration",
            AGENT_ROOT / "skills",
            AGENT_ROOT / "tools",
        )
        for path in expected:
            self.assertTrue(path.exists(), f"Missing agent layer: {path}")

        contracts_imports = _imports(AGENT_ROOT / "contracts.py")
        self.assertTrue(
            all(_is_stdlib_import(name) for name in contracts_imports),
            "contracts may depend only on the Python standard library",
        )

        main_imports = _imports(AGENT_ROOT / "main.py")
        self.assertTrue(
            all(
                _is_stdlib_import(name)
                or name.startswith("factory_rfq.agent.contracts")
                for name in main_imports
            ),
            "main may depend only on the standard library and agent contracts",
        )

        self.assertEqual(
            _factory_imports(AGENT_ROOT / "__init__.py"),
            (),
            "agent package root must not hide concrete imports",
        )

        for path in (AGENT_ROOT / "skills").rglob("*.py"):
            imports = _imports(path)
            self.assertTrue(
                all(
                    _is_stdlib_import(name)
                    or name.startswith("factory_rfq.agent.contracts")
                    for name in imports
                ),
                f"skill may depend only on the standard library and agent contracts: {path}",
            )

        for path in (AGENT_ROOT / "orchestration").rglob("*.py"):
            imports = _imports(path)
            self.assertTrue(
                all(
                    _is_stdlib_import(name)
                    or name.startswith("factory_rfq.agent.contracts")
                    for name in imports
                ),
                "orchestration may depend only on the standard library and Agent "
                f"contracts: {path}",
            )

        for path in (AGENT_ROOT / "tools").rglob("*.py"):
            imports = _factory_imports(path)
            self.assertFalse(
                any(
                    name.startswith(("factory_rfq.agent.main", "factory_rfq.agent.skills"))
                    or name.startswith(
                        (
                            "factory_rfq.bootstrap",
                            "factory_rfq.api",
                            "factory_rfq.persistence",
                        )
                    )
                    for name in imports
                ),
                f"tool has a forbidden dependency: {path}",
            )

    def test_conversation_skill_is_pure_and_has_no_model_dependency(self) -> None:
        path = AGENT_ROOT / "skills" / "conversation_intake.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported_contracts = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.module == "factory_rfq.agent.contracts"
            for alias in node.names
        }
        called_attributes = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        skill_class = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "ConversationIntakeSkill"
        )
        methods = {
            node.name for node in skill_class.body if isinstance(node, ast.FunctionDef)
        }

        self.assertNotIn("ConversationModel", imported_contracts)
        self.assertNotIn("complete", called_attributes)
        self.assertNotIn("__init__", methods)
        self.assertEqual(
            methods,
            {
                "evaluate",
                "merge_evidence_candidates",
                "merge_review",
                "verified_requirements",
            },
        )

    def test_every_agent_python_file_belongs_to_a_known_layer(self) -> None:
        classified = {
            AGENT_ROOT / "__init__.py",
            AGENT_ROOT / "contracts.py",
            AGENT_ROOT / "main.py",
            *(AGENT_ROOT / "skills").rglob("*.py"),
            *(AGENT_ROOT / "tools").rglob("*.py"),
            *(AGENT_ROOT / "orchestration").rglob("*.py"),
        }
        unclassified = sorted(
            str(path.relative_to(AGENT_ROOT))
            for path in AGENT_ROOT.rglob("*.py")
            if path not in classified
        )
        self.assertEqual(
            unclassified,
            [],
            "new Agent Python files must be placed in contracts, main, skills, or tools",
        )

    def test_only_bootstrap_imports_concrete_agent_layers(self) -> None:
        offenders: list[str] = []
        for path in SOURCE_ROOT.rglob("*.py"):
            if AGENT_ROOT in path.parents or path.name == "bootstrap.py":
                continue
            imports = _factory_imports(path)
            if any(
                name.startswith(
                    (
                        "factory_rfq.agent.main",
                        "factory_rfq.agent.orchestration",
                        "factory_rfq.agent.skills",
                        "factory_rfq.agent.tools",
                    )
                )
                for name in imports
            ):
                offenders.append(str(path.relative_to(SOURCE_ROOT)))
        self.assertEqual(offenders, [], "concrete agent layers must be wired only in bootstrap")

    def test_authoritative_core_never_depends_on_the_agent(self) -> None:
        offenders: list[str] = []
        for package in ("domain", "application", "persistence", "files", "security", "adapters"):
            for path in (SOURCE_ROOT / package).rglob("*.py"):
                if any(name.startswith("factory_rfq.agent") for name in _factory_imports(path)):
                    offenders.append(str(path.relative_to(SOURCE_ROOT)))
        self.assertEqual(offenders, [], "authoritative core must not depend on the agent")


if __name__ == "__main__":
    unittest.main()
