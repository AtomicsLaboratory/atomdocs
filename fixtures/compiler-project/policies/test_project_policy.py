import pytest


@pytest.mark.atomdocs_policy(
    id="PROJECT-BUDGET-APPROVAL-ASSERTION",
    title="项目预算不得超过批准总额",
    explanation="比较项目预算与批准总额；预算超出批准总额时阻塞交付。",
    severity="error",
    disposition="block",
    subject="project.budget",
)
def test_budget_obeys_approved_total(instances, record_property):
    project = instances["project"]
    record_property("atomdocs_actual", project.budget)
    record_property("atomdocs_expected", project.approved_budget)
    record_property(
        "atomdocs_inputs",
        {
            "project.budget": project.budget,
            "project.approved_budget": project.approved_budget,
        },
    )
    record_property(
        "atomdocs_trace",
        ["project.budget ≤ project.approved_budget"],
    )
    record_property("atomdocs_evidence", [project.id])
    assert project.budget <= project.approved_budget, "预算超过已批准预算"


@pytest.mark.atomdocs_policy(
    id="PROJECT-BUDGET-LOCAL-RANGE",
    title="项目预算应处于本地策略范围",
    explanation="比较项目预算与本地 Policy 配置的上下界。",
    severity="error",
    disposition="block",
    subject="project.budget",
)
def test_budget_matches_local_policy(instances, policy_config):
    project = instances["project"]
    budget = policy_config["budget"]
    assert budget["minimum"] <= project.budget <= budget["maximum"]


@pytest.mark.atomdocs_policy(
    id="PROJECT-CONTENT-USES-VALIDATED-OBJECT",
    title="内容必须使用已验证项目对象",
    explanation="核对标题内容与 Slot Provider，确保正文绑定到已验证的项目对象。",
    severity="error",
    disposition="block",
    subject="content.title",
)
def test_content_uses_validated_project(content, instances):
    assert instances["project"].name == content.block("title").text
    title_slot = content.block("title").slots
    assert len(title_slot) == 1
    assert content.slot(title_slot[0]).provider_id == "project"
