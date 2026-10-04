"""Focused Authority Plan regression for finalize identities and v1 workspace boundary."""
import argparse
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[5]
PLAN = "docs/ai/reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md"
ADR = "docs/ai/decisions/ADR-0008.md"
CATALOG = "docs/ai/reference/continuation-finalize/Schema_Catalog.md"
BASELINE = None


def read(path):
    if BASELINE:
        result = subprocess.run(
            ["git.exe", "show", f"{BASELINE}:{path}"],
            cwd=ROOT,
            capture_output=True,
        )
        assert result.returncode == 0, f"baseline contract unavailable: {path}"
        return result.stdout.decode("utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def compact(text):
    return " ".join(text.split())


def section(text, start, end):
    start_at = text.index(start)
    return text[start_at:text.index(end, start_at)]


def validate_baseline():
    plan, adr, catalog = (read(path) for path in (PLAN, ADR, CATALOG))
    required = (
        ("SHA-256(domain_tag || 0x00 || canonical_json_utf8)", adr),
        ('| finalize_scope_id | SHA-256(acf.finalize.scope.v1 NUL canonical({task_instance_id,lease_id,generation,kind="finalize-handoff"}))', catalog),
        ("| operation_id | SHA-256(acf.finalize.operation.v1 NUL canonical({task_instance_id,lease_id,generation,client_request_id}))", catalog),
        ("finalize_scope_id = hash(", plan),
        ("operation_id = hash(", plan),
        ("submodule identity/status，如仓库存在submodule", plan),
        ("submodule变化（如适用）", plan),
    )
    if not all(fragment in source for fragment, source in required):
        raise ValueError("baseline does not contain the two expected Authority Plan findings and existing authorities")


class AuthorityPlanRegression(unittest.TestCase):
    def test_identity_formulas_match_versioned_catalog_projections(self):
        plan = read(PLAN)
        adr = read(ADR)
        catalog = read(CATALOG)

        self.assertIn("SHA-256(domain_tag || 0x00 || canonical_json_utf8)", adr)
        self.assertIn(
            '| finalize_scope_id | SHA-256(acf.finalize.scope.v1 NUL canonical({task_instance_id,lease_id,generation,kind="finalize-handoff"}))',
            catalog,
        )
        self.assertIn(
            "| operation_id | SHA-256(acf.finalize.operation.v1 NUL canonical({task_instance_id,lease_id,generation,client_request_id}))",
            catalog,
        )

        self.assertTrue(
            compact(
                """
                identity_digest(domain_tag, typed_projection) = lowercase_hex(SHA-256(
                  ASCII(domain_tag) || 0x00 || canonical_json_utf8(typed_projection)
                ))
                """
            ) in compact(plan),
            "Authority Plan must define the ADR-0008 domain-separated canonical typed JSON encoding",
        )
        scope = section(plan, "## 5.2 Finalize Scope", "## 5.3 Client Request Identity")
        self.assertIn(
            compact(
                """
                finalize_scope_id = identity_digest(
                  "acf.finalize.scope.v1",
                  {
                    "task_instance_id": task_instance_id,
                    "lease_id": lease_id,
                    "generation": generation,
                    "kind": "finalize-handoff"
                  }
                )
                """
            ),
            compact(scope),
        )

        operation = section(plan, "## 5.4 Formal Operation Identity", "# 6. Caller Request Persistence")
        self.assertIn(
            compact(
                """
                operation_id = identity_digest(
                  "acf.finalize.operation.v1",
                  {
                    "task_instance_id": task_instance_id,
                    "lease_id": lease_id,
                    "generation": generation,
                    "client_request_id": client_request_id
                  }
                )
                """
            ),
            compact(operation),
        )
        self.assertNotIn("operation_id = hash(", plan)
        self.assertEqual(plan.count("operation_id = identity_digest("), 1)
        caller = section(plan, "## 6.1 Caller 责任", "## 6.2 官方 Scheduled Writer")
        self.assertIn("operation_id 按 §5.4 的唯一 typed projection 计算", compact(caller))

    def test_v1_submodule_and_gitlink_are_rejected_before_publication(self):
        plan = read(PLAN)
        catalog = read(CATALOG)
        workspace = section(plan, "# 15. Workspace Fingerprint Contract", "# 16. Workspace Review Exit Contract")

        for clause in (
            "v1 明确不支持 submodule",
            "`workspace-components.submodule` 严格为 `[]`",
            "Git index 中不存在 mode `160000`",
            "clean/dirty",
            "initialized/uninitialized",
            "candidate marker、guard-publication record 或 transaction guard 发布之前",
            "fresh preflight/recovery observation",
            "零 formal-operation/business writes",
            "未来 submodule 支持必须作为版本化合同变更",
        ):
            self.assertIn(clause, workspace)
        self.assertIn("任何 submodule entry", workspace)
        self.assertIn("fail-closed", workspace)
        self.assertTrue(
            "v1 finalize prepare/recovery 不支持 submodule" in catalog
            and "gitlink" in catalog
            and "`160000`" in catalog
            and "`workspace-components.submodule` 必须为" in catalog
            and "`[]`" in catalog,
            "Schema Catalog must retain the v1 submodule/gitlink rejection boundary",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", help="read the existing contracts from this Git object")
    args = parser.parse_args()
    BASELINE = args.baseline_ref
    if BASELINE:
        try:
            validate_baseline()
        except Exception as error:
            print(f"Invalid baseline evidence source: {error}", flush=True)
            raise SystemExit(2)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(AuthorityPlanRegression)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if BASELINE:
        expected = {
            "test_identity_formulas_match_versioned_catalog_projections",
            "test_v1_submodule_and_gitlink_are_rejected_before_publication",
        }
        failed = {test.id().rsplit(".", 1)[-1] for test, _ in result.failures}
        if failed != expected or result.errors:
            print(
                f"Invalid baseline evidence: failures={sorted(failed)}; errors={len(result.errors)}",
                flush=True,
            )
            raise SystemExit(2)
        print("Baseline evidence: tests=2; failures=2; errors=0", flush=True)
        raise SystemExit(1)
    raise SystemExit(0 if result.wasSuccessful() else 1)
