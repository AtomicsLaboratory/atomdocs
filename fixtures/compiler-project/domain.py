from pathlib import Path

from pydantic import BaseModel, Field, computed_field, model_validator

from atomdocs import DomainPlugin


class Project(BaseModel):
    name: str = Field(min_length=1)
    budget: float = Field(gt=0)
    approved_budget: float = Field(gt=0)
    owner: str = Field(min_length=1)

    @computed_field
    @property
    def budget_display(self) -> str:
        return f"{self.budget:.2f}"

    @model_validator(mode="after")
    def budget_is_internally_coherent(self) -> "Project":
        if self.budget > self.approved_budget:
            raise ValueError("budget must not exceed approved_budget")
        return self


ROOT = Path(__file__).parent

plugin = DomainPlugin(
    id="minimal-project",
    models={"project": Project},
    template_dirs=(ROOT / "templates",),
    policy_paths=(ROOT / "policies",),
)
